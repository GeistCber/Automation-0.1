"""Negative checks only alter disposable copies of an entirely synthetic, closed book."""

from contextlib import closing
from hashlib import sha256
from importlib import import_module
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZipFile

from kernel03.graph import digest, encode, load
from verification import book05 as book
from verification import volume05 as v
from verification.test_volume05 import changed


class BookClosureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = TemporaryDirectory(prefix="project05-")
        cls.addClassCleanup(tmp.cleanup)
        cls.root = Path(tmp.name)
        cls.test = book.BookLab(cls.root)
        cls.trace = book.cycle(cls.test)
        cls.final = cls.root / "final"

    def test_closed_coverage_and_manifest(self):
        index = load(self.final / "index.json")
        items = index["paragraphs"]
        self.assertEqual([row["translation"] for row in items], v.TEXTS)
        self.assertEqual([row["sequence"] for row in items], [1, 1, 2, 3, 3])
        self.assertEqual([row["notes"] for row in items], [[], ["1"], [], [], ["1"]])
        self.assertEqual(len(set(row["receipt"] for row in items)), 3)
        self.assertEqual(len(set(row["anchor"] for row in items)), 5)
        self.assertEqual(index["first"], items[0]["anchor"])
        self.assertEqual(index["last"], items[-1]["anchor"])
        self.assertEqual(self.trace["recovered"], ["book.epub", "compile.json", "handover.json"])
        self.assertEqual(self.trace["archive_recovered"], ["close.json"])
        self.assertEqual(self.trace["close"], self.test.step("inspect")["close"])
        with ZipFile(self.final / "archive.zip") as z:
            self.assertIsNone(z.testzip())
            listing = load(self.final / "close.json")["manifest"]
            import json

            files = json.loads(z.read("manifest.json"))
            self.assertEqual(digest(files), listing)
            self.assertEqual(set(files), set(z.namelist()) - {"manifest.json"})
            for name, pin in files.items():
                raw = z.read(name)
                self.assertEqual(raw, (self.root / name).read_bytes())
                self.assertEqual(sha256(raw).hexdigest(), pin)
            self.assertIn("batch-0001/candidate-1.json", files)
            self.assertIn("batch-0001/candidate-2.json", files)
            self.assertIn("final/book.epub", files)

    def test_each_line_has_its_own_stop_and_references(self):
        aux = self.root / "auxiliary"
        sections = load(aux / "chapters.json")
        pages = load(aux / "pages.json")
        self.assertEqual([len(sections["bank"]), len(sections["east"])], [3, 1])
        self.assertEqual(pages["4"][0], pages["5"][0])
        self.assertEqual(pages["5"][1], pages["6"][0])
        self.assertEqual(len(pages["7"]), 1)
        self.assertEqual(self.trace["tracks"]["auxiliary"]["through"], 4)
        self.assertEqual(
            self.trace["tracks"]["auxiliary"]["next"], load(self.final / "index.json")["last"]
        )
        report = load(self.root / "collation/report.json")
        self.assertEqual(report["rules"], "audit-1")
        self.assertEqual(len(report["rows"]), 4)
        self.assertEqual(report["book"], digest(load(self.root / "batch-0003/edition/book.json")))
        self.assertEqual(report["rows"][0]["evidence"]["pages"], [5, 6])
        self.assertEqual(report["rows"][-1]["result"]["translation_quote"], "小船靠了岸")
        for line in ["collation", "auxiliary"]:
            self.assertFalse(self.trace["tracks"][line]["advances_formal"])
            self.assertEqual(len(load(self.root / line / "index.json")["unresolved"]), 1)

    def test_bad_line_requests_fail_before_any_write(self):
        before = book.protected(self.root)
        for line in ("auxiliary", "collation"):
            data = book.line_input(self.test, line)
            other = "collation" if line == "auxiliary" else "auxiliary"
            self.test.step("submit-line", denied=True, **dict(data, actor=book.ROLES[other]))
            self.test.step("submit-line", denied=True, **dict(data, rows=data["rows"][:-1]))
            self.test.step("submit-line", denied=True, **dict(data, target="0" * 64))
            row = data["rows"][0]
            row["questions"] = [dict(question="底本缺页", blocking=True)]
            error = self.test.step("submit-line", denied=True, **data)
            self.assertIn("阻断", error["denied"])
            row["questions"] = []
            if line == "collation":
                row["translation_sha256"] = "0" * 64
            else:
                row["translation"] = '错配注释<fn n="1">甲</fn>'
            self.test.step("submit-line", denied=True, **data)
        self.assertEqual(before, book.protected(self.root))
        self.assertTrue(self.test.step("inspect")["project_complete"])

    def test_approval_does_not_grant_other_roles(self):
        approval = load(self.final / "approval.json")
        self.test.step("approve", denied=True, **dict(approval, actor=book.ROLES["archivist"]))
        self.test.step("approve", denied=True, **dict(approval, evidence="更换意见"))
        self.test.step(
            "compile",
            denied=True,
            actor=book.ROLES["owner"],
            target=self.trace["close"]["evidence"],
        )
        self.test.step(
            "close",
            denied=True,
            actor=book.ROLES["owner"],
            target=approval["target"],
            approval=digest(approval),
        )
        self.test.step(
            "enqueue", 3, denied=True, target=digest(self.trace["batches"][-1]["selection"])
        )
        self.assertFalse((self.root / "batch-0004").exists())

    def test_old_receipt_does_not_hide_missing_evidence(self):
        for name in (
            "batch-0001/candidate-1.json",
            "batch-0002/edition/book.docx",
            "batch-0003/edition/book.pdf",
            "batch-0002.boundary.json",
            "auxiliary/pages.json",
            "auxiliary/batch-0001.json",
            "collation/report.json",
            "final/memory.json",
            "final/book.pdf",
            "final/approval.json",
            "final/archive.zip",
        ):
            path = self.root / name
            with self.subTest(path=name), changed(path):
                path.unlink()
                self.test.step("inspect", denied=True)
                self.assertFalse(path.exists())
        self.assertTrue(self.test.step("inspect")["project_complete"])

    def test_wrong_revision_unknown_successor_tampered_outputs(self):
        for name in (
            "batch-0002/edition/ledger.json",
            "batch-0001/edition/approval.json",
            "batch-0003/context.json",
            "final/book.epub",
            "final/approval.json",
            "final/close.json",
            "charter.json",
        ):
            path = self.root / name
            with self.subTest(path=name), changed(path):
                path.write_bytes(path.read_bytes() + b" ")
                self.test.step("inspect", denied=True)
        for name in (
            "batch-0004.reserved.json",
            "batch-0003/candidate-2.json",
            "batch-0001.event-4.json",
            "batch-0001.boundary.json",
        ):
            path = self.root / name
            try:
                v.lab.exclusive(path, b"{}")
                self.test.step("next", denied=True)
            finally:
                path.unlink()
        self.assertTrue(self.test.step("inspect")["project_complete"])

    def test_returned_draft_requires_original_stop_and_verification(self):
        event = load(self.root / "batch-0001.event-1.json")["event"]
        for name, sql in (
            ("scheduler05.sqlite3", "DELETE FROM decisions WHERE event=?"),
            (
                f"native05-{event}.sqlite3",
                "DELETE FROM delivery WHERE kind='native_receipt_verified' AND ? IS NOT NULL",
            ),
        ):
            path = self.root / "batch-0001" / name
            with self.subTest(name=name), changed(path):
                with closing(sqlite3.connect(path)) as db, db:
                    self.assertEqual(db.execute(sql, (event,)).rowcount, 1)
                self.test.step("inspect", denied=True)
        self.assertEqual(self.test.step("inspect")["close"], self.trace["close"])

    def test_missing_human_decision_or_duplicate_merge_prevents_closure(self):
        event = self.trace["batches"][0]["seal"]["event"]
        path = self.root / "batch-0001" / f"native05-{event}.sqlite3"
        for sql in (
            "DELETE FROM delivery WHERE kind='decision'",
            "DELETE FROM delivery WHERE kind='formal_review'",
            "UPDATE delivery SET kind='merged' WHERE kind='verified'",
        ):
            with self.subTest(sql=sql), changed(path):
                with closing(sqlite3.connect(path)) as db, db:
                    self.assertEqual(db.execute(sql).rowcount, 1)
                self.test.step("inspect", denied=True)
        self.assertEqual(self.test.step("inspect")["close"], self.trace["close"])


class OriginalVolumeTests(unittest.TestCase):
    def test_existing_volume_stays_at_end_even_next_to_new_package(self):
        with TemporaryDirectory(prefix="project05-") as tmp:
            root = Path(tmp)
            old = v.VolumeLab(root)
            build = import_module("packages.project-translation.final_draft")
            self.assertEqual(old.pin, build.VOLUME)
            folder = root / build.VERSION
            pin = build.create(folder)
            old.rules("install", "--source", str(folder), "--expected", pin)
            old.rules(
                "select", "--business", book.NAME, "--version", build.VERSION, "--expected", pin
            )
            result = v.cycle(old)
            self.assertFalse(result["end"]["project_complete"])
            old.charter = book.charter(old.project)
            v.lab.exclusive(root / "charter.json", encode(old.charter).encode())
            book.BookLab.step(old, "inspect", denied=True)
            self.assertEqual(old.step("next"), result["end"])
            self.assertFalse((root / "final").exists())
