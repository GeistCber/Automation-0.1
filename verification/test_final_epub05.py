"""Read the published EPUB, including tempting but incorrect same-label destinations."""

from importlib import import_module
from io import BytesIO
from unittest import TestCase
from xml.etree import ElementTree as xml
from zipfile import ZIP_STORED, ZipFile, ZipInfo

epub = import_module("packages.project-translation.final_epub")
NS = {
    "h": "http://www.w3.org/1999/xhtml",
    "p": "http://www.idpf.org/2007/opf",
    "dc": "http://purl.org/dc/elements/1.1/",
}


def sample():
    return dict(
        title="水 & 风",
        author="甲 <编>",
        chapter_order=["spring", "delta"],
        outline=[
            dict(id="delta", title="河流", paragraphs=['入海<fn n="1">同注</fn>。']),
            dict(
                id="spring",
                title="河流",
                paragraphs=[
                    '源<i>头</i><fn n="1">同注</fn>。<br/>雨后。',
                    '落差<fn n="2">读<i>图</i><br/>看水位</fn>。',
                ],
            ),
        ],
        bibliography=[
            dict(id="east", title="同题地图", section="spring", number=1),
            dict(id="west", title="同题地图", section="spring", number=1),
            dict(id="sea", title="海图", section="delta", number=1),
        ],
    )


def repack(raw, target, old, new):
    out = BytesIO()
    with ZipFile(BytesIO(raw)) as before, ZipFile(out, "w") as after:
        for name in before.namelist():
            data = before.read(name)
            if name == target:
                data = data.replace(old.encode(), new.encode(), 1)
            after.writestr(ZipInfo(name), data)
    return out.getvalue()


class FinalEpubTests(TestCase):
    def setUp(self):
        self.book = sample()
        self.raw = epub.render(self.book)

    def test_container_spine_and_links(self):
        self.assertEqual(self.raw, epub.render(sample()))
        epub.verify(self.raw, self.book)
        with ZipFile(BytesIO(self.raw)) as archive:
            self.assertIsNone(archive.testzip())
            item = archive.infolist()[0]
            self.assertEqual((item.filename, item.compress_type), ("mimetype", ZIP_STORED))
            self.assertEqual(archive.read(item), b"application/epub+zip")
            container = xml.fromstring(archive.read("META-INF/container.xml"))
            opf = xml.fromstring(archive.read(container.find(".//{*}rootfile").get("full-path")))
            self.assertEqual(opf.get("version"), "3.0")
            self.assertEqual(opf.findtext(".//dc:title", namespaces=NS), self.book["title"])
            self.assertEqual(opf.findtext(".//dc:creator", namespaces=NS), self.book["author"])
            self.assertEqual(
                [node.get("idref") for node in opf.find("p:spine", NS)],
                ["c1", "c2", "bibliography"],
            )
            pages = {
                n.get("id"): xml.fromstring(archive.read("EPUB/" + n.get("href")))
                for n in opf.find("p:manifest", NS)
            }
        self.assertEqual(
            [a.get("href") for a in pages["nav"].findall(".//h:a", NS)],
            ["c1.xhtml#c1", "c2.xhtml#c2", "bibliography.xhtml#bibliography"],
        )
        row = pages["c1"].find(".//h:p[@id='c1-p1']", NS)
        self.assertEqual("".join(row.itertext()), "源头〔1〕。雨后。[1][2]")
        self.assertIsNotNone(row.find("h:br", NS))
        self.assertEqual(row.findtext("h:i", namespaces=NS), "头")
        for chapter in ("c1", "c2"):
            call = pages[chapter].find(".//h:p/h:a", NS)
            self.assertEqual(call.get("href"), f"#{chapter}-note-1")
            note = pages[chapter].find(f".//h:aside[@id='{call.get('href')[1:]}']", NS)
            self.assertEqual(note.find("h:p/h:a", NS).get("href"), "#" + call.get("id"))
            self.assertEqual("".join(note.itertext()), "〔1〕↩同注")
        self.assertEqual(
            [a.get("href") for a in pages["bibliography"].findall(".//h:li/h:a", NS)],
            ["c1.xhtml#cite-1", "c1.xhtml#cite-2", "c2.xhtml#cite-3"],
        )

    def test_same_content_wrong_destinations_or_labels(self):
        cases = [
            ("nav.xhtml", "c1.xhtml#c1", "c2.xhtml#c2"),
            ("package.opf", 'idref="c1"', 'idref="c2"'),
            ("package.opf", "zh-Hans", "en"),
            ("c1.xhtml", 'id="c1-p1"', 'id="c1-p2"'),
            ("c1.xhtml", "#c1-note-1", "c2.xhtml#c2-note-1"),
            ("c1.xhtml", "#c1-call-2", "#c1-call-1"),
            ("c1.xhtml", "#ref-1", "#ref-2"),
            ("bibliography.xhtml", "#cite-2", "#cite-1"),
            ("bibliography.xhtml", "海图", "地形图"),
            ("c1.xhtml", "水位", "水温"),
            ("c2.xhtml", "入海", "入河"),
            ("c2.xhtml", "同注", "异注"),
        ]
        for file, old, new in cases:
            with self.subTest(file=file, old=old):
                changed = repack(self.raw, "EPUB/" + file, old, new)
                self.assertNotEqual(self.raw, changed)
                with self.assertRaises(ValueError):
                    epub.verify(changed, self.book)

    def test_xml_verification_does_not_require_identical_bytes(self):
        raw = repack(self.raw, "EPUB/c2.xhtml", "入海", "&#x5165;海")
        self.assertNotEqual(self.raw, raw)
        epub.verify(raw, self.book)

    def test_short_text_without_notes_or_bibliography(self):
        chapter = dict(id="x", title="雨", paragraphs=["雨。"])
        book = dict(title="雨", author="乙", outline=[chapter])
        raw = epub.render(book)
        epub.verify(raw, book)
        with ZipFile(BytesIO(raw)) as archive:
            self.assertNotIn("EPUB/bibliography.xhtml", archive.namelist())
            self.assertNotIn(b"noteref", archive.read("EPUB/c1.xhtml"))
            self.assertNotIn(b"bibliography", archive.read("EPUB/nav.xhtml"))

    def test_missing_or_untrusted_data(self):
        for raw in (
            b"",
            self.raw[:-40],
            repack(self.raw, "mimetype", "epub", "book"),
            repack(self.raw, "EPUB/nav.xhtml", "<html", "<!DOCTYPE html><html"),
        ):
            with self.assertRaises(ValueError):
                epub.verify(raw, self.book)
        for update in (dict(section="unknown"), dict(number=True), dict(id="east")):
            book = sample()
            book["bibliography"][-1].update(update)
            with self.assertRaises(ValueError):
                epub.render(book)
        for text in ('甲<fn n="1">乙</fn><fn n="1">丙</fn>', "甲<script/>", "甲<fn>"):
            book = sample()
            book["outline"][0]["paragraphs"] = [text]
            with self.assertRaises(ValueError):
                epub.render(book)
