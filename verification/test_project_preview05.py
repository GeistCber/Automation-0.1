"""P1 evidence, interference and compatibility checks, on disposable local copies only."""

from contextlib import closing
from pathlib import Path
import os
import sqlite3
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from automation.cli import main
from jobs.edition.preview_files import private_root
from kernel03.graph import digest, encode, load
from verification.preview_project05 import example, fixture, inventory, observe
from verification.test_project_translation05 import material
from verification.translation_handoff05 import Handoff
from verification.translation_series05 import Series


class Copies(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory(prefix="project05-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.project = self.root / "snapshot"

    def check(self, home=None, *, status="observed"):
        before = inventory(self.root)
        with patch("automation.plugins.registered", side_effect=AssertionError("不能加载扩展")):
            report = main(
                ["preview", "--project", str(self.project)]
                + (["--home", str(home)] if home else [])
            )
        self.assertEqual(inventory(self.root), before)
        self.assertEqual(report["status"], status, report["issues"])
        self.assertFalse(report["execution_authorized"])
        self.assertTrue(report["read_only"])
        self.assertEqual(report["editable"], [])
        for forbidden in ('"lease":', '"thread":', '"token":', '"prompt":', '"submit_token":'):
            self.assertNotIn(forbidden, encode(report))
        return report


class ManuscriptTests(Copies):
    def setUp(self):
        super().setUp()
        material(self.root)
        self.state = fixture(self.project, self.root / "input")
        self.checkpoint = self.project / "checkpoint.json"

    def change(self, role, data):
        path = self.project / self.state["refs"][role]
        path.write_bytes(encode(data).encode())
        self.state["file_sha256"][role] = digest(data)
        self.checkpoint.write_bytes(encode(self.state).encode())

    def test_independent_tracks_and_no_current_task_side_effects(self):
        report = self.check()
        self.assertEqual(report["next_check"]["action"], "check_scope")
        self.assertFalse(report["work_copy_supplied"])
        formal = report["tracks"]["formal"]
        self.assertEqual(formal["merged_through"], 1)
        self.assertEqual(formal["delivery_gap"], [])
        self.assertEqual(formal["unresolved"], ["术语待定"])
        self.assertEqual(report["tracks"]["auxiliary"]["candidate"], "B1")
        deep = report["tracks"]["deep_review"]
        self.assertEqual(deep["rule_versions"], ["v3"])
        self.assertEqual(deep["accepted_ranges"], ["essay.P1"])
        self.assertEqual(deep["unresolved"], ["引文来源待核"])
        self.assertEqual(report["queue"]["limits"]["max_source_pages_per_run"], 3)
        self.assertNotIn("前一段。", encode(report))

    def test_missing_checkpoint_never_falls_back_or_creates_anything(self):
        self.checkpoint.rename(self.root / "original")
        report = self.check(status="incomplete")
        self.assertIsNone(report["project"])
        self.assertEqual(report["next_check"]["action"], "inspect_evidence")
        self.assertFalse(self.checkpoint.exists())

    def test_non_preview_control_blocks_every_other_read(self):
        self.state["control"]["mode"] = "active"
        self.checkpoint.write_bytes(encode(self.state).encode())
        report = self.check(status="conflict")
        self.assertEqual(list(report["evidence"]), ["checkpoint.json"])
        self.assertIsNone(report["project"])
        self.assertIsNone(report["queue"])

    def test_conflicting_ledger_stops_without_guessing_from_paragraph_count(self):
        ledger = load(self.project / self.state["refs"]["ledger"])
        ledger["accepted_tasks"]["m1"]["result_section_sha256"] = "0" * 64
        self.change("ledger", ledger)
        report = self.check(status="conflict")
        self.assertIn("ledger.accepted_tasks", report["issues"][0]["source"])
        self.assertIsNone(report["tracks"]["formal"]["merged_through"])
        self.assertIsNone(report["tracks"]["formal"]["delivery_gap"])
        self.assertEqual(report["next_check"]["action"], "reconcile_evidence")

    def test_missing_output_and_unproven_deep_review_are_unknown(self):
        (self.project / "a.pdf").rename(self.root / "unverified.pdf")
        self.state["domain"]["deep_review"]["evidence_refs"] = []
        self.checkpoint.write_bytes(encode(self.state).encode())
        report = self.check(status="incomplete")
        tracks = report["tracks"]
        self.assertIsNone(tracks["formal"]["delivered_through"])
        self.assertIsNone(tracks["deep_review"]["accepted_ranges"])
        self.assertEqual(tracks["formal"]["merged_through"], 1)
        self.assertEqual(report["next_check"]["action"], "inspect_evidence")

    def test_independent_report_and_auxiliary_mismatches_are_both_located(self):
        self.state["domain"]["deep_review"]["rule_versions"] = ["v4"]
        self.state["domain"]["auxiliary"]["candidate_pages"] = ["PA1", "PA3"]
        self.checkpoint.write_bytes(encode(self.state).encode())
        report = self.check(status="conflict")
        self.assertEqual(len(report["issues"]), 2)
        self.assertIsNone(report["tracks"]["auxiliary"])
        self.assertIsNone(report["tracks"]["deep_review"])
        self.assertEqual(report["tracks"]["formal"]["merged_through"], 1)

    def test_stale_approval_and_wrong_artifact_cannot_prove_delivery(self):
        self.change("approval", dict(decision="reject", merge_id="m1"))
        (self.project / "a.pdf").write_bytes(b"wrong bytes")
        report = self.check(status="conflict")
        self.assertEqual(len(report["issues"]), 2)
        self.assertIsNone(report["tracks"]["formal"]["approved_through"])
        self.assertIsNone(report["tracks"]["formal"]["delivered_through"])

    def test_traversal_hardlinks_and_duplicate_fields_fail_closed(self):
        original = self.state["refs"]["book"]
        for invalid in ("../other.json", "C:/other", "dir\\file", "NUL.md", "x:stream"):
            with self.subTest(ref=invalid):
                self.state["refs"]["book"] = invalid
                self.checkpoint.write_bytes(encode(self.state).encode())
                self.assertIsNone(self.check(status="conflict")["tracks"]["formal"])
        self.state["refs"]["book"] = original
        self.checkpoint.write_bytes(encode(self.state).encode())
        os.link(self.project / original, self.root / "link.json")
        self.assertIsNone(self.check(status="conflict")["tracks"]["formal"])
        self.checkpoint.write_bytes(b'{"domain": {}, "domain": {}}')
        self.assertEqual(self.check(status="conflict")["issues"][0]["source"], "checkpoint")

    def test_unsafe_roots_rejected_before_filesystem_probe(self):
        with patch.object(Path, "lstat", side_effect=AssertionError("禁止访问")):
            for path in (Path("."), self.project / "..", self.root / "copy~1"):
                with self.assertRaises(ValueError):
                    private_root(path)

    def test_inconsistent_cursor_and_queue_do_not_select_a_range(self):
        self.state["domain"]["formal"]["cursor_sha256"] = "0" * 64
        self.state["last_confirmed"]["task_id"] = "other"
        self.checkpoint.write_bytes(encode(self.state).encode())
        report = self.check(status="conflict")
        self.assertIsNone(report["queue"])
        self.assertIsNone(report["tracks"]["formal"])
        self.assertEqual(report["next_check"]["action"], "reconcile_evidence")

    def test_recorded_claim_is_not_execution_authority_or_a_credential(self):
        self.state["control"].update(
            active_claim="private-claim", authorization={"token": "secret"}
        )
        self.checkpoint.write_bytes(encode(self.state).encode())
        report = self.check()
        self.assertEqual(report["next_check"]["action"], "check_claim")
        self.assertNotIn("private-claim", encode(report))
        self.assertNotIn("secret", encode(report))

    def test_overlapping_paragraph_numbers_do_not_prove_an_older_edition(self):
        older = load(self.project / "book.json")
        older["outline"][0]["paragraphs"] = ["不同底稿"]
        self.change("delivery_book", older)
        record = load(self.project / "编译记录.json")
        self.change("compile_record", dict(record, book_sha256=digest(older)))
        report = self.check(status="conflict")
        self.assertIsNone(report["tracks"]["formal"]["delivered_through"])
        self.assertEqual(report["next_check"]["action"], "reconcile_evidence")


class WorkOrderTests(Copies):
    def test_gap_before_submitted_candidate_and_lost_compilation_input(self):
        project, lab, event = example(self.root)
        report = observe(project, lab.home)
        self.assertEqual(report["status"], "observed", report["issues"])
        formal = report["tracks"]["formal"]
        self.assertEqual(formal["merged_through"], 20)
        self.assertEqual(formal["approved_through"], 20)
        self.assertEqual(formal["delivered_through"], 15)
        self.assertEqual(formal["delivery_gap"], [16, 20])
        self.assertEqual(report["next_check"]["action"], "check_delivery")
        (order,) = report["orders"]
        self.assertEqual(order["phase"], "submitted")
        self.assertEqual(order["scope"]["batch"], "essay.P21-22")
        self.assertIsNone(order["skill"])
        self.assertEqual(order["package"]["version"], "1.0.0")
        self.assertEqual(order["event"], event)
        after = lab.run("readback", event=event)
        self.assertEqual(after["candidate"], order["candidate"]["sha256"])
        (project / "prior/book.json").rename(self.root / "detached.json")
        missing = self.check(lab.home, status="incomplete")
        self.assertIsNone(missing["tracks"]["formal"]["delivery_gap"])
        self.assertEqual(missing["next_check"]["action"], "inspect_evidence")
        (lab.home / "candidate.json").write_bytes(b"{}")
        self.assertEqual(
            self.check(lab.home, status="conflict")["next_check"]["action"], "reconcile_evidence"
        )

    def test_queued_then_waiting_for_review_after_default_rollback(self):
        lab = Series(self.root)
        fixture(self.project, lab.home / "batches/essay.P2-3/input")
        event = lab.run("queue")
        lab.rollback()
        queued = self.check(lab.home)["orders"][0]
        self.assertEqual(queued["phase"], "queued")
        self.assertEqual(queued["package"]["version"], "1.2.0")
        self.assertFalse((lab.home / f"native05-{event}.sqlite3").exists())
        saved = lab.run("submit", event=event)
        self.assertEqual(lab.run("supervise", event=event)["status"], "review")
        report = observe(self.project, lab.home)
        self.assertEqual(report["next_check"]["action"], "review_candidate")
        order = report["orders"][0]
        self.assertEqual(order["candidate"]["sha256"], saved["candidate"])
        self.assertEqual(order["workflow"], queued["workflow"])
        self.assertNotIn("decision", order)
        self.assertNotIn("copy_receipt", order)
        self.assertIsNone(lab.run("row", event=event)["child"])
        self.assertEqual(lab.run("approve", event=event, decision_only=True), "closed")
        approved = self.check(lab.home)["orders"][0]
        self.assertEqual(approved["decision"], "approve")
        self.assertNotIn("copy_receipt", approved)

    def test_paused_after_correction_retains_the_same_order_and_evidence(self):
        lab = Series(self.root)
        fixture(self.project, lab.home / "batches/essay.P2-3/input")
        event = lab.run("queue")
        self.assertIn("candidate", lab.run("submit", event=event))
        self.assertIsInstance(lab.run("approve", event=event), str)
        middle = lab.run("finish", event=event)
        state = lab.run("recovery", event=middle, first=event, op="start")
        self.assertIn("stop", state)
        held = self.check(lab.home)
        self.assertEqual(held["orders"][1]["phase"], "paused")
        self.assertTrue(held["orders"][1]["correction_recorded"])
        self.assertEqual(held["next_check"]["action"], "respect_pause")
        self.assertIsNone(lab.run("row", event=middle)["child"])

    def test_handoff_receipt_and_queued_successor_do_not_advance_manuscript(self):
        lab = Handoff(self.root, skill=True)
        fixture(self.project, lab.home / "batches/essay.P2-3/input")
        event = lab.run("queue")
        self.assertEqual(lab.run("permit", event=event), "event_only")
        self.assertIn("candidate", lab.run("submit", event=event))
        receipt = lab.run("approve", event=event)
        child = lab.run("finish", event=event)
        lab.rollback()
        report = self.check(lab.home)
        first, second = report["orders"]
        self.assertEqual(first["skill"]["version"], "2.3.4")
        self.assertEqual(first["copy_receipt"], receipt)
        self.assertEqual(first["decision"], "approve")
        self.assertEqual(second["parent"], event)
        self.assertEqual(second["event"], child)
        self.assertEqual(second["package"]["version"], "1.3.0")
        self.assertEqual(second["host"], "antigravity")
        self.assertEqual(report["tracks"]["formal"]["merged_through"], 1)
        self.assertEqual(report["tracks"]["formal"]["delivered_through"], 1)
        with closing(sqlite3.connect(lab.home / "stops05.sqlite3")) as db, db:
            db.execute("UPDATE results SET receipt=?", ("0" * 64,))
        conflict = self.check(lab.home, status="conflict")
        self.assertEqual(conflict["next_check"]["action"], "reconcile_evidence")

    def test_sidecar_and_wrong_project_cannot_be_treated_as_a_clean_snapshot(self):
        lab = Series(self.root)
        fixture(self.project, lab.home / "batches/essay.P2-3/input")
        lab.run("queue")
        path = lab.home / "scheduler05.sqlite3-wal"
        path.write_bytes(b"busy")
        self.assertIn("事务旁文件", self.check(lab.home, status="conflict")["issues"][0]["reason"])
        path.rename(self.root / "sidecar")
        state = load(self.project / "checkpoint.json")
        doc = load(self.project / "book.json")
        doc["title"] = "另一部书"
        (self.project / "book.json").write_bytes(encode(doc).encode())
        state["file_sha256"]["book"] = digest(doc)
        (self.project / "checkpoint.json").write_bytes(encode(state).encode())
        report = self.check(lab.home, status="conflict")
        self.assertTrue(any("工作单与项目" in issue["reason"] for issue in report["issues"]))
