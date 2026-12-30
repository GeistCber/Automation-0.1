"""Only the explicit recovery of an unknown attempt may open a second generation."""

from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from verification.translation_crash05 import exercise


class TranslationCrashTests(TestCase):
    def check_recovery(self, case):
        for host in ("codex", "antigravity"):
            with self.subTest(host=host), TemporaryDirectory(prefix="project05-") as tmp:
                report = exercise(Path(tmp), host, case)
                self.assertTrue(report["simulated"])
                self.assertEqual(report["status"], "complete")
                self.assertEqual(report["notifications"], [1, 2, 1])
                self.assertEqual(len(set(report["exits"])), 8)
                self.assertIn(case, report["exits"])

    def test_outbox_committed_but_notification_response_lost(self):
        self.check_recovery("notice")

    def test_reservation_committed_before_model_action(self):
        self.check_recovery("reserved")

    def test_model_action_issued_before_grant_response(self):
        self.check_recovery("issued")

    def test_turn_ended_without_submission(self):
        self.check_recovery("ended")

    def test_manual_pause_before_first_reconciliation(self):
        self.check_recovery("paused_first")
