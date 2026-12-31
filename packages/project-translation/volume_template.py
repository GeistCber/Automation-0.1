"""Incremental volume proofs using the pinned single-section typography and inline notes."""

from io import BytesIO
import re
from xml.etree import ElementTree as xml
from zipfile import ZipFile

from kernel03.graph import digest, require, valid


def _title(text):
    require(
        isinstance(text, str)
        and text.strip()
        and all(c.isprintable() and ord(c) <= 65533 for c in text),
        "卷名、作者及章名须为可打印的单行文字",
    )
    return text


def _sections(book):
    """The chapter under review may be first in the working copy, not in the volume."""
    outline = book["outline"]
    require(type(outline) is list and outline, "卷目录缺失")
    chapters = {}
    for part in outline:
        key = part["id"]
        require(valid(key) and key not in chapters, "章节标识无效或重复")
        chapters[key] = part
    order = book.get("chapter_order", list(chapters))
    require(
        type(order) is list
        and len(order) == len(chapters)
        and all(valid(key) for key in order)
        and set(order) == set(chapters),
        "校样目录与书稿章节不一致",
    )
    for key in order:
        chapter = chapters[key]
        _title(chapter["title"])
        rows = chapter["paragraphs"]
        require(
            type(rows) is list and all(isinstance(p, str) and p.strip() for p in rows),
            "章节正文须按段登记",
        )
        if rows:
            yield chapter


def _table(sections):
    """Positions are one-based across the volume. Each digest covers the unflattened XML."""
    rows = ["section\ttitle\tfirst\tlast\tparagraphs\tsha256"]
    offset = 0
    for chapter in sections:
        texts = chapter["paragraphs"]
        stop = offset + len(texts)
        label = f"{chapter['id']}\t{chapter['title']}"
        rows.append(f"{label}\t{offset + 1}\t{stop}\t{len(texts)}\t{digest(texts)}")
        offset = stop
    return ("\n".join(rows) + "\n").encode()


class _VolumeProof:
    def __init__(self, base):
        self.base = base

    def lines(self, book):
        result = [_title(book["title"]), _title(book["author"])]
        for chapter in _sections(book):
            section = dict(chapter, id=chapter["title"])
            try:
                result.extend(self.base._lines({"outline": [section]}))
            except KeyError as exc:
                raise ValueError("校样缺少页标或注号") from exc
        require(len(result) > 2, "尚无已译正文可供编译")
        return result

    def validate(self, book):
        self.lines(book)

    def render(self, kind, book):
        lines = self.lines(book)
        if kind == "chapter_table":
            return _table(_sections(book))
        require(kind in ("docx", "pdf"), "未知增量校样格式")
        return self.base._docx(lines) if kind == "docx" else self.base._pdf(lines)

    def verify(self, kind, raw, book):
        """Check deterministic package bytes, then the actual paragraphs or text operators."""
        require(raw == self.render(kind, book), "增量校样与批准书稿不符 " + kind)
        if kind == "docx":
            with ZipFile(BytesIO(raw)) as archive:
                require(archive.testzip() is None, "DOCX 校验失败")
                doc = xml.fromstring(archive.read("word/document.xml"))
            w = "{" + self.base.W + "}"
            actual = ["".join(t.text or "" for t in p.iter(w + "t")) for p in doc.iter(w + "p")]
            require(actual == self.lines(book), "DOCX 章节正文不符")
        elif kind == "pdf":
            tokens = re.findall(rb"^<([0-9a-f]*)> Tj$", raw, re.M)
            actual = [bytes.fromhex(token.decode()).decode("utf-16-be") for token in tokens]
            require(actual == self.base._print_rows(self.lines(book)), "PDF 章节正文不符")


def make(base):
    """Bind to the copy of formal_template.py within this release."""
    return _VolumeProof(base)
