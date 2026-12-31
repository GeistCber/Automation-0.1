"""Deterministic OOXML volume with internal hyperlinks, chapter notes and a bibliography."""

from collections import defaultdict
from io import BytesIO
from typing import NamedTuple
from xml.etree import ElementTree as xml
from xml.sax.saxutils import escape
from zipfile import BadZipFile, ZIP_STORED, ZipFile, ZipInfo

WORD = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
W = "{" + WORD + "}"
REL = "http://schemas.openxmlformats.org/package/2006/relationships"
OFFICE = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml."
DOCUMENT = "word/document.xml"
LIMIT = 32 << 20


def _check(ok, message):
    if not ok:
        raise ValueError("DOCX " + message)


def _text(value):
    _check(
        type(value) is str and value.strip() and all(c.isprintable() or c == "　" for c in value),
        "标题、作者、章名或正文为空或含控制字符",
    )
    return value


class _Run(NamedTuple):
    text: str
    mark: str = ""
    link: str = ""
    italic: bool = False


def _fragment(text, chapter, notes):
    """Detach notes in place. The memo and its call point have distinct numeric addresses."""
    _check("<!" not in _text(text) and "<?" not in text and "xmlns" not in text, "禁止外部标记")
    root = xml.fromstring("<p>" + text + "</p>")

    def walk(node, depth=0, italic=False, in_note=False):
        _check(depth <= 16, "标记嵌套过深")
        if node.text:
            yield _Run(node.text, italic=italic)
        for child in node:
            if child.tag == "i" and not child.attrib:
                yield from walk(child, depth + 1, True, in_note)
            elif child.tag == "br" and not (child.attrib or child.text or len(child)):
                yield _Run("\n")
            else:
                number = len(notes) + 1
                _check(
                    child.tag == "fn" and not in_note and child.attrib == {"n": str(number)},
                    "未知标签、注号不连续或嵌套注释",
                )
                key = f"{chapter}_{number}"
                label = f"〔{chapter}-{number}〕"
                body = list(walk(child, depth + 1, italic, True))
                _check(any(r.text.strip() for r in body), "空注释")
                notes.append(
                    [_Run(label + " ", "Note" + key), *body, _Run("  返回正文", link="Ref" + key)]
                )
                yield _Run(label, "Ref" + key, "Note" + key)
            if child.tail:
                yield _Run(child.tail, italic=italic)

    result = list(walk(root))
    _check(any(r.text.strip() and not r.link for r in result), "正文缺失")
    return result


def _plan(book):
    """Produce expected paragraph roles and semantic runs, independently of OPC encoding."""
    outline = book["outline"]
    keys = [_text(c["id"]) for c in outline]
    _check(
        keys and len(set(keys)) == len(keys) and book.get("chapter_order", keys) == keys,
        "章节缺失、错序或重复",
    )
    front = [
        ("Title", [_Run(_text(book["title"]))]),
        ("Author", [_Run(_text(book["author"]))]),
        ("Contents", [_Run("目录", "Contents0")]),
    ]
    citations = defaultdict(list)
    references, ids = [], set()
    for i, item in enumerate(book.get("bibliography", []), 1):
        key = _text(item["id"])
        section, number = _text(item["section"]), item["number"]
        _check(key not in ids and type(number) is int and number > 0, "书目重复或段号无效")
        ids.add(key)
        citations[section, number].append(_Run(f"[{i}]", f"Cite{i}", f"Book{i}"))
        entry = _Run(f"[{i}] " + _text(item["title"]), f"Book{i}")
        references.append([entry, _Run("  返回正文", link=f"Cite{i}")])

    body, notes = [], []
    back = ("Return", [_Run("返回目录", link="Contents0")])
    for i, chapter in enumerate(outline, 1):
        title = _text(chapter["title"])
        front.append(("TOC1", [_Run(title, link=f"Chapter{i}")]))
        body.append(("Heading1", [_Run(title, f"Chapter{i}")]))
        paragraphs = chapter["paragraphs"]
        _check(type(paragraphs) is list and paragraphs, "章内正文缺失")
        chapter_notes = []
        for n, text in enumerate(paragraphs, 1):
            runs = _fragment(text, i, chapter_notes)
            runs.extend(citations.pop((chapter["id"], n), []))
            body.append(("Normal", runs))
        body.append(back)
        notes.extend(chapter_notes)
    _check(not citations, "书目未指向有效章段")
    for label, anchor, items in (("注释", "Notes0", notes), ("书目", "Books0", references)):
        if items:
            front.append(("TOC1", [_Run(label, link=anchor)]))
            body.append(("Heading1", [_Run(label, anchor)]))
            body.extend(("Entry", row) for row in items)
            body.append(back)
    return front + body


def _style(name, size, color, layout="", bold=False):
    base = "" if name == "Normal" else '<w:basedOn w:val="Normal"/>'
    return (
        f'<w:style w:type="paragraph" w:styleId="{name}"><w:name w:val="{name}"/>{base}'
        f"<w:pPr>{layout}</w:pPr>"
        '<w:rPr><w:rFonts w:ascii="Cambria" w:hAnsi="Cambria" w:eastAsia="宋体"/>'
        + ("<w:b/>" if bold else "")
        + f'<w:color w:val="{color}"/><w:sz w:val="{size}"/></w:rPr></w:style>'
    )


HEADING = '<w:keepNext/><w:pageBreakBefore/><w:outlineLvl w:val="0"/>'
STYLES = (
    f'<w:styles xmlns:w="{WORD}">'
    + _style("Normal", 24, "222D35", '<w:spacing w:after="160" w:line="380" w:lineRule="auto"/>')
    + _style("Title", 48, "173348", '<w:spacing w:before="800" w:after="280"/>', True)
    + _style("Author", 26, "535E68", '<w:spacing w:after="700"/>')
    + _style("Contents", 30, "173348", "<w:keepNext/>", True)
    + _style("TOC1", 24, "105C79", '<w:ind w:left="300"/>')
    + _style("Heading1", 34, "173348", HEADING, True)
    + _style("Entry", 22, "222D35")
    + _style("Return", 20, "105C79", '<w:jc w:val="right"/>')
    + '<w:style w:type="character" w:styleId="Hyperlink"><w:name w:val="Hyperlink"/>'
    '<w:rPr><w:color w:val="105C79"/><w:u w:val="single"/></w:rPr></w:style></w:styles>'
)
PARTS = {
    "[Content_Types].xml": (
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" '
        'ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        f'<Override PartName="/word/document.xml" ContentType="{MIME}document.main+xml"/>'
        f'<Override PartName="/word/styles.xml" ContentType="{MIME}styles+xml"/></Types>'
    ),
    "_rels/.rels": (
        f'<Relationships xmlns="{REL}"><Relationship Id="rId1" Type="{OFFICE}/officeDocument" '
        'Target="word/document.xml"/></Relationships>'
    ),
    "word/_rels/document.xml.rels": (
        f'<Relationships xmlns="{REL}"><Relationship Id="rId1" Type="{OFFICE}/styles" '
        'Target="styles.xml"/></Relationships>'
    ),
    "word/styles.xml": STYLES,
}
PAGE = '<w:sectPr><w:pgSz w:w="11906" w:h="16838"/></w:sectPr>'


def _document(plan):
    chunks = [f'<w:document xmlns:w="{WORD}"><w:body>']
    number = 0
    for role, runs in plan:
        chunks.append(f'<w:p><w:pPr><w:pStyle w:val="{role}"/></w:pPr>')
        for text, mark, link, italic in runs:
            if mark:
                number += 1
                chunks.append(f'<w:bookmarkStart w:id="{number}" w:name="{mark}"/>')
            if link:
                chunks.append(f'<w:hyperlink w:anchor="{link}">')
            chunks.append("<w:r>")
            if link or italic:
                chunks.append("<w:rPr>")
                if link:
                    chunks.append('<w:rStyle w:val="Hyperlink"/>')
                if italic:
                    chunks.append("<w:i/>")
                chunks.append("</w:rPr>")
            if text == "\n":
                chunks.append("<w:br/>")
            else:
                chunks.append('<w:t xml:space="preserve">' + escape(text) + "</w:t>")
            chunks.append("</w:r>")
            if link:
                chunks.append("</w:hyperlink>")
            if mark:
                chunks.append(f'<w:bookmarkEnd w:id="{number}"/>')
        chunks.append("</w:p>")
    return "".join(chunks) + PAGE + "</w:body></w:document>"


def _expected(book):
    try:
        return _plan(book)
    except (KeyError, TypeError, xml.ParseError) as exc:
        raise ValueError("DOCX 书稿结构或标记无效") from exc


def render(book):
    """The frozen proof uses no external targets, macros, fields or system timestamps."""
    parts = {**PARTS, DOCUMENT: _document(_expected(book))}
    buffer = BytesIO()
    with ZipFile(buffer, "w") as package:
        for name, body in parts.items():
            package.writestr(ZipInfo(name), body.encode())
    _check(buffer.tell() <= LIMIT, "整卷超限")
    return buffer.getvalue()


def _package(raw):
    """Check the closed OPC part set and both relationship graphs before resolving links."""
    _check(type(raw) is bytes and 0 < len(raw) <= LIMIT, "文件无效或超限")
    parts = {}
    with ZipFile(BytesIO(raw)) as package:
        names = package.namelist()
        _check(len(names) == len(PARTS) + 1 and set(names) == {*PARTS, DOCUMENT}, "部件错漏")
        for info in package.infolist():
            _check(
                info.compress_type == ZIP_STORED and 0 < info.file_size <= LIMIT,
                "不支持此压缩或部件大小",
            )
            data = package.read(info).decode("utf-8")
            _check("<!" not in data and "<?" not in data, "部件含未授权声明")
            parts[info.filename] = xml.fromstring(data)
    for name, original in PARTS.items():
        _check(
            xml.tostring(parts[name]) == xml.tostring(xml.fromstring(original)),
            "包关系、类型或样式变化 " + name,
        )
    doc = parts[DOCUMENT]
    _check(doc.tag == W + "document" and len(doc) == 1 and doc[0].tag == W + "body", "缺正文")
    body = doc[0]
    page = xml.fromstring(f'<root xmlns:w="{WORD}">{PAGE}</root>')[0]
    _check(len(body) > 1 and xml.tostring(body[-1]) == xml.tostring(page), "末节缺失")
    return body[:-1]


def _read_run(node, mark):
    destination = ""
    if node.tag == W + "hyperlink":
        destination = node.get(W + "anchor")
        _check(destination and len(node.attrib) == len(node) == 1, "链接缺目标或引入外部关系")
        node = node[0]
    _check(node.tag == W + "r" and not node.attrib and len(node) in (1, 2), "文本段错误")
    italic = False
    if len(node) == 2:
        props = node[0]
        _check(props.tag == W + "rPr" and not props.attrib and len(props), "文字样式错误")
        italic = props[-1].tag == W + "i"
        expected = [(W + "rStyle", {W + "val": "Hyperlink"})] if destination else []
        if italic:
            expected.append((W + "i", {}))
        _check([(p.tag, p.attrib) for p in props] == expected, "链接或强调样式错误")
    else:
        _check(not destination, "链接样式缺失")
    item = node[-1]
    _check(not len(item), "文本框内有额外标签")
    if item.tag == W + "br":
        _check(not item.attrib and not item.text, "换行无效")
        text = "\n"
    else:
        _check(
            item.tag == W + "t"
            and item.attrib == {"{http://www.w3.org/XML/1998/namespace}space": "preserve"},
            "段内文本格式有误",
        )
        text = item.text
    return _Run(text, mark, destination, italic)


def _read_paragraph(p, bookmarks):
    _check(
        p.tag == W + "p"
        and len(p) > 1
        and p[0].tag == W + "pPr"
        and len(p[0]) == 1
        and p[0][0].tag == W + "pStyle",
        "段落或标题格式有误",
    )
    runs = []
    children = iter(p[1:])
    for node in children:
        mark = ""
        if node.tag == W + "bookmarkStart":
            mark = node.get(W + "name")
            key = str(len(bookmarks) + 1)
            _check(
                mark and mark not in bookmarks and node.get(W + "id") == key and not len(node),
                "书签缺失、重复或顺序变化",
            )
            bookmarks.add(mark)
            node = next(children)
        runs.append(_read_run(node, mark))
        if mark:
            end = next(children)
            _check(
                end.tag == W + "bookmarkEnd" and end.attrib == {W + "id": key} and not len(end),
                "书签终点不符",
            )
    return p[0][0].get(W + "val"), runs


def verify(raw, book):
    """Decode each link and its exact location, including reverse links on repeated note numbers."""
    expected = _expected(book)
    try:
        paragraphs = _package(raw)
        _check(len(paragraphs) == len(expected), "整卷段落数不符")
        bookmarks, targets = set(), set()
        for no, (p, row) in enumerate(zip(paragraphs, expected, strict=True), 1):
            actual = _read_paragraph(p, bookmarks)
            _check(actual == row, f"第 {no} 段正文、注释、目录或链接落点不符")
            targets.update(run.link for run in actual[1] if run.link)
        _check(targets == bookmarks, "缺少目标书签或返回链接")
    except (BadZipFile, KeyError, RuntimeError, StopIteration, xml.ParseError) as exc:
        raise ValueError("DOCX 部件、书签或 XML 损坏") from exc
