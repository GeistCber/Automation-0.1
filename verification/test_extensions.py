"""Lifecycle extensions under isolated memory. No network or task registration."""

import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from extensions import select
from kernel import rules
from kernel.engine import control, verify_memory
from kernel.memory import Memory
from kernel.wakeup import run_once
from main import BASE, engine
from verification.offline import Inventory, Local
from verification.test_wakeup import SimulatedWork, usage


def sample(name):
    return rules.load(BASE / "extensions" / (name + "示例.json"))


class Extensions(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "state.sqlite3"
        self.job = Inventory()
        with closing(Memory(self.path, create=True)) as m:
            m.initialize(self.job.plan(), None)

    def test_pause_undo_and_remove_between_batches(self):
        with closing(Memory(self.path)) as m:
            doc = sample("逐批")
            rules.configure(m, "apply", doc)
            rules.configure(m, "apply", sample("复核"))
            rules.configure(m, "undo")
            self.assertEqual(m.state()["extension"], doc)
            control(m, "enable")
            with self.assertRaises(ValueError):
                rules.configure(m, "remove")
            self.assertEqual(engine(m).wake(self.job, Local), "closed")
            self.assertEqual(engine(m).wake(self.job, Local), "wait_for_user")
            self.assertEqual(m.state()["reason"], "extension_pause")
            rules.configure(m, "remove")
            control(m, "resume")
            self.assertEqual(engine(m).wake(self.job, Local), "closed")
            saved, _ = verify_memory(m, m.state())
            self.assertEqual([r["answer"] for r in saved], [5, 13])
            self.assertEqual(saved[0]["extension"], rules.version(doc))
            self.assertNotIn("extension", saved[1])

    def test_outside_scope_blocks_before_adapter_or_claim(self):
        with (
            closing(Memory(self.path)) as m,
            patch.object(Local, "__enter__", side_effect=AssertionError),
        ):
            doc = sample("限定范围")
            initial = m.state()
            self.assertTrue(
                rules.explain(initial, doc, Local.name)["remaining_at_current_state"][0][
                    "blocked_by"
                ]
            )
            self.assertEqual(initial, m.state())
            rules.configure(m, "apply", doc)
            control(m, "enable")
            before = m.state()
            self.assertEqual(engine(m).wake(self.job, Local), "blocked_by_extension")
            self.assertEqual(before, m.state())
            self.assertFalse(m.records("receipts"))

    def test_resume_review_twice_without_another_turn(self):
        doc = sample("复核")
        doc["rules"][0]["id"] = "用户新增步骤"
        with closing(Memory(self.path)) as m:
            rules.configure(m, "apply", doc)
            control(m, "enable")
            self.assertEqual(engine(m).wake(self.job, Local), "review_required")
            review = m.state()["active"]["review"]
            self.assertEqual(review["stages"][0], "用户新增步骤")
            self.assertEqual(review["candidate"]["answer"], 5)
            self.assertEqual(m.state()["done"], 0)
            self.assertFalse(m.records("receipts"))
            with self.assertRaises(ValueError):
                rules.configure(m, "remove")
        with closing(Memory(self.path)) as m:
            self.assertEqual(engine(m).wake(self.job, Local), "review_required")
            self.assertEqual(engine(m).review(self.job, review["token"], True), "review_required")
        with closing(Memory(self.path)) as m:
            with self.assertRaises(ValueError):
                engine(m).review(self.job, review["token"], True)
            token = m.state()["active"]["review"]["token"]
            self.assertEqual(engine(m).review(self.job, token, True), "closed")
            with self.assertRaises(ValueError):
                engine(m).review(self.job, token, True)
            self.assertEqual(engine(m).wake(self.job, Local), "wait_for_user")
            saved, events = verify_memory(m, m.state())
            self.assertEqual(len(saved), 1)
            self.assertEqual(sum(e["kind"] == "turn_accepted" for e in events), 1)

    def test_rejection_does_not_advance(self):
        with closing(Memory(self.path)) as m:
            rules.configure(m, "apply", sample("复核"))
            control(m, "enable")
            engine(m).wake(self.job, Local)
            token = m.state()["active"]["review"]["token"]
            self.assertEqual(engine(m).review(self.job, token, False), "rejected")
            self.assertEqual(m.state()["done"], 0)
            self.assertEqual(m.state()["reason"], "review_rejected")
            self.assertIsNone(m.state()["active"])
            self.assertFalse(m.records("receipts"))

    def test_conditional_review_and_scope(self):
        doc = sample("限定范围")
        state = {
            "plan": dict(self.job.plan(), track="deep_review"),
            "done": 2,
            "instance_id": "tmp",
        }

        def decide(at, lines, verdict="大意相符"):
            return rules.evaluate(
                doc,
                at,
                state,
                {"id": "resp-4/D054/L11-12", "lines": lines},
                "antigravity-acp",
                {"rows": [{"verdict": "大意相符"}, {"verdict": verdict}]},
            )

        self.assertFalse(decide("before_claim", [11, 12]))
        self.assertTrue(decide("before_claim", [10, 11]))
        self.assertFalse(decide("before_commit", [11, 12]))
        self.assertEqual(decide("before_commit", [11, 12], "证据不足")[0]["do"], "review")
        self.assertEqual(decide("after_close", [11, 12])[0]["do"], "record")

    def test_ready_after_review_cannot_override_manual_stop(self):
        doc = sample("复核")
        doc["rules"] = [
            doc["rules"][0],
            {"id": "继续", "at": "after_close", "when": {}, "do": "ready"},
        ]
        for stop in (False, True):
            with closing(Memory(self.path.with_name(f"{stop}.db"), create=True)) as m:
                m.initialize(self.job.plan(), None)
                rules.configure(m, "apply", doc)
                control(m, "enable")
                self.assertEqual(engine(m).wake(self.job, Local), "review_required")
                if stop:
                    control(m, "stop")
                token = m.state()["active"]["review"]["token"]
                engine(m).review(self.job, token, True)
                self.assertEqual(m.state()["mode"], "paused" if stop else "enabled")
                self.assertEqual(m.state()["reason"], "manual_hold" if stop else "ready")
                self.assertEqual(m.state()["done"], 1)

    def test_bad_configuration_does_not_replace_policy(self):
        with closing(Memory(self.path)) as m:
            old = m.state()
            for spec in ({"badkey": True}, {"answer.rows": 1}, {"done": {"eval": "0"}}):
                with self.assertRaises(ValueError):
                    rules.configure(m, "apply", dict(sample("逐批"), scope=spec))
                self.assertEqual(m.state(), old)
        with self.assertRaises(ValueError):
            select("../trial")

    def test_switch_wakeup_and_reserve(self):
        for idx, (name, reserve, expected, turns) in enumerate(
            [
                ("windows_trial", 0, "wait_exit", 0),
                ("quota_only", 80, "wait_quota", 0),
                ("quota_only", 10, "completed", 1),
            ]
        ):
            job = SimulatedWork()
            job.c = {"options": {"reserve_percent": reserve, "retry_minutes": 5}}

            def desktop():
                self.assertEqual(name, "windows_trial")
                return {"absent": False}

            for _ in range(2 if turns else 1):
                result = run_once(
                    self.path.with_name(str(idx) + ".db"),
                    "test",
                    lambda: job,
                    lambda _: usage("80%"),
                    desktop,
                    controller=select(name),
                )
                self.assertEqual(result["decision"], expected)
            self.assertEqual(job.issued, turns)
