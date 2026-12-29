"""Explicit material-budget recovery with the original local slot and no real host."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from copy import deepcopy
import json
import sqlite3
from unittest import TestCase

from automation.budget_retry import retry
from kernel03.graph import digest
from pull05 import plan
from pull05.broker import Broker, dbpath
from pull05.events import Inbox
from pull05.scheduler import Scheduler
from verification.test_material_budget05 import FIRST, queued, revise_limit


REASON = "已核对两批完整材料和本地额度，仅提高请求字节上限"


def fail(task):
    with task.assertRaisesRegex(ValueError, "预算"):
        task.deliver(task.first)
    with Scheduler(task.home) as queue:
        row = queue.get(task.first)
        task.assertEqual((row["state"], row["hold"]), ("uncertain", "wait"))
        task.assertEqual(len(queue.box.attempts(task.first)), 1)
    return row


def change(task, row, **kwargs):
    args = dict(
        home=task.home,
        event=task.first,
        from_plan=row["payload"]["plan"],
        to_plan=digest(task.definition),
        text=REASON,
    )
    return retry(**{**args, **kwargs})


class BudgetRetryTests(TestCase):
    def test_restart_explicit_increase_keeps_attempt_and_both_complete_batches(self):
        with queued(4000) as task:
            before = task.codex.read_bytes()
            row = fail(task)
            revise_limit(task, 24576)
            new_plan = digest(task.definition)
            result = task.cli(
                "retry-budget",
                "--event",
                task.first,
                "--from-plan",
                row["payload"]["plan"],
                "--to-plan",
                new_plan,
                "--text",
                REASON,
            )
            self.assertEqual(result["status"], "budget_rebound")
            self.assertEqual(result["required"], FIRST)
            self.assertEqual(result["attempt"], row["attempt"])
            expected = deepcopy(row)
            expected["hold"] = None
            expected["payload"]["plan"] = new_plan
            expected["payload"]["package05"]["policy"] = digest(plan.rules_for(task.definition))
            with Scheduler(task.home) as queue:
                self.assertEqual(queue.get(task.first), expected)
                self.assertEqual(queue.mail(row["target"])[0]["attempt"], row["attempt"])
                self.assertEqual(len(queue.box.attempts(task.first)), 1)
                logs = queue.db.execute(
                    "SELECT evidence FROM control_history WHERE action='budget_rebound'"
                ).fetchall()
                self.assertEqual(
                    [json.loads(r[0]) for r in logs],
                    [{key: value for key, value in result.items() if key != "status"}],
                )
            self.assertEqual(task.schedule(), task.first)
            with self.assertRaises(ValueError):
                change(task, row)
            self.assertFalse(dbpath(task.home, task.first).exists())
            self.assertEqual(task.codex.read_bytes(), before)
            task.signal.assert_not_called()
            child, parent = task.first_batch(interrupt=True)
            task.second_batch(child, parent, interrupt=True)
            for event in (task.first, child):
                with closing(Broker(task.home, event)) as b:
                    self.assertEqual(b.seed["definition05"], task.definition)
                    self.assertEqual(b.seed["package05"], expected["payload"]["package05"])
                    self.assertEqual(b.status()["events"].count("merged"), 1)

    def test_single_byte_short_other_grants_or_skipped_version_cannot_rebind(self):
        for mutation in ("short", "version", "claims", "terms", "hosts", "reserve"):
            with self.subTest(mutation=mutation), queued(3200) as task:
                row = fail(task)
                next_plan = deepcopy(task.definition)
                next_plan["limits"]["max_request_bytes"] = FIRST
                next_plan["version"] += 1
                if mutation == "short":
                    next_plan["limits"]["max_request_bytes"] -= 1
                elif mutation == "version":
                    next_plan["version"] += 1
                elif mutation == "claims":
                    next_plan["limits"]["max_claims"] = 1
                elif mutation == "terms":
                    next_plan["terms"].append("增加术语")
                elif mutation == "hosts":
                    next_plan["allowed_hosts"].reverse()
                else:
                    next_plan["reserve_percent"] = 20
                plan.install(task.home, next_plan, expected=digest(task.definition))
                with self.assertRaisesRegex(ValueError, "下一版"):
                    change(task, row, to_plan=digest(next_plan))
                with Scheduler(task.home) as queue:
                    self.assertEqual(queue.get(task.first), row)

    def test_expired_digest_stop_forged_wait_and_audit_failure_leave_state_intact(self):
        with queued(4000) as task:
            row = fail(task)
            revise_limit(task, FIRST)
            for invalid in ({"text": ""}, {"from_plan": "0" * 64}, {"to_plan": "f" * 64}):
                with self.assertRaises(ValueError):
                    change(task, row, **invalid)
            with Scheduler(task.home) as queue:
                queue.db.execute(
                    "CREATE TRIGGER fail_audit BEFORE INSERT ON control_history "
                    "BEGIN SELECT RAISE(ABORT,'审计中断'); END"
                )
                with self.assertRaisesRegex(sqlite3.IntegrityError, "审计中断"):
                    change(task, row)
                self.assertEqual(queue.get(task.first), row)
                self.assertEqual(
                    queue.db.execute("SELECT plan FROM queued_flows").fetchone()[0],
                    row["payload"]["plan"],
                )
                queue.db.execute("DROP TRIGGER fail_audit")
                evidence = queue.db.execute("SELECT evidence FROM holds").fetchone()[0]
                queue.hold(row["scope"], "stop", "明确停止")
                with self.assertRaises(ValueError):
                    change(task, row)
                self.assertEqual(queue.get(task.first)["hold"], "stop")
                queue.resume(row["scope"], "独立实验解除停止")
                queue.hold(row["scope"], "wait", evidence)
                with self.assertRaisesRegex(ValueError, "证明"):
                    change(task, row)
                self.assertEqual(queue.get(task.first), row)

    def test_half_order_existing_inbox_or_changed_payload_are_not_retried(self):
        for case in ("partial", "inbox", "owner", "instruction", "slot"):
            with self.subTest(case=case), queued(4000) as task:
                row = fail(task)
                revise_limit(task, FIRST)
                target = dbpath(task.home, task.first)
                if case == "partial":
                    target.write_bytes(b"old-partial")
                elif case == "inbox":
                    with Inbox(task.home / "inbox05.sqlite3") as box:
                        box.put("other", "manual", {}, event=task.first)
                elif case == "owner":
                    with closing(sqlite3.connect(task.home / "stops05.sqlite3")) as db, db:
                        db.execute("CREATE TABLE owners(scope TEXT,event TEXT,generation INTEGER)")
                        db.execute("INSERT INTO owners VALUES(?,?,?)", ("prior", task.first, 1))
                else:
                    with Scheduler(task.home) as queue, queue.box.atomic():
                        if case == "slot":
                            queue.db.execute("UPDATE slots SET local=0")
                        else:
                            envelope = queue.box.get(task.first)["payload"]
                            envelope["data"]["instruction"] += "改动"
                            queue.db.execute(
                                "UPDATE wake_events SET payload=?", (json.dumps(envelope),)
                            )
                with self.assertRaises(ValueError):
                    change(task, row)
                if case == "partial":
                    self.assertEqual(target.read_bytes(), b"old-partial")
                with Scheduler(task.home) as queue:
                    self.assertEqual(queue.get(task.first)["hold"], "wait")

    def test_second_batch_block_preserves_parent_approval_and_receipt(self):
        with queued(5000) as task:
            child, parent = task.first_batch(interrupt=False)
            with self.assertRaisesRegex(ValueError, "预算"):
                task.deliver(child)
            with Scheduler(task.home) as queue:
                row = queue.get(child)
                self.assertEqual((row["parent"], row["hold"]), (task.first, "wait"))
                revise_limit(task, 24576)
                with self.assertRaisesRegex(ValueError, "首批"):
                    change(task, row, event=child)
                self.assertEqual(queue.get(child), row)
                self.assertEqual(queue.get(task.first)["decision"]["evidence"], parent["receipt"])
            task.signal.assert_not_called()

    def test_concurrent_approvals_rebind_once_then_admit_at_exact_limit(self):
        with queued(4000) as task:
            row = fail(task)
            revise_limit(task, FIRST)

            def attempt(_):
                try:
                    return change(task, row)["status"]
                except ValueError:
                    return "rejected"

            with ThreadPoolExecutor(max_workers=2) as pool:
                results = list(pool.map(attempt, range(2)))
            self.assertCountEqual(results, ["budget_rebound", "rejected"])
            task.deliver(task.first)
            task.claim_confirm()
            with self.assertRaises(ValueError):
                change(task, row)
            with closing(Broker(task.home, task.first)) as b:
                self.assertEqual(b.meta()["claims"], 1)
                self.assertEqual(b.meta()["schedule_attempt"], row["attempt"])
