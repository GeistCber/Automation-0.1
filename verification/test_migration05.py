"""Explicit release changes on a private scheduler. Both host transcripts are simulated."""

from contextlib import closing
from copy import deepcopy
import json
from pathlib import Path
import sqlite3
from unittest import TestCase
from unittest.mock import patch

from automation import catalog, plugins
from automation.migration import migrate
from kernel03.graph import digest, load
from pull05 import broker, packages, plan
from pull05.broker import Broker
from pull05.scheduler import Scheduler
from verification import test_edition_restart05 as restart
from verification.compare_release05 import copy_checkout


SAMPLE = Path(__file__).resolve().parent / "release_samples" / "book-translation" / "2.0.0"
REASON = "本次离线副本启用试验校记校验"


class MigrationTests(TestCase):
    def setUp(self):
        task = self.task = restart.EditionRestartTests()
        self.addCleanup(task.doCleanups)
        task.setUp()
        self.home = task.home
        copy_checkout(task.client)
        for field, folder in (
            ("CODE_ROOT", task.client),
            ("PACKAGE_ROOT", task.client / "extensions"),
        ):
            setting = patch.object(packages, field, folder)
            setting.start()
            self.addCleanup(setting.stop)
        self.event = task.first = task.schedule()
        self.initial = self.current()
        self.old = self.initial["payload"]["package05"]["digest"]
        self.new = digest(load(SAMPLE / "manifest.json"))
        catalog.install(SAMPLE, self.new)
        catalog.select("edition", "2.0.0", self.new)

    def current(self):
        with Scheduler(self.home) as queue:
            return queue.get(self.event)

    def change(self, **kwargs):
        args = dict(
            home=self.home,
            event=self.event,
            business="edition",
            version="2.0.0",
            expected=self.new,
            from_digest=self.old,
            text=REASON,
        )
        with plugins.registered():
            return migrate(**{**args, **kwargs})

    def test_cli_migration_preserves_plan_and_binds_successor_after_restart(self):
        task = self.task
        result = task.cli(
            "rules",
            "migrate",
            "--business",
            "edition",
            "--version",
            "2.0.0",
            "--event",
            self.event,
            "--expected",
            self.new,
            "--from-digest",
            self.old,
            "--text",
            REASON,
        )
        self.assertEqual(result["status"], "migrated")
        expected = deepcopy(self.initial)
        expected["payload"]["package05"].update(version="2.0.0", digest=self.new)
        self.assertEqual(self.current(), expected)
        with plugins.registered():
            self.assertEqual(task.schedule(), self.event)
        with Scheduler(self.home) as queue:
            logs = queue.db.execute(
                "SELECT evidence FROM control_history WHERE action='migrate'"
            ).fetchall()
            self.assertEqual(
                [json.loads(row[0]) for row in logs],
                [{k: v for k, v in result.items() if k != "status"}],
            )
        # A new default plan and release cannot change an explicitly migrated event.
        newer = deepcopy(task.definition)
        newer["version"] += 1
        newer["limits"]["max_claims"] = 1
        newer["reserve_percent"] = 100
        plan.install(self.home, newer, expected=digest(task.definition))
        catalog.select("edition", "1.0.0", self.old)
        with plugins.registered():
            child, parent = task.first_batch(interrupt=False)
            task.second_batch(child, parent, interrupt=False)
            for event in (self.event, child):
                with closing(Broker(self.home, event)) as broker:
                    broker.audit()
                    self.assertEqual(broker.seed["package05"], result["to"])
                    self.assertEqual(broker.seed["definition05"], task.definition)
                    self.assertEqual(digest(broker.rules), result["from"]["policy"])
                    self.assertEqual(broker.rt.state()["flow"], result["flow_hash"])

    def test_stale_approval_disable_and_replay_after_rollback(self):
        for mismatch in ({"text": " "}, {"from_digest": self.new}, {"expected": self.old}):
            with self.assertRaises(ValueError):
                self.change(**mismatch)
        catalog.select("edition", None, None)
        with self.assertRaisesRegex(ValueError, "尚未启用"):
            self.change()
        self.assertEqual(self.current(), self.initial)
        catalog.select("edition", "2.0.0", self.new)
        self.change()
        with self.assertRaisesRegex(ValueError, "来源"):
            self.change()
        catalog.select("edition", "1.0.0", self.old)
        self.change(version="1.0.0", expected=self.old, from_digest=self.new, text="明确撤回")
        catalog.select("edition", "2.0.0", self.new)
        with self.assertRaisesRegex(ValueError, "重放"):
            self.change()
        self.assertEqual(self.current(), self.initial)

    def test_hold_previously_attempted_and_result_event_never_migrate(self):
        scope = self.initial["scope"]
        with Scheduler(self.home) as queue:
            queue.hold(scope, "stop", "测试暂停")
            with self.assertRaisesRegex(ValueError, "根事件"):
                self.change()
            queue.resume(scope, "明确恢复测试")
            taken = queue.box.take(self.event)
            queue.reconcile(self.event, taken["attempt"], "not_sent", "未送达")
            self.assertEqual(queue.get(self.event)["state"], "pending")
            with self.assertRaisesRegex(ValueError, "根事件"):
                self.change()
            sent = queue.box.take(self.event)["attempt"]
            queue.reconcile(self.event, sent, "delivered", "模拟送达")
            child = queue._finish(self.event, sent, "rework", "模拟退回")
            for event in (self.event, child):
                with self.assertRaisesRegex(ValueError, "根事件"):
                    self.change(event=event)

    def test_corrupt_graph_or_failed_audit_write_cannot_change_event(self):
        with Scheduler(self.home) as queue:
            queue.db.execute(
                "CREATE TRIGGER reject_audit BEFORE INSERT ON control_history "
                "BEGIN SELECT RAISE(ABORT,'审计写入失败'); END"
            )
            with self.assertRaisesRegex(sqlite3.IntegrityError, "审计"):
                self.change()
            self.assertEqual(self.current(), self.initial)
            with queue.db:
                queue.db.execute("DROP TRIGGER reject_audit")
                queue.db.execute("UPDATE queued_flows SET body='{}'")
            with self.assertRaisesRegex(ValueError, "快照摘要"):
                self.change()
            self.assertEqual(self.current(), self.initial)

    def test_policy_drift_and_self_consistent_but_wrong_graph_are_blocked(self):
        policy = broker.policy()
        for change in ({"max_request_bytes": 1024}, {"max_rows": 1}, {"max_claims": 1}):
            with patch.object(broker, "policy", return_value={**policy, **change}):
                with self.assertRaisesRegex(ValueError, "限额"):
                    self.change()
        with patch.object(broker, "policy", return_value={**policy, "new_rule": True}):
            with self.assertRaisesRegex(ValueError, "授权或限额"):
                self.change()
        self.assertEqual(self.current(), self.initial)
        with Scheduler(self.home) as queue, queue.box.atomic():
            flow = json.loads(queue.db.execute("SELECT body FROM queued_flows").fetchone()[0])
            flow["version"] += 1
            envelope = queue.box.get(self.event)["payload"]
            envelope["data"]["flow_hash"] = digest(flow)
            queue.db.execute("UPDATE queued_flows SET body=?", (json.dumps(flow),))
            queue.db.execute("UPDATE wake_events SET payload=?", (json.dumps(envelope),))
        with self.assertRaisesRegex(ValueError, "冻结图"):
            self.change()
        self.assertEqual(self.current()["payload"]["package05"]["digest"], self.old)
