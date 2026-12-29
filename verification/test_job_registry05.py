"""Public MCP bytes and explicit job capabilities, without any host or work queue."""

from dataclasses import replace
from hashlib import sha256
import json
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from jobs.edition import memory
from jobs.registry import JOBS, Job, adapter_for, output_for
from jobs.schema import TEXT, obj
from kernel03.graph import load
from pull05 import mcp, plan


SAMPLES = Path(__file__).resolve().parents[1] / "extensions" / "business05"


class JobRegistryTest(TestCase):
    def test_original_tool_bytes_including_property_order(self):
        # Captured independently from archive 04 (8515f65), without sorting keys.
        tools = json.dumps(mcp.TOOLS, ensure_ascii=False).encode()
        self.assertEqual(
            sha256(tools).hexdigest(),
            "21aae6cda373f772c0dd207014a1f600f8540ef217f18c901ce3628c51fec10e",
        )
        listing = mcp.dispatch(None, {"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        wire = json.dumps(listing, ensure_ascii=True, allow_nan=False).encode()
        self.assertEqual(
            sha256(wire).hexdigest(),
            "a0c16792a925d8ec5bf443462115d78891c69c1f53026c66cc7afd470ada4562",
        )

    def test_factories_and_ledgers_are_scoped_to_the_registered_job(self):
        first = adapter_for("edition")
        first.confirm_status = "仅此实例"
        self.assertNotEqual(adapter_for("edition").confirm_status, first.confirm_status)
        self.assertIs(output_for("edition"), memory)
        self.assertIsNone(output_for("inventory"))
        self.assertIsNone(output_for("translation"))
        self.assertIsNone(output_for("jobs.edition.memory"))
        with self.assertRaises(ValueError):
            adapter_for("jobs.edition.adapter.Edition")

    def test_local_grant_belongs_to_the_registration_and_can_be_withheld(self):
        local = load(SAMPLES / "local-plan.json")
        self.assertEqual(plan.check(local), local)
        with patch.dict(JOBS, inventory=replace(JOBS["inventory"], local_modes=False)):
            with self.assertRaisesRegex(ValueError, "本地执行"):
                plan.check(local)
        for name in ("translation", "edition"):
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, "本地执行"):
                plan.check({**local, "business": name})

    def test_tool_contracts_follow_registration_without_relaxing_the_envelope(self):
        count = {"inventory": JOBS["inventory"]}
        self.assertNotIn("progress", mcp._tools(count))
        report = Job(lambda *_: object(), obj({"unit": TEXT}), ("确认状态", {"state": TEXT}))
        tools = mcp._tools({**count, "report": report})
        lease = {"event": "event", "token": "lease"}
        submit = {**lease, "answer": {"unit": "fixture"}}
        self.assertTrue(mcp._matches(submit, tools["submit"][1]))
        self.assertFalse(mcp._matches(submit, mcp.TOOLS["submit"][1]))
        self.assertTrue(mcp._matches({**lease, "state": "ok"}, tools["progress"][1]))
        self.assertFalse(mcp._matches({"state": "ok"}, tools["progress"][1]))
        mixed = mcp._tools({**JOBS, "report": report})
        self.assertTrue(mcp._matches({**lease, "state": "ok"}, mixed["progress"][1]))
        with self.assertRaisesRegex(ValueError, "领取字段"):
            mcp._tools({"report": replace(report, progress=("覆盖", {"token": {}}))})
