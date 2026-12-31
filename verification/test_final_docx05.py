"""Read actual OOXML destinations and tamper with links without changing their labels."""

from importlib import import_module
from io import BytesIO
import unittest
from unittest.mock import patch
from xml.etree import ElementTree as xml
from zipfile import ZipFile, ZipInfo

docx = import_module("packages.project-translation.final_docx")
W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
MAIN = "word/document.xml"


def _parts(raw):
    with ZipFile(BytesIO(raw)) as package:
        return {key: package.read(key) for key in package.namelist()}


def _zip(parts):
    buffer = BytesIO()
    with ZipFile(buffer, "w") as package:
        for key, value in parts.items():
            package.writestr(ZipInfo(key), value)
    return buffer.getvalue()


def _paragraphs(data):
    root = xml.fromstring(data)
    labels = {W + "t", W + "br"}
    return [
        "".join(t.text if t.tag == W + "t" else "\n" for t in p.iter() if t.tag in labels)
        for p in root.iter(W + "p")
    ]


class FinalDocxTests(unittest.TestCase):
    def setUp(self):
        self.book = dict(
            title="泉 & 湖",
            author="作者甲",
            outline=[
                dict(
                    id="west-1",
                    title="溪涧",
                    paragraphs=['溪水<i>西行</i>。<fn n="1">西岸 &amp; 石桥</fn>后文。', "三步。"],
                ),
                dict(
                    id="east.2",
                    title="归舟",
                    paragraphs=['溪水东去。<br/>舟归。<fn n="1">东岸</fn>'],
                ),
            ],
            bibliography=[
                dict(id="a", title="溪志", section="west-1", number=2),
                dict(id="b", title="县志", section="west-1", number=2),
            ],
        )
        self.raw = docx.render(self.book)
        self.parts = _parts(self.raw)

    def test_read_chapter_links_both_note_ones_and_two_sources_in_one_paragraph(self):
        self.assertEqual(self.raw, docx.render(self.book))
        with patch.object(docx, "render", side_effect=AssertionError("unexpected regeneration")):
            docx.verify(self.raw, self.book)
        root = xml.fromstring(self.parts[MAIN])
        paragraphs = _paragraphs(self.parts[MAIN])
        self.assertEqual(
            paragraphs[:7], ["泉 & 湖", "作者甲", "目录", "溪涧", "归舟", "注释", "书目"]
        )
        self.assertIn("溪水西行。〔1-1〕后文。", paragraphs)
        self.assertIn("溪水东去。\n舟归。〔2-1〕", paragraphs)
        self.assertIn("三步。[1][2]", paragraphs)
        self.assertEqual(len(list(root.iter(W + "i"))), 1)
        targets = {}
        for text, p in zip(paragraphs, root.iter(W + "p"), strict=True):
            out = [a.get(W + "anchor") for a in p.iter(W + "hyperlink")]
            for mark in p.iter(W + "bookmarkStart"):
                targets[mark.get(W + "name")] = (text, out)
        self.assertEqual(targets["Chapter2"][0], "归舟")
        self.assertEqual(targets["Ref1_1"][1], ["Note1_1"])
        self.assertEqual(targets["Ref2_1"][1], ["Note2_1"])
        self.assertEqual(targets["Note1_1"], ("〔1-1〕 西岸 & 石桥  返回正文", ["Ref1_1"]))
        self.assertEqual(targets["Note2_1"], ("〔2-1〕 东岸  返回正文", ["Ref2_1"]))
        self.assertEqual(targets["Cite1"][1], ["Book1", "Book2"])
        self.assertEqual(targets["Book1"], ("[1] 溪志  返回正文", ["Cite1"]))
        self.assertEqual(targets["Book2"], ("[2] 县志  返回正文", ["Cite2"]))

    def test_same_visible_text_but_wrong_destination_or_duplicate_bookmark(self):
        original = self.parts[MAIN]
        for source, wrong in (
            (b'anchor="Chapter1"', b'anchor="Chapter2"'),
            (b'anchor="Note1_1"', b'anchor="Note2_1"'),
            (b'anchor="Ref2_1"', b'anchor="Ref1_1"'),
            (b'anchor="Book1"', b'anchor="Book2"'),
            (b'anchor="Cite2"', b'anchor="Cite1"'),
            (b'name="Chapter2"', b'name="Chapter1"'),
            (b'bookmarkEnd w:id="1"', b'bookmarkEnd w:id="2"'),
        ):
            with self.subTest(source=source):
                wrong_xml = original.replace(source, wrong, 1)
                self.assertNotEqual(wrong_xml, original)
                self.assertEqual(_paragraphs(wrong_xml), _paragraphs(original))
                with self.assertRaises(ValueError):
                    docx.verify(_zip({**self.parts, MAIN: wrong_xml}), self.book)

    def test_broken_package_repointed_relationship_and_changed_body(self):
        for key in ("_rels/.rels", "word/_rels/document.xml.rels"):
            broken = self.parts[key].replace(b'Target="', b'TargetMode="External" Target="')
            with self.subTest(key=key), self.assertRaises(ValueError):
                docx.verify(_zip({**self.parts, key: broken}), self.book)
        with self.assertRaises(ValueError):
            docx.verify(self.raw[:-45], self.book)
        del self.parts["word/styles.xml"]
        with self.assertRaises(ValueError):
            docx.verify(_zip(self.parts), self.book)
        self.book["outline"][1]["paragraphs"][0] = "替换稿。"
        with self.assertRaises(ValueError):
            docx.verify(self.raw, self.book)

    def test_short_plain_article_and_out_of_range_reference(self):
        plain = dict(
            title="札记", author="乙", outline=[dict(id="x", title="独篇", paragraphs=["短文。"])]
        )
        raw = docx.render(plain)
        docx.verify(raw, plain)
        expected = ["札记", "乙", "目录", "独篇", "独篇", "短文。", "返回目录"]
        self.assertEqual(_paragraphs(_parts(raw)[MAIN]), expected)
        self.book["bibliography"][0]["number"] = 3
        with self.assertRaises(ValueError):
            docx.render(self.book)
