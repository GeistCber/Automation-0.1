"""Quota and Windows wake policy. No OS tasks or network calls made by these tests."""

import json
import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from adapters.antigravity_quota import parse_usage, QuotaUnknown
from adapters.antigravity_acp import AcpError
from kernel.wakeup import run_once, status


def usage(weekly="0%", short="disabled", reset="2026-12-31T08:26:34Z"):
    lines = [
        f"Gemini Models\tWeekly Limit Remaining\t{weekly}\t{reset}",
        f"Gemini Models\tFive Hour Limit Remaining\t{short}\t",
        "Claude and GPT models\tWeekly Limit Remaining\t100%\t",
    ]
    return parse_usage(json.dumps({"status": "SUCCESS", "response": "\r\n".join(lines)}))


class SimulatedWork:
    exe = "offline"

    def __init__(self):
        self.issued = 0
        self.finished = False
        self.interrupted = False

    def inspect(self):
        if self.interrupted:
            raise ValueError("pending_attempt")
        return {"phase": "verified" if self.finished else "waiting"}

    def verify_binary(self):
        pass

    def dispatch(self, before_resume):
        before_resume()
        self.issued += 1
        self.finished = True


class WakeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / "wake.sqlite3"
        self.clock = datetime(2026, 12, 31, 8, 20, tzinfo=timezone.utc)
        self.job = SimulatedWork()
        self.calls = 0
        self.reading = usage()
        self.closed = False

    def quota(self, exe):
        self.calls += 1
        if isinstance(self.reading, Exception):
            raise self.reading
        return self.reading

    def wake(self, census=None):
        return run_once(
            self.db,
            "test",
            lambda: self.job,
            self.quota,
            census or (lambda: {"absent": self.closed}),
            lambda: self.clock,
        )

    def test_strict_quota_windows(self):
        self.assertEqual(usage()["remaining"], 0)
        self.assertEqual(usage("99%", "3%")["remaining"], 3)
        self.assertEqual(usage("1.2%")["remaining"], 1.2)
        for invalid in ["unknown", "", "disabled", "101%", "-1%", "1,3%"]:
            with self.assertRaises(QuotaUnknown):
                usage(invalid)
        with self.assertRaises(QuotaUnknown):
            parse_usage(
                '{"status":"SUCCESS","response":"Gemini Models\\tWeekly Limit Remaining\\t10%"}'
            )

    def test_scheduled_sleep_exit_then_reset(self):
        self.assertEqual(self.wake()["decision"], "wait_quota")
        self.assertEqual(self.wake()["decision"], "sleeping")
        self.assertEqual(self.calls, 1)
        self.closed = True
        self.assertIsNotNone(self.wake()["exit_checked"])
        self.assertEqual(self.calls, 2)
        self.clock += timedelta(minutes=8)
        self.assertEqual(self.wake()["decision"], "wait_quota")
        self.assertEqual(self.job.issued, 0)
        self.reading = usage("80%", "38%", "2027-01-07T08:26:34Z")
        self.clock += timedelta(minutes=20)
        self.assertEqual(self.wake()["decision"], "completed")
        self.assertEqual(self.wake()["decision"], "completed")
        self.assertEqual(self.job.issued, 1)
        self.assertEqual(status(self.db)["receipt"]["phase"], "verified")

    def test_desktop_open_never_consumes_batch(self):
        self.reading = usage("90%")
        self.assertEqual(self.wake()["decision"], "wait_exit")
        self.assertEqual(self.wake()["decision"], "wait_exit")
        self.assertEqual(self.calls, 1)
        self.assertEqual(self.job.issued, 0)
        self.closed = True
        self.assertEqual(self.wake()["decision"], "completed")
        self.assertEqual(self.calls, 2)

    def test_desktop_reopens_before_resume(self):
        self.reading = usage("45%")
        views = iter([True, True, False])
        self.assertEqual(self.wake(lambda: {"absent": next(views)})["decision"], "wait_exit")
        self.assertEqual(self.job.issued, 0)

    def test_outage_does_not_dispatch(self):
        self.reading = QuotaUnknown("incomplete_gemini_windows")
        self.assertEqual(self.wake()["decision"], "retry_read_only")
        self.assertEqual(self.wake()["decision"], "sleeping")
        self.assertEqual(self.job.issued, 0)

    def test_rate_limited_response_and_lost_outcome(self):
        self.reading = usage("25%")
        self.closed = True

        def refuse(_):
            raise AcpError("not logged", "quota")

        self.job.dispatch = refuse
        self.assertEqual(self.wake()["decision"], "retry_read_only")
        self.job.interrupted = True
        self.assertEqual(self.wake()["decision"], "needs_review")
        self.job.interrupted = False
        self.assertEqual(self.wake()["decision"], "needs_review")
        self.assertEqual(self.calls, 1)

    def test_concurrent_and_preexisting_receipt(self):
        self.wake()
        db = sqlite3.connect(self.db, isolation_level=None)
        try:
            db.execute("BEGIN IMMEDIATE")
            self.assertEqual(self.wake()["decision"], "busy")
        finally:
            db.close()
        self.job.finished = True
        self.assertEqual(self.wake()["decision"], "completed")
        self.assertEqual(self.job.issued, 0)
