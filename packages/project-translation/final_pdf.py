"""A4 volume proof with clickable contents, page notes and two-way citations.

The verifier intentionally accepts only the closed PDF grammar emitted by this template.
It traverses the cross-reference table, page tree, text streams, bookmarks and annotations.
"""

from collections import defaultdict
import re
from xml.etree import ElementTree as xml

from kernel03.graph import require, valid

_HEADER = b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n"
_FONTS = [
    "<< /Type /Font /Subtype /Type0 /BaseFont /STSong-Light /Encoding /UniGB-UCS2-H "
    "/DescendantFonts [4 0 R] >>",
    "<< /Type /Font /Subtype /CIDFontType0 /BaseFont /STSong-Light /CIDSystemInfo "
    "<< /Registry (Adobe) /Ordering (GB1) /Supplement 4 >> /DW 1000 "
    "/W [1 95 500] /FontDescriptor 5 0 R >>",
    "<< /Type /FontDescriptor /FontName /STSong-Light /Flags 6 "
    "/FontBBox [-25 -254 1000 880] /ItalicAngle 0 /Ascent 880 /Descent -120 "
    "/CapHeight 700 /StemV 80 >>",
]
_HEIGHT = 29
_CATALOG = "<< /Type /Catalog /Pages 2 0 R /Outlines 6 0 R /PageMode /UseOutlines >>"
_PAGE = (
    "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] "
    "/Resources << /Font << /F1 3 0 R >> >> /Contents "
)
_LINK = "<< /Type /Annot /Subtype /Link /Border [0 0 0] /Rect ["


def _printable(c):
    return c == "\n" or 32 <= ord(c) <= 65533 and not 0xD800 <= ord(c) <= 0xDFFF


def _label(text):
    require(
        type(text) is str
        and text.strip()
        and all(c.isprintable() and ord(c) <= 65533 for c in text),
        "书名、作者、章名与书目须为单行可打印文字",
    )
    return text


def _wrap(runs, size=12):
    """Half-width ASCII. Each link marker stays on one line with its exact hit rectangle."""
    text, links, width = "", [], 0
    for chunk, key in runs:
        for part in [chunk] if key else chunk:
            require(all(_printable(c) for c in part), "PDF 不支持此字符")
            advance = sum(size // 2 if ord(c) < 127 else size for c in part)
            require(advance <= 456, "标号过长")
            if part == "\n" or width + advance > 456:
                yield text, size, links
                text, links, width = "", [], 0
                if part == "\n":
                    continue
            if key:
                links.append((key, width, width + advance))
            text += part
            width += advance
    if text:
        yield text, size, links


def _heading(text, key, size):
    rows = list(_wrap([(_label(text), None)], size))
    # Only the first line is the destination or live entry of a long heading.
    width = sum(size // 2 if ord(c) < 127 else size for c in rows[0][0])
    rows[0][2].append((key, 0, width))
    return rows


def _paragraph(section, number, raw, notes, citations):
    require(type(raw) is str and raw.strip() and "<!" not in raw and "<?" not in raw, "段落无效")
    root = xml.fromstring("<p>" + raw + "</p>")

    def read(node, in_note=False):
        if node.text:
            yield node.text, None
        for tag in node:
            if tag.tag == "fn" and not in_note:
                n = tag.attrib["n"]
                key = ("note", section, n)
                require(n.isdecimal() and key not in notes and set(tag.attrib) == {"n"}, "注号冲突")
                body = list(read(tag, True))
                require("".join(s for s, _ in body).strip(), "空注释")
                marker = (f"〔注{n}〕", key)
                notes[key] = list(_wrap([marker, *body], 10))
                yield marker
            elif tag.tag == "br" and not (len(tag) or tag.text or tag.attrib):
                yield "\n", None
            elif tag.tag == "i" and not tag.attrib:
                yield from read(tag, in_note)
            else:
                raise ValueError("PDF 不支持此段落标记")
            if tag.tail:
                yield tag.tail, None

    runs = list(read(root))
    require("".join(s for s, key in runs if not key).strip(), "正文为空")
    return list(_wrap([(f"§{number}  ", None), *runs, *citations]))


def _paginate(rows, notes):
    """Reserve the foot of the page for every note called from a row before placing it."""
    body, foot = [], []
    for row in rows:
        extra = [line for key, _, _ in row[2] for line in notes.get(key, [])]
        if body and len(body) + len(foot) + 1 + len(extra) > _HEIGHT:
            yield body + [None] * (_HEIGHT - len(body) - len(foot)) + foot
            body, foot = [], []
        body.append(row)
        foot.extend(extra)
        while len(body) + len(foot) > _HEIGHT:
            # A note longer than a page continues in order before the next body row.
            page = body + foot
            yield page[:_HEIGHT]
            body, foot = page[_HEIGHT:], []
    if body:
        yield body + [None] * (_HEIGHT - len(body) - len(foot)) + foot


def _sections(book):
    chapters = book["outline"]
    ids = [ch["id"] for ch in chapters]
    require(
        ids
        and all(valid(key) for key in ids)
        and len(ids) == len(set(ids))
        and book.get("chapter_order", ids) == ids,
        "卷目录缺失、重复或次序冲突",
    )
    toc = list(_wrap([(_label(book["title"]), None)], 22))
    toc.extend(_wrap([(_label(book["author"]), None)], 14))
    toc.extend(_wrap([("目录", None)], 16))
    titles = [_label(ch["title"]) for ch in chapters]
    references = book.get("bibliography", [])
    if references:
        titles.append("参考书目")
    for i, title in enumerate(titles):
        toc.extend(_heading(title, ("toc", i), 12))
    pages = list(_paginate(toc, {}))
    citations = defaultdict(list)
    bibliography, keys = [], set()
    for n, ref in enumerate(references, 1):
        key = ref["id"]
        pos = ref["number"]
        require(valid(key) and key not in keys and type(pos) is int and pos > 0, "书目编号无效")
        keys.add(key)
        marker = (f"〔书{n}〕", ("ref", key))
        citations[ref["section"], pos].append(marker)
        bibliography.extend(_wrap([marker, (_label(ref["title"]), None)]))
    for i, ch in enumerate(chapters):
        section, notes = ch["id"], {}
        lines = _heading(titles[i], ("toc", i), 18)
        require(type(ch["paragraphs"]) is list and ch["paragraphs"], "整卷存在空章")
        for n, text in enumerate(ch["paragraphs"], 1):
            refs = citations.pop((section, n), [])
            lines.extend(_paragraph(section, n, text, notes, refs))
        pages.extend(_paginate(lines, notes))
    require(not citations, "书目未指向实际段落")
    if bibliography:
        head = _heading(titles[-1], ("toc", len(chapters)), 18)
        pages.extend(_paginate(head + bibliography, {}))
    return pages, titles


def _page(i):
    return 7 + 2 * i


def _layout(book):
    try:
        pages, titles = _sections(book)
    except (KeyError, TypeError, AttributeError, RecursionError, xml.ParseError) as exc:
        raise ValueError("卷稿字段或 XML 标记有误") from exc
    positions = defaultdict(list)
    lines, links = [], [[] for _ in pages]
    for i, page in enumerate(pages):
        printed = []
        for j, row in enumerate(page):
            if row is None:
                continue
            text, size, spans = row
            y = 756 - 24 * j
            printed.append((72, y, size, text))
            for key, left, right in spans:
                positions[key].append((i, 72 + left, y - 3, 72 + right, y + size))
        printed.append((292, 44, 10, str(i + 1)))
        lines.append(printed)
    bookmarks = []

    def point(hit):
        return _page(hit[0]), hit[1], hit[4]

    for key, pair in positions.items():
        require(len(pair) == 2, "目录或注引缺少对应落点")
        start, end = pair

        links[start[0]].append((start[1:], point(end)))
        if key[0] == "toc":
            bookmarks.append((titles[key[1]], point(end)))
        else:
            links[end[0]].append((end[1:], point(start)))
    return lines, links, bookmarks


def _dest(point):
    number, x, y = point
    return f" /Dest [{number} 0 R /XYZ {x} {y} null] >>"


def _refs(numbers):
    return " ".join(f"{i} 0 R" for i in numbers)


def _roots(count, entries):
    kids = _refs(_page(i) for i in range(count))
    first = _page(count)
    last = first + entries - 1
    return [
        _CATALOG,
        f"<< /Type /Pages /Count {count} /Kids [{kids}] >>",
        *_FONTS,
        f"<< /Type /Outlines /Count {entries} /First {first} 0 R /Last {last} 0 R >>",
    ]


def _bookmark(i, first, count):
    prev = f" /Prev {first + i - 1} 0 R" if i else ""
    nxt = f" /Next {first + i + 1} 0 R" if i + 1 < count else ""
    return f"<< /Parent 6 0 R{prev}{nxt} /Title <feff"


def render(book):
    lines, links, marks = _layout(book)
    objects = _roots(len(lines), len(marks))
    first = _page(len(lines))
    annots = []
    for i, page in enumerate(lines):
        start = first + len(marks) + len(annots)
        refs = _refs(range(start, start + len(links[i])))
        objects.append(f"{_PAGE}{_page(i) + 1} 0 R /Annots [{refs}] >>")
        stream = ""
        for x, y, size, text in page:
            chars = text.encode("utf-16-be").hex()
            stream += f"BT /F1 {size} Tf {x} {y} Td <{chars}> Tj ET\n"
        objects.append(f"<< /Length {len(stream)} >>\nstream\n{stream}endstream")
        for rect, target in links[i]:
            annots.append(_LINK + " ".join(map(str, rect)) + "]" + _dest(target))
    for i, (title, target) in enumerate(marks):
        label = title.encode("utf-16-be").hex()
        objects.append(_bookmark(i, first, len(marks)) + label + ">" + _dest(target))
    objects.extend(annots)
    data = bytearray(_HEADER)
    table = ["0000000000 65535 f \n"]
    for n, obj in enumerate(objects, 1):
        table.append(f"{len(data):010d} 00000 n \n")
        data.extend(f"{n} 0 obj\n{obj}\nendobj\n".encode("ascii"))
    offset = len(data)
    data.extend((f"xref\n0 {len(table)}\n" + "".join(table)).encode())
    tail = f"trailer\n<< /Size {len(table)} /Root 1 0 R >>\nstartxref\n{offset}\n%%EOF\n"
    return bytes(data) + tail.encode()


def _objects(raw, count):
    require(type(raw) is bytes and raw.startswith(_HEADER), "PDF 文件头错误")
    trailer = re.search(
        rb"trailer\n<< /Size (\d+) /Root 1 0 R >>\nstartxref\n(\d+)\n%%EOF\n\Z", raw
    )
    require(trailer and int(trailer[1]) == count + 1, "PDF 尾部或对象数错误")
    start = int(trailer[2])
    header = f"xref\n0 {count + 1}\n0000000000 65535 f \n".encode()
    require(raw.startswith(header, start), "PDF 交叉引用表位置错误")
    data = raw[start + len(header) : trailer.start()]
    require(len(data) == count * 20, "PDF 交叉引用表长度错误")
    offsets = []
    for pos in range(0, len(data), 20):
        row = data[pos : pos + 20]
        require(re.fullmatch(rb"\d{10} 00000 n \n", row), "PDF 交叉引用无效")
        offsets.append(int(row[:10]))
    require(offsets[0] == len(_HEADER), "PDF 首对象错位")
    offsets.append(start)
    objects = [None]
    for i, (a, b) in enumerate(zip(offsets, offsets[1:]), 1):
        obj = raw[a:b]
        prefix = f"{i} 0 obj\n".encode()
        require(obj.startswith(prefix) and obj.endswith(b"\nendobj\n"), "PDF 对象边界不符")
        objects.append(obj[len(prefix) : -8].decode("ascii"))
    return objects


def _target(obj):
    address = re.fullmatch(r"(.+) /Dest \[(\d+) 0 R /XYZ (\d+) (\d+) null\] >>", obj)
    require(address, "PDF 缺少内部落点")
    return address[1], tuple(map(int, address.groups()[1:]))


def _read_lines(obj):
    match = re.fullmatch(r"<< /Length (\d+) >>\nstream\n(.*)endstream", obj, re.S)
    require(match and int(match[1]) == len(match[2]) and match[2].endswith("\n"), "PDF 文流损坏")
    actual = []
    for row in match[2][:-1].split("\n"):
        token = re.fullmatch(r"BT /F1 (\d+) Tf (\d+) (\d+) Td <([a-f0-9]*)> Tj ET", row)
        require(token, "PDF 文字操作不符")
        value = bytes.fromhex(token[4]).decode("utf-16-be")
        actual.append((int(token[2]), int(token[3]), int(token[1]), value))
    return actual


def verify(raw, book):
    """Reconstruct the visible texts, each link pair and navigation title from PDF objects."""
    lines, links, marks = _layout(book)
    first = _page(len(lines))
    index = first + len(marks)
    objects = _objects(raw, index - 1 + sum(map(len, links)))
    require(objects[1:7] == _roots(len(lines), len(marks)), "PDF 目录、页面树或字体不符")
    for i, page in enumerate(lines):
        prefix = f"{_PAGE}{_page(i) + 1} 0 R /Annots ["
        obj = objects[_page(i)]
        require(obj.startswith(prefix) and obj.endswith("] >>"), "PDF 页面或正文引用不符")
        refs = obj[len(prefix) : -4]
        require(refs == _refs(range(index, index + len(links[i]))), "PDF 链接引用或次序不符")
        require(_read_lines(objects[_page(i) + 1]) == page, "PDF 正文或注释与书稿不符")
        for box, dest in links[i]:
            tag, target = _target(objects[index])
            require(tag == _LINK + " ".join(map(str, box)) + "]", "PDF 链接区域与文字不符")
            require(target == dest, "PDF 目录、注释或书目链接落点不符")
            index += 1
    for i, (title, dest) in enumerate(marks):
        tag, target = _target(objects[first + i])
        prefix = _bookmark(i, first, len(marks))
        require(tag.startswith(prefix) and tag.endswith(">"), "PDF 书签层次不符")
        text = bytes.fromhex(tag[len(prefix) : -1]).decode("utf-16-be")
        require(text == title and target == dest, "PDF 书签标题或落点不符")
