"""The event inbox owns notification attempts, not the actual business job."""

from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from pull05.events import Inbox, demo


class EventTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "test.db"

    def test_offline_and_replayed_input_preserve_due_time(self):
        with Inbox(self.path) as box:
            event = box.put("external:1", "external", {"id": 7}, event="1" * 32)
            box.defer(event, 99)
        with Inbox(self.path) as box:
            self.assertEqual(box.put("external:1", "external", {"id": 7}), event)
            self.assertIsNone(box.take(now=98))
            self.assertEqual(box.due(99), [box.get(event)])
            with self.assertRaises(ValueError):
                box.put("external:1", "external", {"id": 8})
            with self.assertRaises(ValueError):
                box.put("external:1", "external", {"id": 7}, event="2" * 32)

    def test_sources_and_due_order(self):
        with Inbox(self.path) as box:
            box.put("later", "timer", {}, due=40)
            manual = box.put("first", "manual", {})
            box.put("result", "result", {"previous": "a"}, due=30)
            self.assertEqual(box.take(now=20)["event"], manual)
            self.assertEqual([e["trigger"] for e in box.due(39)], ["result"])
            self.assertEqual([e["trigger"] for e in box.due(40)], ["result", "timer"])
            for invalid in (None, -1, True, float("inf"), float("nan")):
                with self.assertRaises(ValueError):
                    box.put("timer", "timer", {}, due=invalid)

    def test_concurrent_takers_and_restart_cannot_blindly_retry(self):
        with Inbox(self.path) as box:
            event = box.put("click:1", "manual", {})

        def reserve(_):
            with Inbox(self.path) as box:
                return box.take(event)

        with ThreadPoolExecutor(max_workers=4) as pool:
            winners = [item for item in pool.map(reserve, range(4)) if item]
        self.assertEqual(len(winners), 1)
        with Inbox(self.path) as box:
            self.assertEqual(box.get(event)["state"], "uncertain")
            self.assertIsNone(box.take(now=1e11))
            with self.assertRaises(ValueError):
                box.defer(event, 1e12)
            self.assertEqual(len(box.attempts(event)), 1)

    def test_reconciliation_is_attempt_bound_and_idempotent(self):
        with Inbox(self.path) as box:
            event = box.put("click:1", "manual", {})
            first = box.take()["attempt"]
            for attempt, proof in [("wrong", "ok"), (first, "")]:
                with self.assertRaises(ValueError):
                    box.reconcile(event, attempt, "not_sent", proof)
            self.assertIsNone(box.take())
            box.reconcile(event, first, "not_sent", "offline")
            second = box.take()["attempt"]
            self.assertNotEqual(first, second)
            box.reconcile(event, first, "not_sent", "offline")
            with self.assertRaises(ValueError):
                box.reconcile(event, first, "delivered", "late")
            self.assertEqual(box.get(event)["attempt"], second)
            state = box.reconcile(event, second, "delivered", "read")
            self.assertEqual(state, box.reconcile(event, second, "delivered", "read"))
            self.assertEqual(box.put("click:1", "manual", {}), event)
            self.assertIsNone(box.take())
            self.assertEqual(
                [item["outcome"] for item in box.attempts(event)], ["not_sent", "delivered"]
            )

    def test_demo_is_json_and_offline(self):
        out = json.loads(json.dumps(demo()))
        self.assertTrue(out["重复事件合并"])
        self.assertTrue(out["重启后未重发"])
        self.assertEqual(out["对账状态"], "delivered")
