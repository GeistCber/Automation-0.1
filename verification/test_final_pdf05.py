"""Inspect final PDF navigation and fail on damage to a single endpoint or glyph."""

from copy import deepcopy
from importlib import import_module
import re
from unittest import TestCase

pdf = import_module("packages.project-translation.final_pdf")


class FinalPDFTests(TestCase):
    def setUp(self):
        self.a = dict(
            id="a",
            title="第一章 石",
            paragraphs=['<i>石</i>出。<fn n="1">甲注</fn>水落。<br/>风止。'],
        )
        self.b = dict(id="b", title="第二章 月", paragraphs=['月升。<fn n="1">乙注</fn>'])
        self.book = dict(
            title="山中",
            author="归人",
            outline=[self.a, self.b],
            bibliography=[
                dict(id="r", title="孤本", section="a", number=1),
                dict(id="s", title="重刻", section="a", number=1),
            ],
        )

    def test_contents_notes_and_multiple_citations(self):
        before = deepcopy(self.book)
        raw = pdf.render(self.book)
        self.assertEqual(pdf.render(self.book), raw)
        pdf.verify(raw, self.book)
        self.assertEqual(before, self.book)
        self.assertEqual(raw.count(b"/Type /Page "), 4)
        titles = re.findall(rb"/Title <feff([0-9a-f]+)>", raw)
        decoded = [bytes.fromhex(t.decode()).decode("utf-16-be") for t in titles]
        self.assertEqual(decoded, ["第一章 石", "第二章 月", "参考书目"])
        links = re.findall(rb"/Subtype /Link .*?/Dest \[(\d+) 0 R /XYZ (\d+) (\d+)", raw)
        pages = [int(page) for page, x, y in links]
        self.assertEqual(pages, [9, 11, 13, 9, 9, 13, 13, 11, 11, 9, 9])
        self.assertNotEqual(links[-1], links[-2])
        self.assertLess(int(links[3][2]), int(links[4][2]))
        self.assertLess(int(links[7][2]), int(links[8][2]))

    def test_changed_destinations_without_text_or_offset_changes(self):
        raw = pdf.render(self.book)
        targets = list(re.finditer(rb"/Dest \[\d+ 0 R /XYZ (\d+) ", raw))
        self.assertEqual(len(targets), 14)
        for n, target in enumerate(targets):
            with self.subTest(link=n), self.assertRaisesRegex(ValueError, "落点"):
                pos = target.start(1)
                changed = raw[:pos] + b"9" + raw[pos + 1 :]
                pdf.verify(changed, self.book)

    def test_readback_detects_wrong_text_page_order_and_cross_reference(self):
        raw = pdf.render(self.book)
        for original, replacement in (
            ("甲注".encode("utf-16-be").hex().encode(), b"4e004e00"),
            (b"/Kids [7 0 R 9", b"/Kids [9 0 R 7"),
            (b"/Annots [", b"/Broken ["),
            (b"00000 n ", b"00000 f "),
            (b"/Rect [72", b"/Rect [70"),
        ):
            damaged = raw.replace(original, replacement, 1)
            self.assertNotEqual(damaged, raw)
            with self.subTest(original=original), self.assertRaises(ValueError):
                pdf.verify(damaged, self.book)

    def test_long_prose_with_and_without_notes_or_bibliography(self):
        short = dict(title="新稿", author="未名", outline=[self.a])
        self.a["paragraphs"] = ["江流。"]
        raw = pdf.render(short)
        pdf.verify(raw, short)
        self.assertEqual(raw.count(b"/Type /Page "), 2)
        self.assertEqual(raw.count(b"/Subtype /Link "), 1)
        self.a["paragraphs"] = ["江流。" * 700 + '<fn n="1">' + "长注" * 800 + "</fn>"]
        longer = pdf.render(short)
        self.assertGreater(longer.count(b"/Type /Page "), 3)
        self.assertEqual(longer.count(b"/Subtype /Link "), 3)
        pdf.verify(longer, short)
        with self.assertRaises(ValueError):
            pdf.verify(raw, short)

    def test_rejects_dangling_or_ambiguous_references(self):
        self.book["bibliography"][0]["number"] = 2
        with self.assertRaises(ValueError):
            pdf.render(self.book)
        self.book["bibliography"][0]["number"] = 1
        self.a["paragraphs"].append('又见。<fn n="1">注号重复</fn>')
        with self.assertRaises(ValueError):
            pdf.render(self.book)
