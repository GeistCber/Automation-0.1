"""Read the incremental proofs without contacting an execution host."""

from copy import deepcopy
from importlib import import_module
from io import BytesIO
import re
import unittest
from xml.etree import ElementTree as xml
from zipfile import ZipFile

from kernel03.graph import digest


class VolumeProofTests(unittest.TestCase):
    def setUp(self):
        base = import_module("packages.project-translation.formal_template")
        self.proof = import_module("packages.project-translation.volume_template").make(base)
        self.a = dict(id="a", title="甲 & 乙", paragraphs=["风起。", '潮落。<fn n="1">海岸</fn>'])
        self.b = dict(id="b", title="第二章", paragraphs=['船行。<fn n="1">渡口</fn>'])
        self.book = dict(
            title="航记",
            author="某人",
            outline=[self.b, self.a, dict(id="c", title="未译章", paragraphs=[])],
            chapter_order=["a", "b", "c"],
        )

    def test_ordered_chapters_notes_and_index_in_approved_prefix(self):
        before = deepcopy(self.book)
        expected = [
            "航记",
            "某人",
            "甲 & 乙",
            "§1  风起。",
            "§2  潮落。〔1〕海岸",
            "第二章",
            "§1  船行。〔1〕渡口",
        ]
        self.proof.validate(self.book)
        self.assertEqual(self.proof.lines(self.book), expected)
        docx = self.proof.render("docx", self.book)
        pdf = self.proof.render("pdf", self.book)
        table = self.proof.render("chapter_table", self.book)
        with ZipFile(BytesIO(docx)) as archive:
            doc = xml.fromstring(archive.read("word/document.xml"))
        self.assertEqual([node.text for node in doc.findall(".//{*}t")], expected)
        tokens = re.findall(rb"<([0-9a-f]+)> Tj", pdf)
        text = [bytes.fromhex(t.decode()).decode("utf-16-be") for t in tokens]
        self.assertEqual(text, expected)
        self.assertEqual(
            table.decode().splitlines(),
            [
                "section\ttitle\tfirst\tlast\tparagraphs\tsha256",
                "a\t甲 & 乙\t1\t2\t2\t" + digest(self.a["paragraphs"]),
                "b\t第二章\t3\t3\t1\t" + digest(self.b["paragraphs"]),
            ],
        )
        for key, raw in (("docx", docx), ("pdf", pdf), ("chapter_table", table)):
            self.proof.verify(key, raw, self.book)
        self.assertEqual(self.book, before)

    def test_increment_invalidates_previous_proofs_and_rejects_damaged_artifacts(self):
        for key in ("docx", "pdf", "chapter_table"):
            with self.subTest(key=key):
                book = deepcopy(self.book)
                old = self.proof.render(key, book)
                book["outline"][0]["paragraphs"].append("新段落。" * 320)
                updated = self.proof.render(key, book)
                self.proof.verify(key, updated, book)
                if key == "pdf":
                    self.assertGreater(updated.count(b"/Type /Page "), 1)
                with self.assertRaises(ValueError):
                    self.proof.verify(key, old, book)
                with self.assertRaises(ValueError):
                    self.proof.verify(key, updated[:-1], book)

    def test_rejects_unmatched_chapter_order_and_unprintable_content(self):
        for order in (["a", "b"], ["a", "a", "c"], ["a", "b", "other"], "abc"):
            with self.subTest(order=order), self.assertRaises(ValueError):
                self.proof.validate(dict(self.book, chapter_order=order))
        with self.assertRaises(ValueError):
            self.proof.validate(dict(self.book, title="书名\n换行"))
        with self.assertRaises(ValueError):
            self.proof.validate(dict(self.book, author="人名\U00020000"))
        self.b["paragraphs"] = ["正文\U00020000"]
        with self.assertRaises(ValueError):
            self.proof.validate(self.book)
        self.b["paragraphs"] = []
        self.a["paragraphs"] = []
        with self.assertRaises(ValueError):
            self.proof.render("chapter_table", self.book)
