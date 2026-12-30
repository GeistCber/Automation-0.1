"""Every lost response belongs to one frozen handoff in a disposable installation."""

from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from verification import translation_handoff05 as h
from verification.translation_handoff_recovery05 import exercise


class HandoffRecoveryTests(TestCase):
    def check_chain(self, case, route, *, skill=False):
        with TemporaryDirectory(prefix="project05-") as tmp:
            report = exercise(Path(tmp), route, case, skill=skill)
        self.assertTrue(report["simulated"])
        self.assertEqual(report["status"], "complete")
        expected = ["merged", "enqueuing", "enqueued", "mailbox"]
        if case != "stored":
            expected.append(case)
        self.assertEqual(report["exits"], expected + ["store"])
        self.assertEqual(report["notifications"], [1, 1 if case == "stored" else 2, 1])
        self.assertEqual(report["claims"], [1, 2 if case in ("reserved", "issued") else 1, 1])
        self.assertEqual(len(set(report["receipts"])), 3)
        self.assertEqual(report["prefix"], "e4beea65411f")

    def test_lost_notification_and_conflicting_receipts(self):
        for route in (h.FORWARD, h.BACK):
            with self.subTest(route=route):
                self.check_chain("notice", route)

    def test_claim_and_model_action_interrupted_before_grant_returns(self):
        self.check_chain("reserved", h.FORWARD)
        self.check_chain("issued", h.BACK, skill=True)

    def test_stored_before_crash_does_not_open_another_generation(self):
        for route in (h.FORWARD, h.BACK):
            with self.subTest(route=route):
                self.check_chain("stored", route, skill=route == h.FORWARD)

    def test_missing_or_other_receipt_keeps_the_original_candidate(self):
        for route, evidence in ((h.FORWARD, "missing"), (h.BACK, "wrong")):
            with self.subTest(route=route), TemporaryDirectory(prefix="project05-") as tmp:
                report = exercise(Path(tmp), route, "stored", evidence=evidence)
                self.assertEqual(report["status"], "retained_unverified")
                self.assertEqual(report["evidence"], evidence)

    def test_delivery_cannot_be_acknowledged_before_mailbox_exists(self):
        with TemporaryDirectory(prefix="project05-") as tmp:
            run = h.Handoff(Path(tmp))
            event = run.run("queue")
            self.assertEqual(run.run("reserve", event=event), "uncertain")
            self.assertEqual(run.run("boundary", event=event, first=event, point="empty"), event)
            self.assertEqual(run.run("trace", event=event)[0]["phase"], "not_materialized")
