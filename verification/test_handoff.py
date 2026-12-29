"""No network, credentials, or user database. \
Exercise the transfer controls separately from model quality."""

import json
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from adapters.antigravity_acp import AcpError, Antigravity, parse_answer
from kernel.engine import control, current, verify_memory
from kernel.memory import Memory
from kernel.transfer import checkpoint, handoff
from main import engine
from verification.offline import Inventory, Local


class SecondHost(Local):
    name = "different-local-executor"

    def bind(self):
        return {"thread": "temporary-session", "adapter": self.name}

    def request_id(self):
        return "read-turn"

    def read_memory(self, view):
        self.view = view
        last = view["receipts"][-1]
        return dict(
            instance=view["instance"],
            revision=view["revision"],
            previous_executor=view["previous_executor"],
            last_batch=last["batch_id"],
            last_effect=last["effect_id"],
            stop_reason=view["last_stop"]["reason"],
            next_batch=view["batches"][len(view["receipts"])]["id"],
        )


class HandoffTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "memory.sqlite3"
        self.mem = Memory(self.path, create=True)
        self.addCleanup(self.mem.close)
        self.job = Inventory()
        self.job.items = {**self.job.items, "C": [17, 19]}
        self.mem.initialize(self.job.plan(), None)
        control(self.mem, "enable")
        engine(self.mem).wake(self.job, Local)
        control(self.mem, "stop")
        self.before = self.path.read_bytes()

    def test_read_only_in_new_process_context(self):
        with closing(Memory(self.path, readonly=True)) as mem:
            host = SecondHost()
            data = handoff(engine(mem), self.job, host, False)
            self.assertEqual(data["ack"]["next_batch"], "B")
            self.assertEqual(data["ack"]["stop_reason"], "manual_hold")
            self.assertNotIn("next_batch", host.view)
            self.assertNotIn("answer", host.view["receipts"][0])
        self.assertEqual(self.before, self.path.read_bytes())

    def test_switched_host_one_batch_only(self):
        rec = self.mem.records("receipts")
        plan = self.mem.state()["plan"]
        response = handoff(engine(self.mem), self.job, SecondHost(), True)
        self.assertEqual(response["result"], "closed")
        state = self.mem.state()
        receipts, events = verify_memory(self.mem, state)
        self.assertEqual(receipts[:1], rec)
        self.assertEqual(plan, state["plan"])
        self.assertEqual(
            (receipts[-1]["answer"], receipts[-1]["binding"]["adapter"]), (13, SecondHost.name)
        )
        self.assertEqual((state["mode"], current(state)["id"]), ("paused", "C"))
        self.assertEqual(engine(self.mem).wake(self.job, Local), "wait_for_user")
        self.assertEqual(sum(e["kind"] == "handoff_confirmed" for e in events), 1)

    def test_stale_or_wrong_ack(self):
        _, expected = checkpoint(self.mem)
        for key in expected:
            host = SecondHost()
            with patch.object(host, "read_memory", return_value={**expected, key: "wrong"}):
                with self.assertRaises(ValueError):
                    handoff(engine(self.mem), self.job, host, True)
            self.assertEqual(self.before, self.path.read_bytes())

    def test_control_change_during_read(self):
        host = SecondHost()

        def update(view):
            control(self.mem, "stop")
            return SecondHost.read_memory(host, view)

        with patch.object(host, "read_memory", side_effect=update):
            with self.assertRaisesRegex(ValueError, "记忆已改变"):
                handoff(engine(self.mem), self.job, host, True)
        self.assertEqual(self.mem.state()["mode"], "paused")
        self.assertEqual(self.mem.state()["done"], 1)
        self.assertFalse(any(x["kind"] == "handoff_confirmed" for x in self.mem.records("events")))

    def test_acp_resource_and_quota_failure(self):
        host = Antigravity(__file__)
        host.thread_id = "local-fake-session"

        def reject(method, payload):
            self.assertEqual(method, "session/prompt")
            view = json.loads(payload["prompt"][1]["resource"]["text"])
            self.assertEqual(view, checkpoint(self.mem)[0])
            return parse_answer("429 RESOURCE_EXHAUSTED Individual quota reached.")

        with patch.object(host, "call", side_effect=reject):
            with self.assertRaises(AcpError) as error:
                handoff(engine(self.mem), self.job, host, True)
            self.assertEqual(error.exception.code, "quota")
        self.assertEqual(self.before, self.path.read_bytes())

    def test_acp_session_changed(self):
        host = SecondHost()
        with patch.object(
            host, "bind", side_effect=[host.bind(), {"thread": "other", "adapter": host.name}]
        ):
            with self.assertRaisesRegex(ValueError, "会话"):
                handoff(engine(self.mem), self.job, host, True)
        self.assertEqual(self.mem.state()["done"], 1)
        self.assertIsNone(self.mem.state()["active"])
        self.assertEqual(self.mem.state()["mode"], "paused")
