"""Exercise the 0.4 adapters with a temporary 0.3 store and the offline model only."""
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from actions04.demo import demo_flow, demo_seed
from actions04.host import Host, invoke
from kernel03.runtime import Runtime


class Protocol04Tests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "offline.sqlite3"
        self.flow = demo_flow()
        self.actions = [self.flow["states"][s]["action"]
                        for s in ("prepare", "model", "verify", "human")]
        self.assertNotIn("codex.review", self.actions)
        with closing(Runtime(self.path, create=True)) as rt:
            rt.initialize(Host().bind(demo_seed(), self.flow), self.flow)
            rt.control("resume")

    def reach(self, target):
        with closing(Runtime(self.path)) as rt:
            host = Host()
            for stage in ("prepare", "model", "verify", "human"):
                s = rt.state()
                self.assertEqual(s["stage"], stage)
                if stage == target:
                    return s
                host.step(rt)
        self.fail(f"Unexpected target {target}")

    def test_pause_after_model_reopen_and_accept_once(self):
        after_model = self.reach("verify")
        self.assertTrue({"request", "answer", "evidence"} <= after_model["facts"].keys())
        with closing(Runtime(self.path)) as rt:
            paused = rt.control("pause")
            prefix = rt.history()
        with closing(Runtime(self.path)) as rt:
            host = Host()
            host.step(rt)
            self.assertEqual(rt.state(), paused)
            self.assertEqual(rt.history(), prefix)
            rt.control("resume")
            human = host.step(rt)
            self.assertEqual(human["stage"], "human")
            self.assertIn("proof", human["facts"])
            for key in ("request", "answer", "evidence"):
                self.assertEqual(human["facts"][key], after_model["facts"][key])
            self.assertEqual(rt.history()[:len(prefix)], prefix)
        with closing(Runtime(self.path)) as rt:
            host = Host()
            self.assertEqual(rt.state(), human)
            host.decide(rt, human["entry"], "approve", "simulation")
            done = rt.state()
            self.assertEqual((done["mode"], done["stage"]), ("closed", "accepted"))
            self.assertIn("decision", done["facts"])
            self.assertIn("receipt", done)
            host.step(rt)
            self.assertEqual(rt.state(), done)
            issued = [e["detail"]["action"] for e in rt.history() if e["kind"] == "issued"]
            self.assertEqual(issued, self.actions)
            self.assertEqual(rt.audit()["received"], len(issued))

    def test_human_requires_current_token_even_after_repeated_wakes(self):
        human = self.reach("human")
        with closing(Runtime(self.path)) as rt:
            host = Host()
            before = rt.history()
            for _ in range(2):
                host.step(rt)
            self.assertNotIn("decision", rt.state()["facts"])
            self.assertNotIn("receipt", rt.state())
            with self.assertRaises(ValueError):
                host.decide(rt, "obsolete", "approve", "simulation")
            self.assertEqual(rt.history(), before)
            self.assertEqual(rt.state(), human)
            self.assertEqual(rt.audit()["issued"], 3)

    def test_manual_pause_has_priority_and_rejection_is_final(self):
        human = self.reach("human")
        with closing(Runtime(self.path)) as rt:
            host = Host()
            paused = rt.control("pause")
            with self.assertRaises(ValueError):
                host.decide(rt, human["entry"], "approve", "simulation")
            self.assertEqual(rt.state(), paused)
            rt.control("resume")
            host.decide(rt, human["entry"], "reject", "simulation")
            rejected = rt.state()
            self.assertEqual((rejected["mode"], rejected["stage"]), ("closed", "rejected"))
            self.assertIn("decision", rejected["facts"])
        with closing(Runtime(self.path)) as rt:
            before = rt.history()
            with self.assertRaises(ValueError):
                Host().decide(rt, human["entry"], "approve", "simulation")
            self.assertEqual(rt.history(), before)
            self.assertEqual(rt.state(), rejected)
            self.assertEqual(rt.audit()["issued"], 4)

    def test_outstanding_model_is_not_dispatched_a_second_time(self):
        model = self.reach("model")
        with closing(Runtime(self.path)) as rt:
            claimed = rt.claim(model["rev"])
        with closing(Runtime(self.path)) as rt:
            Host().step(rt)
            self.assertEqual(rt.state(), claimed)
            info = rt.audit()
            self.assertEqual((info["issued"], info["received"]), (2, 1))

    def test_pause_while_model_runs_keeps_reply_for_resume(self):
        model = self.reach("model")

        def pause_then_reply(path, spec, packet):
            self.assertEqual(packet["token"], model["entry"])
            self.assertEqual(set(packet["inputs"]), set(spec["needs"]))
            self.assertNotIn("decision", packet)
            with closing(Runtime(self.path)) as other:
                other.control("pause")
            return invoke(path, spec, packet)

        with closing(Runtime(self.path)) as rt, patch("actions04.host.invoke", pause_then_reply):
            paused = Host().step(rt)
            self.assertEqual(paused["mode"], "paused")
            self.assertEqual(paused["pending"]["status"], "received")
            payload = paused["pending"]["payload"]
        with closing(Runtime(self.path)) as rt, patch("actions04.host.invoke") as worker:
            rt.control("resume")
            resumed = Host().step(rt)
            worker.assert_not_called()
            self.assertEqual(resumed["stage"], "verify")
            self.assertEqual(resumed["facts"]["answer"], payload["answer"])
            self.assertEqual(resumed["facts"]["evidence"], payload["evidence"])
            self.assertEqual(rt.audit()["issued"], 2)

    def test_replayed_model_receipt_cannot_create_another_result(self):
        verified = self.reach("verify")
        with closing(Runtime(self.path)) as rt:
            received = [e for e in rt.history() if e["kind"] == "received"]
            p = received[-1]["state"]["pending"]
            self.assertEqual(p["action"], self.actions[1])
            self.assertEqual(rt.observe(p["token"], p["payload"]), verified)
            with self.assertRaises(ValueError):
                rt.observe(p["token"], {**p["payload"], "answer": {"conflict": True}})
            self.assertEqual(rt.state(), verified)
            self.assertEqual(rt.audit()["received"], 2)
