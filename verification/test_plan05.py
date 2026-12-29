"""Local integration tests. No desktop, account, credential or notification is used."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
import json
import shutil
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Barrier
from unittest import TestCase
from unittest.mock import patch

from jobs.inventory.adapter import Inventory
from pull05.dispatch import issue, wake
from kernel03.graph import digest, load
from pull05 import mcp, ownership, plan, relay, scheduler
from pull05.broker import Broker, create, dbpath
from pull05.exercise import FIRST, SECOND, SAMPLES, count, receive


class ControlPlane(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        shutil.copyfile(SAMPLES / "inventory.json", self.home / "inventory.json")
        self.d = plan.read_definition(SAMPLES / "count-plan.json")
        self.name = self.d["name"]
        self.before = plan.install(self.home, self.d)["digest"]
        for site, session in (("codex", FIRST), ("antigravity", SECOND)):
            plan.bind(self.home, site, session, self.home)

    def enqueue(self):
        eid = relay.schedule(self.home, "audit-1", self.name, "codex", FIRST, "external")
        with scheduler.Scheduler(self.home) as q:
            q.presence(FIRST, "online")
        scheduler.run_once(self.home)
        return eid

    def order(self):
        event = self.enqueue()
        self.assertEqual(relay.deliver(self.home, event, 35)["delivery"]["status"], "mailbox")
        return event

    def test_rev_guard_and_frozen_scope(self):
        old = self.order()
        graph = load(SAMPLES / "inventory-flow.json")
        graph["version"] += 1
        graph["states"]["verify"]["label"] = "逐一重算"
        v2 = {
            **self.d,
            "allowed_hosts": ["antigravity"],
            "terms": ["新版约束"],
            "version": 2,
            "flow": graph,
        }
        for prev in (None, "unrelated"):
            with self.assertRaises(ValueError):
                plan.install(self.home, v2, expected=prev)
        self.assertEqual(plan.install(self.home, v2, expected=self.before)["digest"], digest(v2))
        with self.assertRaises(ValueError):
            relay.schedule(self.home, "unapproved", self.name, "codex", FIRST, "manual")
        new = create(
            self.home, "antigravity", SECOND, **plan.options(plan.active(self.home, self.name))
        )
        with closing(Broker(self.home, new)) as b:
            self.assertEqual(b.rt.state()["flow"], digest(graph))
            self.assertEqual(b.rules["allowed_hosts"], ["antigravity"])
        with closing(Broker(self.home, old)) as b:
            self.assertEqual(b.seed["definition05"], self.d)
            self.assertEqual(receive(b)[1]()["terms"], self.d["terms"])

    def test_deferred_work_does_not_inherit_new_permissions(self):
        event = self.enqueue()
        plan.install(self.home, {**self.d, "version": 2}, expected=self.before)
        with self.assertRaisesRegex(ValueError, "定义已变化"):
            relay.deliver(self.home, event, 90)
        self.assertFalse(dbpath(self.home, event).exists())

    def test_default_is_selected_once_per_event_even_after_restart(self):
        original = load(Inventory.flow_path)
        changed = self.home / "new-default.json"
        replacement = {**original, "version": 2}
        changed.write_text(json.dumps(replacement), encoding="utf-8")
        event = self.enqueue()
        with patch.object(Inventory, "flow_path", changed):
            self.assertEqual(self.enqueue(), event)
            with self.assertRaisesRegex(ValueError, "幂等键"):
                relay.schedule(
                    self.home, "audit-1", self.name, "codex", FIRST, "external", instruction="冲突"
                )
            other = relay.schedule(self.home, "audit-2", self.name, "codex", FIRST, "external")
        with scheduler.Scheduler(self.home) as q:
            self.assertEqual(q.get(event)["payload"]["flow_hash"], digest(original))
            self.assertEqual(q.get(other)["payload"]["flow_hash"], digest(replacement))
        with patch.object(Inventory, "flow_path", self.home / "missing.json"):
            relay.deliver(self.home, event, 90)
        with closing(Broker(self.home, event)) as b:
            self.assertEqual(b.rt.graph(b.rt.state()), original)
            self.assertEqual(b.seed["definition05"], self.d)

    def test_inline_graph_is_already_frozen_by_definition(self):
        graph = {**load(Inventory.flow_path), "version": 9}
        plan.install(self.home, {**self.d, "version": 2, "flow": graph}, expected=self.before)
        with patch.object(Inventory, "flow_path", self.home / "missing.json"):
            event = self.order()
        with closing(Broker(self.home, event)) as b:
            self.assertEqual(b.rt.graph(b.rt.state()), graph)

    def test_invalid_default_or_snapshot_write_failure_leaves_no_event(self):
        broken = self.home / "broken.json"
        broken.write_text("{}", encoding="utf-8")
        with patch.object(Inventory, "flow_path", broken), self.assertRaises(ValueError):
            self.enqueue()
        with scheduler.Scheduler(self.home) as q:
            q.db.execute(
                "CREATE TRIGGER fail_snapshot BEFORE INSERT ON queued_flows "
                "BEGIN SELECT RAISE(ABORT,'write failed'); END"
            )
        with self.assertRaisesRegex(sqlite3.IntegrityError, "write failed"):
            self.enqueue()
        with scheduler.Scheduler(self.home) as q:
            self.assertEqual(q.db.execute("SELECT count(*) FROM wake_events").fetchone()[0], 0)

    def test_corrupt_or_missing_snapshot_never_falls_back_to_disk(self):
        event = self.enqueue()
        for statement in ("UPDATE queued_flows SET body='{}'", "DELETE FROM queued_flows"):
            with self.subTest(statement=statement):
                with scheduler.Scheduler(self.home) as q, q.box.atomic():
                    q.db.execute(statement)
                with self.assertRaisesRegex(ValueError, "快照"):
                    relay.deliver(self.home, event, 90)
                self.assertFalse(dbpath(self.home, event).exists())

    def test_old_event_without_graph_needs_matching_compatibility_baseline(self):
        payload = dict(
            kind="pull",
            name=self.name,
            plan=self.before,
            host="codex",
            thread=FIRST,
            instruction="",
        )
        with scheduler.Scheduler(self.home) as q:
            event = q.enqueue("audit-1", "external", target=FIRST, scope=self.name, payload=payload)
        self.assertEqual(self.enqueue(), event)
        changed = self.home / "changed.json"
        changed.write_text(
            json.dumps({**load(Inventory.flow_path), "version": 2}), encoding="utf-8"
        )
        with patch.object(Inventory, "flow_path", changed):
            with self.assertRaisesRegex(ValueError, "兼容基线"):
                relay.deliver(self.home, event, 90)
        self.assertFalse(dbpath(self.home, event).exists())
        self.assertEqual(relay.deliver(self.home, event, 90)["delivery"]["status"], "mailbox")
        with scheduler.Scheduler(self.home) as q:
            self.assertEqual(len(q.box.attempts(event)), 1)
            self.assertEqual(q.get(event)["payload"], payload)

    def test_binding_limit_and_remaining(self):
        with self.assertRaises(ValueError):
            plan.bind(self.home, "codex", SECOND, self.home.parent)
        with self.assertRaises(ValueError):
            plan.check_binding(self.home, "codex", SECOND, self.home)
        with self.assertRaises(ValueError):
            relay.schedule(
                self.home, "too-long", self.name, "codex", FIRST, "manual", instruction="字" * 181
            )
        event = self.enqueue()
        for amount in (None, True, 10, -1, 101, float("nan")):
            with self.assertRaisesRegex(ValueError, "余量"):
                relay.deliver(self.home, event, amount)
        self.assertFalse(dbpath(self.home, event).exists())
        relay.deliver(self.home, event, 10.01)
        with self.assertRaisesRegex(ValueError, "默认客户端"):
            wake(self.home, event)

    def test_crash_after_commit_before_ack(self):
        event = self.enqueue()
        code = """import os,sys
from pathlib import Path
from pull05.scheduler import Scheduler
from pull05.relay import deliver
Scheduler.reconcile=lambda *_: os._exit(43)
deliver(Path(sys.argv[1]),sys.argv[2],45)"""
        proc = subprocess.run(
            [sys.executable, "-B", "-c", code, str(self.home), event],
            cwd=Path(__file__).resolve().parents[1],
            timeout=30,
        )
        self.assertEqual(proc.returncode, 43)
        with closing(Broker(self.home, event)) as b:
            self.assertEqual(b.meta()["notify"], "mailbox")
            with self.assertRaisesRegex(ValueError, "对账"):
                receive(b)
        self.assertEqual(relay.deliver(self.home, event, None)["delivery"]["status"], "reconciled")
        with closing(Broker(self.home, event)) as b:
            receive(b)
            self.assertEqual(b.status()["events"].count("notification"), 1)
        with scheduler.Scheduler(self.home) as q:
            self.assertEqual(len(q.box.attempts(event)), 1)
            self.assertEqual(q.get(event)["state"], "delivered")

    def test_scheduler_hold_blocks_claim_and_direct_wake(self):
        event = self.order()
        with scheduler.Scheduler(self.home) as q:
            q.hold(self.name, "stop", "operator")
        with closing(Broker(self.home, event)) as b:
            with self.assertRaisesRegex(ValueError, "调度已暂停"):
                receive(b)
            self.assertEqual(b.meta()["claims"], 0)
        with self.assertRaisesRegex(ValueError, "调度已暂停"):
            issue(self.home, event, local_outbox=True, remaining=90)
        other = create(self.home, "antigravity", SECOND, **plan.options(self.d))
        with closing(Broker(self.home, other)) as b:
            with self.assertRaisesRegex(ValueError, "调度已暂停"):
                receive(b)
        with scheduler.Scheduler(self.home) as q:
            q.resume(self.name, "operator explicitly enabled")
        with closing(Broker(self.home, event)) as b:
            receive(b)
            b.control("pause")
        self.assertEqual(
            issue(self.home, event, local_outbox=True, remaining=90)["delivery"], "suppressed"
        )

    def test_concurrent_hosts_and_changed_key_cannot_duplicate_claim(self):
        pair = [
            create(self.home, h, t, **plan.options(self.d))
            for h, t in (("codex", FIRST), ("antigravity", SECOND))
        ]
        barrier = Barrier(2, timeout=10)

        def work(event):
            with closing(Broker(self.home, event)) as b:
                barrier.wait()
                try:
                    receive(b)
                    return "ok"
                except ValueError as exc:
                    self.assertIn("在途", str(exc))
                    return "blocked"

        with ThreadPoolExecutor(2) as pool:
            winners = list(pool.map(work, pair))
        self.assertCountEqual(winners, ["ok", "blocked"])
        with closing(Broker(self.home, pair[winners.index("ok")])) as b:
            self.assertEqual(b.meta()["claims"], 1)
            b.control("pause")
        with closing(Broker(self.home, pair[winners.index("blocked")])) as b:
            with self.assertRaisesRegex(ValueError, "已停止"):
                receive(b)

    def test_one_approval_one_result_and_one_successor(self):
        e = self.order()
        with closing(Broker(self.home, e)) as b:
            token, confirm = receive(b)
            answer = count(confirm())
            args = {"event": e, "token": token, "answer": answer}
            self.assertFalse(
                mcp._matches({**args, "answer": {**answer, "extra": "x"}}, mcp.TOOLS["submit"][1])
            )
            candidate = b.handle("submit", args, "codex", FIRST)["candidate"]
            b.verify(FIRST, "test-receipt")
            with self.assertRaises(ValueError):
                ownership.merge(b, candidate)
            b.decide(b.rt.state()["entry"], "approve")
            with self.assertRaises(ValueError):
                ownership.merge(b, "0000")
        barrier = Barrier(2, timeout=10)

        def merge(_):
            with closing(Broker(self.home, e)) as b:
                barrier.wait()
                return ownership.merge(b, candidate)

        with ThreadPoolExecutor(2) as pool:
            both = list(pool.map(merge, range(2)))
        self.assertCountEqual([r["status"] for r in both], ["merged", "duplicate"])
        self.assertEqual(both[0]["receipt"], both[1]["receipt"])
        with self.assertRaises(ValueError):
            relay.finish(self.home, e, SECOND)
        child = relay.finish(self.home, e, "local/audit")
        self.assertEqual(child, relay.finish(self.home, e, "local/audit"))
        with scheduler.Scheduler(self.home) as q:
            self.assertEqual(q.get(child)["payload"]["receipt"], both[0]["receipt"])
        with self.assertRaises(ValueError):
            relay.deliver(self.home, child, 80)
        with closing(Broker(self.home, e)) as b:
            self.assertEqual(b.status()["events"].count("merged"), 1)
            self.assertEqual(ownership.result(b)["answer"], answer)

    def test_unverified_finish_cannot_unlock_scope_and_rejection_stops_it(self):
        event = self.order()
        with scheduler.Scheduler(self.home) as q:
            with self.assertRaisesRegex(ValueError, "relay finish"):
                q.finish(event, q.get(event)["attempt"], "accepted", "unverified")
        with self.assertRaisesRegex(ValueError, "尚无合入"):
            relay.finish(self.home, event)
        with closing(Broker(self.home, event)) as b:
            token, confirm = receive(b)
            b.handle(
                "submit",
                {"event": event, "token": token, "answer": count(confirm())},
                "codex",
                FIRST,
            )
            b.verify(FIRST, "test")
            b.decide(b.rt.state()["entry"], "reject")
        self.assertIsNone(relay.finish(self.home, event))
        with scheduler.Scheduler(self.home) as q:
            self.assertEqual(q.get(event)["hold"], "stop")
            self.assertIsNone(q.get(event)["child"])

    def test_changed_material_at_merge(self):
        e = self.order()
        with closing(Broker(self.home, e)) as b:
            token, confirm = receive(b)
            answer = count(confirm())
            b.handle("submit", {"event": e, "token": token, "answer": answer}, "codex", FIRST)
            b.verify(FIRST, "test-receipt")
            b.decide(b.rt.state()["entry"], "approve")
            (self.home / "inventory.json").rename(self.home / "inventory-before-edit.json")
            with self.assertRaises(ValueError):
                ownership.merge(b, digest(answer))
            self.assertNotIn("merged", b.meta())

    def test_local_worker_modes_have_distinct_receipts_and_no_desktop_evidence(self):
        from pull05.worker import run

        outputs = []
        for mode in ("pull", "invoke"):
            home = self.home / mode
            home.mkdir()
            shutil.copyfile(SAMPLES / "inventory.json", home / "inventory.json")
            d = plan.read_definition(SAMPLES / "local-plan.json")
            plan.install(home, d)
            plan.bind(home, "local-count", FIRST, home)
            e = relay.schedule(home, "count", d["name"], "local-count", FIRST, "manual")
            with scheduler.Scheduler(home) as q:
                q.presence(FIRST, "online")
            scheduler.run_once(home)
            relay.deliver(home, e, None)
            cmd = [
                sys.executable,
                "-B",
                "-X",
                "utf8",
                "automation05.py",
                "worker",
                "--home",
                str(home),
                "--mode",
                mode,
                "--event",
                e,
                "--thread",
                FIRST,
            ]
            p = subprocess.run(
                cmd, cwd=Path(__file__).resolve().parents[1], timeout=30, capture_output=True
            )
            self.assertEqual(p.returncode, 0, p.stderr)
            result = json.loads(p.stdout)
            self.assertEqual(result["phase"], "review")
            self.assertEqual(result, run(home, e, FIRST, mode))
            with closing(Broker(home, e)) as b:
                self.assertEqual(b.meta()["claims"], 1)
                self.assertNotIn("window_checked", b.status()["events"])
                self.assertEqual(b.status()["events"].count("worker_checked"), 1)
                ev = b.rt.state()["facts"]["evidence"]
                self.assertEqual(ev["transport"]["channel"], mode)
                self.assertEqual(ev["binding"]["adapter"], "local-count")
                outputs.append((b.rt.state()["flow"], b.meta()["answer"]["rows"]))
        self.assertEqual(outputs[0], outputs[1])

    def test_timer_drives_independent_worker_after_broker_restart(self):
        import time

        d = plan.read_definition(SAMPLES / "local-plan.json")
        plan.install(self.home, d)
        plan.bind(self.home, "local-count", FIRST, self.home)
        due = time.time() + 0.45
        event = relay.schedule(
            self.home, "count", d["name"], "local-count", FIRST, "timer", due=due
        )
        cmd = [
            sys.executable,
            "-B",
            "-X",
            "utf8",
            "automation05.py",
            "worker",
            "--home",
            str(self.home),
            "--mode",
            "invoke",
            "--listen",
            "6",
            "--thread",
            FIRST,
        ]

        def start():
            proc = subprocess.run(
                cmd, cwd=Path(__file__).resolve().parents[1], timeout=20, capture_output=True
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            return json.loads(proc.stdout)

        first = start()
        self.assertEqual((first["event"], first["phase"]), (event, "review"))
        self.assertEqual(start(), first)
        with scheduler.Scheduler(self.home) as q:
            attempts = q.box.attempts(event)
            self.assertEqual(len(attempts), 1)
            self.assertGreaterEqual(attempts[0]["started"], due)
        with closing(Broker(self.home, event)) as b:
            self.assertEqual(b.status()["claims"], 1)
            self.assertNotIn("decision", b.status()["events"])
