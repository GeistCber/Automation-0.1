"""Simulated ACP only. No live CLI, user account, previous instance or book."""

import importlib.util
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

from kernel03.graph import digest


PACKAGE = Path(__file__).resolve().parents[1] / "extensions" / "actions04" / "antigravity.review"
SPEC = importlib.util.spec_from_file_location("antigravity_review04", PACKAGE / "run.py")
plugin = importlib.util.module_from_spec(SPEC)
with patch.object(sys, "path", sys.path.copy()):
    SPEC.loader.exec_module(plugin)


class AntigravityAction(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ, AUTOMATION_AGY=sys.executable)
        env.start()
        self.addCleanup(env.stop)
        factory = patch.object(plugin, "Antigravity", autospec=True)
        self.constructor = factory.start()
        self.addCleanup(factory.stop)
        self.host = self.constructor.return_value.__enter__.return_value

        self.view = {
            "instance": "prior",
            "revision": 26,
            "previous_executor": "codex-app-server",
            "mode": "paused",
            "last_stop": {"reason": "manual_hold", "closed_at_request": 2},
            "task": "test-review",
            "batches": [
                {"id": "a", "lines": [7, 8]},
                {"id": "b", "lines": [9, 10]},
                {"id": "c", "lines": [11, 12]},
            ],
            "receipts": [
                {"batch_id": "a", "effect_id": "first"},
                {"batch_id": "b", "effect_id": "last"},
            ],
        }
        self.expected = {
            "instance": "prior",
            "revision": 26,
            "previous_executor": "codex-app-server",
            "last_batch": "b",
            "stop_reason": "manual_hold",
            "next_batch": "c",
            "last_effect": "last",
        }
        self.request = {"prompt": "synthetic job", "schema": {"type": "object"}}
        self.packet = {
            "api": 1,
            "token": "t",
            "inputs": {
                "request": self.request,
                "handoff": {"view": self.view, "expected": self.expected},
            },
        }
        self.binding = {
            "adapter": "antigravity-acp",
            "transport": "acp-stdio",
            "server_pid": 123,
            "model": "gemini-test",
            "version": "1.0",
            "thread": "sess",
        }
        self.transport = {
            "turn": "sess/rpc-4",
            "status": "completed",
            "observed": ["session/update:agent_message_chunk", "session/prompt:end_turn"],
        }
        self.answer = {"attempt": "test", "batch": "c", "rows": []}
        self.host.bind.return_value = self.binding
        self.host.quota.return_value = 90
        self.host.read_memory.return_value = self.expected.copy()
        self.host.request_id.side_effect = (
            lambda: self.transport["turn"] if self.host.execute.called else "sess/rpc-3"
        )
        self.started = "sess/rpc-4"

        def execute(request, started):
            started(self.started)
            return self.answer, self.transport

        self.host.execute.side_effect = execute

    def test_two_turns_same_session_with_only_view_in_first_turn(self):
        reply = plugin.run(self.packet)
        self.assertEqual(reply["token"], "t")
        self.assertEqual(reply["result"]["answer"], self.answer)
        evidence = reply["result"]["evidence"]
        self.assertEqual(evidence["binding"], self.binding)
        self.assertEqual(evidence["transport"], self.transport)
        self.assertEqual(evidence["handoff"]["ack"], self.expected)
        self.assertEqual(evidence["handoff"]["request"], "sess/rpc-3")
        self.assertEqual(evidence["handoff"]["view_digest"], digest(self.view))
        self.host.read_memory.assert_called_once_with(self.view)
        self.assertEqual(self.host.execute.call_args.args[0], self.request)
        self.assertEqual(
            [c[0] for c in self.host.method_calls if c[0] in ("read_memory", "execute")],
            ["read_memory", "execute"],
        )
        self.constructor.return_value.__exit__.assert_called_once()

    def test_wrong_ack_never_receives_job(self):
        for key, wrong in (
            ("instance", "other"),
            ("revision", 25),
            ("revision", 26.0),
            ("previous_executor", "antigravity-acp"),
            ("last_batch", "a"),
            ("stop_reason", "quota"),
            ("next_batch", "b"),
            ("last_effect", "first"),
        ):
            with self.subTest(key=key, wrong=wrong):
                self.host.read_memory.return_value = {**self.expected, key: wrong}
                with self.assertRaises((ValueError, RuntimeError)):
                    plugin.run(self.packet)
                self.host.execute.assert_not_called()

    def test_unavailable_quota_blocks_both_turns(self):
        for remaining in (None, 0, False, 101):
            with self.subTest(remaining=remaining):
                self.host.quota.return_value = remaining
                with self.assertRaises((ValueError, RuntimeError)):
                    plugin.run(self.packet)
                self.host.read_memory.assert_not_called()
                self.host.execute.assert_not_called()

    def test_matching_start_and_finish_in_another_session_rejected(self):
        self.started = self.transport["turn"] = "other/rpc-4"
        with self.assertRaises((ValueError, RuntimeError)):
            plugin.run(self.packet)
        self.host.execute.assert_called_once()

    def test_replayed_ack_turn_is_not_a_review(self):
        self.started = self.transport["turn"] = "sess/rpc-3"
        with self.assertRaises((ValueError, RuntimeError)):
            plugin.run(self.packet)

    def test_mismatched_started_turn_rejected(self):
        self.started = "sess/rpc-5"
        with self.assertRaises((ValueError, RuntimeError)):
            plugin.run(self.packet)

    def test_non_acp_transport_evidence_rejected(self):
        self.transport["observed"] = ["item/completed:agentMessage", "turn/completed"]
        with self.assertRaises((ValueError, RuntimeError)):
            plugin.run(self.packet)
