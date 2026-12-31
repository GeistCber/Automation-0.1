"""Reopen the P6 synthetic control evidence without any host observer or notification."""

from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from jobs.edition.preview_files import Evidence
from kernel03.graph import digest
from verification.host_control05 import run


class HostControlTests(TestCase):
    def test_revoke_take_control_resume_and_hold_unproved_candidate(self):
        with TemporaryDirectory(prefix="project05-") as tmp:
            root = Path(tmp) / "controls"
            root.mkdir()
            report = run(root)
            self.assertEqual(Evidence(root).document("trace.json"), report)
            self.assertTrue(report["simulated"])
            self.assertFalse(report["real_window_verified"])
            self.assertEqual(report["takeover"], "fixture_operator_control_only")
            self.assertEqual(set(report["hosts"]), {"codex", "antigravity"})
            for host, summary in report["hosts"].items():
                with self.subTest(host=host):
                    folder = root / ("project05-" + host)
                    files = Evidence(folder)
                    before = files.document("confirmed.json")
                    after = files.document("submitted.json")
                    self.assertEqual((before["generation"], after["generation"]), (1, 2))
                    for field in ("host", "event", "batch", "scope", "attempt"):
                        self.assertEqual(before[field], after[field])
                    self.assertEqual(after["host"], host)
                    self.assertNotEqual(before["turn"], after["turn"])
                    self.assertIsNone(before["candidate"])
                    self.assertEqual(after["candidate"][:12], summary["candidate"])
                    self.assertEqual(len(after["candidate"]), 64)
                    self.assertEqual(
                        summary["control"], ["resume_original_only", "verify_retained_only"]
                    )
                    self.assertEqual(summary["status"], "retained_unverified")
                    self.assertIsNone(summary["child"])
                    counts = (summary["claims"], summary["stored"], summary["merged"])
                    self.assertEqual(counts, (2, 1, 0))
                    if host == "codex":
                        expected = ["codex.turn_aborted", "codex.Interrupt"]
                        self.assertEqual(summary["signals"], expected)
                        self.assertEqual(summary["reason"], "interrupted")
                    else:
                        self.assertEqual(summary["signals"], ["antigravity.Stop"])
                        self.assertEqual(summary["reason"], "USER_CANCELED")
                    self._logs(folder, before, after)
                    for path in ("trace.json", "confirmed.json", "submitted.json"):
                        self.assertNotIn(b"submit_token", files.read(path))
                        self.assertNotIn(b"review_token", files.read(path))
                    files.verify()
            with self.assertRaisesRegex(ValueError, "空白"):
                run(root)
            self.assertEqual(Evidence(root).document("trace.json"), report)

    def _logs(self, folder, before, after):
        event = after["event"]
        db = Evidence(folder / "work")
        with db.database("scheduler05.sqlite3") as q:
            history = q.execute("SELECT action,evidence FROM control_history ORDER BY rowid")
            self.assertEqual(
                history.fetchall(),
                [
                    (action, "fixture operator " + digest(record))
                    for record in (before, after)
                    for action in ("stop", "resume")
                ],
            )
            self.assertEqual(q.execute("SELECT COUNT(*) FROM wake_events").fetchone(), (2,))
            votes = q.execute("SELECT 1 FROM decisions WHERE event=?", (event,))
            self.assertIsNone(votes.fetchone())
        with db.database(f"native05-{event}.sqlite3") as order:
            counts = dict(order.execute("SELECT kind,COUNT(*) FROM delivery GROUP BY kind"))
            self.assertEqual(counts["native_outbox"], 2)
            self.assertEqual(counts["native_stop"], 2)
            self.assertEqual(counts["correct"], 1)
            self.assertEqual(counts["pause"], 1)
            self.assertEqual(counts["resume"], 3)
            self.assertEqual(counts["stored"], 1)
            self.assertFalse({"decision", "merged", "verified"} & counts.keys())
        with db.database("stops05.sqlite3") as ledger:
            owner = ledger.execute(
                "SELECT event,generation FROM owners WHERE scope=?", (after["scope"],)
            )
            self.assertEqual(owner.fetchall(), [(event, 2)])
            results = ledger.execute("SELECT 1 FROM results WHERE event=?", (event,))
            self.assertIsNone(results.fetchone())
        db.verify()

    def test_refuse_nonempty_or_unscoped_directory(self):
        with TemporaryDirectory(prefix="project05-") as tmp:
            root = Path(tmp)
            with self.assertRaisesRegex(ValueError, "控制实验"):
                run(root)
            folder = root / "controls"
            original = folder / "existing"
            original.mkdir(parents=True)
            with self.assertRaisesRegex(ValueError, "空白"):
                run(folder)
            self.assertEqual(list(folder.iterdir()), [original])
