"""Recovery must retain the exact middle candidate and its original evidence boundary."""

from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from verification.translation_recovery05 import exercise


class TranslationRecoveryTests(TestCase):
    def check_both(self, evidence, expected):
        for host in ("codex", "antigravity"):
            with self.subTest(host=host), TemporaryDirectory(prefix="project05-") as tmp:
                result = exercise(Path(tmp), host, evidence)
                self.assertTrue(result["simulated"])
                self.assertEqual(result["status"], expected)
                if evidence == "valid":
                    self.assertEqual(result["claims"], [1, 2, 1])
                else:
                    self.assertIsNone(result["child"])

    def test_correct_stop_reclaim_store_stop_and_resume_for_verification_only(self):
        self.check_both("valid", "complete")

    def test_missing_receipt_keeps_original_candidate_without_retry(self):
        self.check_both("missing", "retained_unverified")

    def test_other_candidate_receipt_cannot_advance_or_requeue(self):
        self.check_both("wrong", "retained_unverified")

    def test_manual_pause_cannot_borrow_a_previous_generation_interrupt(self):
        self.check_both("open", "pending_or_unmatched")
