"""Unittest tests run with no model, no user files and no scheduler."""

import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from adapters.codex_stdio import remaining
from jobs.descartes import BASE, Review
from kernel.engine import control, current, verify_memory
from kernel.memory import Memory
from main import engine
from verification.offline import Inventory, Local


class NeverBind(Local):
    def bind(self):
        raise AssertionError("unexpected host binding")


class NoOpen(NeverBind):
    def __enter__(self):
        raise AssertionError("unexpected connection")


class KernelTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "instance.db"
        self.mem = Memory(self.path, create=True)
        self.addCleanup(self.mem.close)
        self.job = Inventory()
        self.job.items = dict(self.job.items)

    def start(self, reserve=None):
        self.mem.initialize(self.job.plan(), reserve)
        self.assertEqual(engine(self.mem).wake(self.job, NoOpen), "preview")
        control(self.mem, "enable")

    def test_stop_during_work_and_reopen(self):
        self.start()
        with closing(Memory(self.path)) as other:

            class Pausing(Local):
                def execute(host, request, started):
                    self.assertEqual(engine(other).wake(self.job, NoOpen), "skip")
                    control(other, "stop")
                    return super().execute(request, started)

            engine(self.mem).wake(self.job, Pausing)
        with closing(Memory(self.path)) as reopened:
            self.assertEqual(current(reopened.state())["id"], "B")
            rev = reopened.state()["revision"]
            self.assertEqual(engine(reopened).wake(self.job, NoOpen), "wait_for_user")
            self.assertEqual(reopened.state()["revision"], rev)
            control(reopened, "resume")
            engine(reopened).wake(self.job, Local)
            self.assertEqual(engine(reopened).wake(self.job, NoOpen), "finish")
            records, _ = verify_memory(reopened, reopened.state())
            self.assertEqual([r["answer"] for r in records], [5, 13])
            self.assertEqual(reopened.state()["last_stop"]["reason"], "manual_hold")

    def test_stop_during_binding(self):
        self.start()

        class Host(Local):
            def bind(host):
                control(self.mem, "stop")
                return super().bind()

            def execute(host, *_):
                self.fail("should not dispatch")

        self.assertEqual(engine(self.mem).wake(self.job, Host), "wait_for_user")
        self.assertIsNone(self.mem.state()["active"])

    def test_actual_process_loss(self):
        self.start()
        worker = """
import os,sys
from main import Memory, Path, engine
from verification.offline import Inventory,Local
class Crash(Local):
    def execute(self, request, started):
        started('test-turn')
        os._exit(31)
engine(Memory(Path(sys.argv[1]))).wake(Inventory(),Crash)
"""
        result = subprocess.run([sys.executable, "-B", "-c", worker, str(self.path)], cwd=BASE)
        self.assertEqual(result.returncode, 31)
        self.assertEqual(engine(self.mem).wake(self.job, NoOpen), "skip")
        s = self.mem.state()
        self.assertEqual((s["done"], s["active"]["turn"]), (0, "test-turn"))
        control(self.mem, "stop")
        with self.assertRaises(ValueError):
            control(self.mem, "resume")
        with self.assertRaises(ValueError):
            control(self.mem, "reconcile", "wrong-attempt")
        control(self.mem, "reconcile", s["active"]["id"])
        control(self.mem, "resume")
        engine(self.mem).wake(self.job, Local)
        self.assertEqual([x["batch_id"] for x in self.mem.records("receipts")], ["A"])

    def test_input_change_before_dispatch(self):
        self.start()
        self.job.items["A"] = [0]
        with self.assertRaises(ValueError):
            engine(self.mem).wake(self.job, NoOpen)
        s = self.mem.state()
        self.assertEqual((s["done"], s["active"], s["reason"]), (0, None, "untrusted_snapshot"))

    def test_invalid_answer(self):
        self.start()

        class Bad(Local):
            def execute(self, request, started):
                _, proof = super().execute(request, started)
                return 42, proof

        with self.assertRaises(ValueError):
            engine(self.mem).wake(self.job, Bad)
        self.assertEqual(self.mem.state()["active"]["phase"], "uncertain")
        self.assertFalse(self.mem.records("receipts"))
        self.assertEqual(engine(self.mem).wake(self.job, NoOpen), "reconcile_effects")

    def test_receipt_and_cursor_commit_together(self):
        self.start()
        original = self.mem.event

        def crash(s, kind, *args):
            if kind == "close_confirmed":
                raise sqlite3.OperationalError("interrupted")
            original(s, kind, *args)

        with patch.object(self.mem, "event", crash), self.assertRaises(sqlite3.OperationalError):
            engine(self.mem).wake(self.job, Local)
        self.assertEqual(self.mem.state()["done"], 0)
        self.assertFalse(self.mem.records("receipts"))
        self.assertNotIn("review_passed", [e["kind"] for e in self.mem.records("events")])

    def test_cursor_needs_receipts(self):
        self.start()
        with self.mem.edit() as s:
            s["done"] = 1
        with self.assertRaisesRegex(ValueError, "连续回执"):
            engine(self.mem).wake(self.job, NoOpen)

    def test_quota_unavailable(self):
        self.start(15)
        with patch.object(NeverBind, "quota", side_effect=TimeoutError):
            self.assertEqual(engine(self.mem).wake(self.job, NeverBind), "refresh_or_hold")
        self.assertEqual(self.mem.state()["reason"], "quota_unconfirmed")

    def test_quota_threshold_and_new_reading(self):
        self.start(20)
        with patch.object(NeverBind, "quota", return_value=20):
            self.assertEqual(engine(self.mem).wake(self.job, NeverBind), "wait_for_quota")
        self.assertEqual(self.mem.state()["done"], 0)
        self.assertEqual(engine(self.mem).wake(self.job, NoOpen), "wait_for_quota")
        control(self.mem, "resume")
        with patch.object(Local, "quota", side_effect=[80, 19]):
            engine(self.mem).wake(self.job, Local)
        self.assertEqual(self.mem.state()["done"], 1)
        self.assertEqual(self.mem.state()["reason"], "quota_low")
        self.assertEqual(engine(self.mem).wake(self.job, NoOpen), "wait_for_quota")

    def test_multiple_quota_windows(self):
        self.assertEqual(
            remaining(
                {
                    "rateLimitsByLimitId": {
                        "codex": {"primary": {"usedPercent": 21}, "secondary": {"usedPercent": 80}}
                    }
                }
            ),
            20,
        )
        self.assertIsNone(remaining({"rateLimits": {"primary": {"usedPercent": 101}}}))
        self.assertIsNone(remaining({}))

    def test_wrong_source_quote_and_wrong_id(self):
        job = Review(self.path.parent)
        job.pairs = {7: {"latin": "abcde", "chinese": "一二三四五"}}
        row = {
            "line": 7,
            "latin": "zzzzz",
            "chinese": "一二三四五",
            "verdict": "证据不足",
            "note": "这是一段用于核对校验逻辑的离线演示文本。",
        }
        batch, result = {"id": "B", "lines": [7]}, {"batch": "B", "attempt": "a", "rows": [row]}
        with self.assertRaisesRegex(ValueError, "引文"):
            job.validate(batch, "a", result)
        with self.assertRaisesRegex(ValueError, "编号"):
            job.validate(batch, "b", result)

    def test_workspace_default(self):
        config = json.loads((BASE / "AutomationKernel.code-workspace").read_text(encoding="utf-8"))

        def run(launch):
            entry = launch["program"].replace("\u0024{workspaceFolder}", str(BASE))
            output = subprocess.check_output(
                [sys.executable, *launch.get("pythonArgs", []), entry, *launch.get("args", [])],
                cwd=BASE,
                env={**os.environ, **launch["env"]},
            )
            return json.loads(output)

        pull, exercise, actions, current, legacy, rules = config["launch"]["configurations"]
        offline = run(pull)
        self.assertTrue(offline["重复事件合并"])
        self.assertTrue(offline["重启后未重发"])
        self.assertEqual(offline["对账状态"], "delivered")
        flow = run(exercise)
        self.assertEqual(
            (flow["offline"], flow["delivery"], flow["after_restart"]),
            ("offline", "mailbox", "paused"),
        )
        self.assertEqual([row["delta"] for row in flow["rows"]], [-2, 3])
        self.assertEqual(
            (flow["merge"], flow["merge_replay"], flow["successor"]),
            ("merged", "duplicate", "wait"),
        )
        result = run(actions)
        self.assertEqual(result["结果"], "accepted")
        self.assertEqual(result["audit"]["issued"], 4)
        migrated = run(current)
        self.assertEqual(migrated["结果"], "closed")
        self.assertEqual(migrated["核验"]["definitions"], 2)
        self.assertEqual(run(legacy)["恢复后回执"], {"A": 5, "B": 13})
        self.assertEqual([r["回执数"] for r in run(rules)], [1, 1, 1])
