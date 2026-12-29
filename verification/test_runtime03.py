"""Kernel tests use a non-translation domain, offline and without any system scheduling."""

import copy
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from kernel03.graph import digest, load, validate
from kernel03.runtime import Runtime
from verification.demo03 import FLOWS, SAMPLE, count, demo


class Lifecycle(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "instance.db"
        self.v1, self.v2 = (load(FLOWS / f"v{i}.json") for i in (1, 2))
        self.rt = Runtime(self.path, create=True)
        self.addCleanup(self.rt.close)

    def begin(self, graph=None):
        self.rt.initialize(SAMPLE, graph or self.v1)
        return self.rt.control("resume")

    def test_default_offline_and_restart(self):
        result = demo()
        self.assertEqual(result["结果"], "closed")
        self.assertEqual(result["核验"]["issued"], 2)
        self.assertEqual(result["核验"]["definitions"], 2)

    def test_graph_rejects_orphan_conflict_cycle_and_unregistered_action(self):
        for case in range(5):
            with self.subTest(case=case):
                g = copy.deepcopy(self.v1)
                if case == 0:
                    g["edges"][1]["to"] = "verify"
                elif case == 1:
                    g["edges"].append(dict(g["edges"][0], id="duplicate"))
                elif case == 2:
                    g["states"]["dead"] = {"label": "孤立", "final": True}
                elif case == 3:
                    g["states"]["count"]["action"] = "run-anything"
                else:
                    g["edges"][0]["to"] = "removed"
                with self.assertRaises(ValueError):
                    validate(g, SAMPLE["contract"])

    def test_edit_external_definition_does_not_mutate_instance(self):
        started = self.begin()
        old = digest(self.v1)
        self.v1["edges"][0]["to"] = "end"
        s = self.rt.step(count)
        self.assertEqual(s["flow"], old)
        self.assertEqual(s["stage"], "verify")
        with self.assertRaises(FileExistsError):
            Runtime(self.path, create=True)
        self.assertEqual(s["instance"], started["instance"])

    def test_manual_return_loop_stale_token_and_no_repeat_after_close(self):
        self.begin(self.v2)
        first = self.rt.step(count)
        self.assertEqual(self.rt.step(count), first)
        self.rt.advance(first["entry"], "recount")
        second = self.rt.step(count)
        self.assertNotEqual(first["entry"], second["entry"])
        with self.assertRaises(ValueError):
            self.rt.advance(first["entry"], "accept")
        self.rt.advance(second["entry"], "accept")
        done = self.rt.step(count)
        self.assertEqual(done["mode"], "closed")
        self.assertEqual(done, self.rt.step(count))
        self.assertEqual(self.rt.audit()["issued"], 3)

    def test_migrate_retires_old_token_snapshots_and_requires_explicit_resume(self):
        self.begin()
        self.rt.step(count)
        old = self.rt.control("pause")
        prev = self.rt.history()
        args = (self.v2, "confirm", old["rev"])
        plan = self.rt.migrate(*args)
        self.assertEqual(self.rt.history(), prev)
        self.assertEqual(plan["next_action"], None)
        self.v2["states"]["verify"]["label"] = "另一版"
        with self.assertRaises(ValueError):
            self.rt.migrate(*args, apply=plan["confirmation"])
        plan = self.rt.migrate(*args)
        mid = self.rt.migrate(*args, apply=plan["confirmation"])
        self.assertEqual(mid["facts"], old["facts"])
        self.assertEqual(self.rt.step(count), mid)
        self.assertEqual(self.rt.history()[:-1], prev)
        with self.assertRaises(ValueError):
            self.rt.migrate(*args, apply=plan["confirmation"])
        self.rt.control("resume")
        with self.assertRaises(ValueError):
            self.rt.advance(old["entry"], "accept")
        with closing(Runtime(self.path)) as reopened:
            reopened.advance(mid["entry"], "accept")
            self.assertEqual(reopened.step(count)["facts"]["verified"], 5)
            self.assertEqual(reopened.audit()["definitions"], 2)

    def test_migration_refuses_missing_input_illegal_version_or_direct_closure(self):
        self.rt.initialize(SAMPLE, self.v1)
        for target in ("end", "verify", "missing"):
            with self.assertRaises(ValueError):
                self.rt.migrate(self.v2, target, 1)
        with self.assertRaises(ValueError):
            self.rt.migrate(self.v1, "count", 1)
        self.assertEqual(len(self.rt.history()), 1)

    def test_concurrent_wake_and_late_observation_during_pause(self):
        s = self.begin()
        claim = self.rt.claim(s["rev"])
        with closing(Runtime(self.path)) as other:
            with self.assertRaises(ValueError):
                other.claim(s["rev"])
            self.assertEqual(other.step(count), claim)
            paused = other.control("pause")
            with self.assertRaises(ValueError):
                other.migrate(self.v2, "count", paused["rev"])
        received = self.rt.observe(claim["entry"], {"total": 5})
        self.assertEqual(received["mode"], "paused")
        self.assertEqual(received, self.rt.step(count))
        self.rt.control("resume")
        self.assertEqual(self.rt.step(lambda *_: self.fail("重复执行"))["stage"], "verify")
        after = self.rt.state()
        self.assertEqual(after, self.rt.observe(claim["entry"], {"total": 5}))
        with self.assertRaises(ValueError):
            self.rt.observe(claim["entry"], {"total": 13})
        self.assertEqual(self.rt.audit()["issued"], 1)

    def test_unmatched_condition_recover_after_migration_without_reexecution(self):
        self.v1["edges"][0]["if"] = {"total": 0}
        self.begin()
        with self.assertRaisesRegex(ValueError, "出口"):
            self.rt.step(count)
        self.assertEqual(self.rt.state()["pending"]["payload"], {"total": 5})
        paused = self.rt.control("pause")
        args = (self.v2, "verify", paused["rev"])
        plan = self.rt.migrate(*args)
        self.assertEqual(plan["received_fields"], ["total"])
        self.rt.migrate(*args, apply=plan["confirmation"])
        self.rt.control("resume")
        self.assertEqual(self.rt.step(count)["mode"], "closed")
        self.assertEqual(self.rt.audit()["issued"], 2)

    def test_cannot_skip_required_evidence(self):
        g = self.v1
        g["edges"] = [dict(g["edges"][0], to="end")]
        del g["states"]["verify"]
        self.begin(g)
        with self.assertRaisesRegex(ValueError, "证据"):
            self.rt.step(count)
        self.assertNotIn("receipt", self.rt.state())
        self.assertEqual(self.rt.state()["pending"]["status"], "received")

    def test_worker_failure_is_not_retried(self):
        s = self.begin()

        def lost(*args):
            raise TimeoutError()

        with self.assertRaises(TimeoutError):
            self.rt.step(lost)
        unknown = self.rt.state()
        self.assertEqual(unknown["reason"], "outcome_unknown")
        self.assertEqual(unknown, self.rt.step(count))
        with self.assertRaises(ValueError):
            self.rt.control("resume")
        with self.assertRaises(ValueError):
            self.rt.migrate(self.v2, "count", unknown["rev"])
        recovered = self.rt.observe(s["entry"], {"total": 5})
        self.assertEqual(recovered["mode"], "paused")
        self.rt.control("resume")
        self.assertEqual(self.rt.step(lost)["stage"], "verify")

    def test_history_changes_detected(self):
        self.begin()
        self.rt.step(count)
        self.rt.db.execute("DELETE FROM journal WHERE seq=2")
        with self.assertRaises(ValueError):
            self.rt.audit()
