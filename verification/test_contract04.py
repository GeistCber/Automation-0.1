"""Check the protocol boundary with no external actions, model calls or book access."""

from pathlib import Path
from tempfile import TemporaryDirectory
import json
import unittest
from unittest.mock import patch

from actions04.demo import demo_flow, demo_seed
from actions04.host import Host, ROOT
from jobs.review04 import make_request
from jobs.descartes import Review, SCHEMA
from kernel03.graph import load
from kernel03.runtime import Runtime


class Contract04(unittest.TestCase):
    def setUp(self):
        work = TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.db = Runtime(Path(work.name) / "state.db", create=True)
        self.addCleanup(self.db.close)
        self.host = Host()

    def model_state(self):
        seed = demo_seed()
        seed["grants"]["codex.review"] = "model"
        seed["mode"] = "live"
        flow = load(ROOT / "review.json")
        self.db.initialize(self.host.bind(seed, flow), flow)
        self.db.control("resume")
        return self.host.step(self.db)

    def test_call_needs_explicit_permission_and_budget(self):
        s = self.model_state()
        with patch("actions04.host.invoke") as run:
            with self.assertRaisesRegex(ValueError, "--live"):
                self.host.step(self.db)
            with self.assertRaisesRegex(ValueError, "上限"):
                self.host.step(self.db, live=True)
            run.assert_not_called()
        self.assertEqual(s, self.db.state())

    def test_unapproved_model_or_effect_is_blocked(self):
        flow = load(ROOT / "review.json")
        seed = demo_seed()
        with self.assertRaisesRegex(ValueError, "没有授权"):
            self.host.bind(seed, flow)
        seed["grants"]["codex.review"] = "local"
        with self.assertRaisesRegex(ValueError, "权限"):
            self.host.bind(seed, flow)

    def test_quote_limits_are_in_the_bound_schema_only(self):
        source = demo_seed()["fixed"]["source"]
        source["limits"] = "quotes-v1"
        job = Review(None)
        job.pairs = {row["line"]: row for row in source["rows"]}
        request = make_request(job, source)
        fields = request["schema"]["properties"]["rows"]["items"]["properties"]
        self.assertEqual(fields["latin"]["maxLength"], 45)
        self.assertEqual(fields["chinese"]["minLength"], 5)
        self.assertNotIn("maxLength", SCHEMA["properties"]["rows"]["items"]["properties"]["latin"])

    def test_token_mismatch_never_advances(self):
        self.db.initialize(self.host.bind(demo_seed(), demo_flow()), demo_flow())
        self.db.control("resume")
        with patch("actions04.host.subprocess.run") as proc:
            proc.return_value.returncode = 0
            proc.return_value.stdout = json.dumps(
                {"token": "not-current", "result": {"request": {}}}
            )
            with self.assertRaisesRegex(ValueError, "令牌"):
                self.host.step(self.db)
            self.assertEqual(self.db.state()["reason"], "outcome_unknown")
            self.host.step(self.db)
            self.assertEqual(proc.call_count, 1)

    def test_decision_cannot_be_simulated_in_live_mode(self):
        seed = demo_seed()
        seed["mode"] = "live"
        self.db.initialize(self.host.bind(seed, demo_flow()), demo_flow())
        self.db.control("resume")
        for _ in range(3):
            s = self.host.step(self.db)
        with self.assertRaisesRegex(ValueError, "复核来源"):
            self.host.decide(self.db, s["entry"], "approve", "simulation")
        self.assertEqual(self.db.state(), s)

    def test_changed_package_blocks_before_claim(self):
        flow = demo_flow()
        seed = self.host.bind(demo_seed(), flow)
        seed["packages"]["text.prepare"]["implementation"] = "0" * 64
        self.db.initialize(seed, flow)
        before = self.db.control("resume")
        with self.assertRaisesRegex(ValueError, "实现已变"):
            self.host.step(self.db)
        self.assertEqual(self.db.state(), before)
