"""Bounded single-section proof sheet. Inline numbered notes, no external converters."""

from io import BytesIO
import re
from xml.etree import ElementTree as xml
from xml.sax.saxutils import escape
from zipfile import ZipFile, ZipInfo

from kernel03.graph import require

W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
MAIN = "application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"
REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument"
TYPES = "http://schemas.openxmlformats.org/package/2006/content-types"
LINKS = "http://schemas.openxmlformats.org/package/2006/relationships"


def _lines(book):
    """Print the whole approved section in order, keeping note numbers beside their text."""
    (section,) = book["outline"]
    result = [section["id"]]
    for n, text in enumerate(section["paragraphs"], 1):
        require("<!" not in text and "<?" not in text, "正文含外部标记")
        try:
            node = xml.fromstring("<p>" + text + "</p>")
        except xml.ParseError as exc:
            raise ValueError("校样正文标记不完整") from exc
        for child in node.iter():
            require(child.tag in ("p", "fn", "i", "br", "m"), "模板不支持此标记")
            if child.tag == "fn":
                child.text = f"〔{child.attrib['n']}〕" + (child.text or "")
            if child.tag == "br":
                child.text = "\n"
            if child.tag == "m":
                child.text = f"〔{child.attrib['print']}〕"
        line = f"§{n}  " + "".join(node.itertext())
        require(all(c == "\n" or 32 <= ord(c) <= 65533 for c in line), "校样不支持此字符")
        result.extend(line.split("\n"))
    return result


def _docx(lines):
    paragraphs = []
    for i, line in enumerate(lines):
        style = '<w:b/><w:sz w:val="32"/>' if not i else '<w:sz w:val="24"/>'
        paragraphs.append(
            '<w:p><w:pPr><w:spacing w:after="150" w:line="380"/></w:pPr>'
            '<w:r><w:rPr><w:rFonts w:eastAsia="宋体"/>' + style + "</w:rPr>"
            '<w:t xml:space="preserve">' + escape(line) + "</w:t></w:r></w:p>"
        )
    files = {
        "[Content_Types].xml": f'<Types xmlns="{TYPES}">'
        '<Default Extension="rels" '
        'ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        f'<Override PartName="/word/document.xml" ContentType="{MAIN}"/></Types>',
        "_rels/.rels": f'<Relationships xmlns="{LINKS}"><Relationship Id="r1" '
        f'Type="{REL}" Target="word/document.xml"/></Relationships>',
        "word/document.xml": f'<w:document xmlns:w="{W}"><w:body>'
        + "".join(paragraphs)
        + '<w:sectPr><w:pgSz w:w="11906" w:h="16838"/></w:sectPr></w:body></w:document>',
    }
    buffer = BytesIO()
    with ZipFile(buffer, "w") as archive:
        for name, body in files.items():
            archive.writestr(ZipInfo(name), body.encode())
    return buffer.getvalue()


def _print_rows(lines):
    return [line[a : a + 37] for line in lines for a in range(0, len(line) or 1, 37)]


def _pdf(lines):
    """Fixed A4 proof form using the standard Simplified Chinese CID font collection."""
    rows = _print_rows(lines)
    pages = [rows[i : i + 32] for i in range(0, len(rows), 32)]
    kids = " ".join(f"{6 + 2 * i} 0 R" for i in range(len(pages)))
    objects = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        f"<< /Type /Pages /Count {len(pages)} /Kids [{kids}] >>",
        "<< /Type /Font /Subtype /Type0 /BaseFont /STSong-Light /Encoding /UniGB-UCS2-H "
        "/DescendantFonts [4 0 R] >>",
        "<< /Type /Font /Subtype /CIDFontType0 /BaseFont /STSong-Light /CIDSystemInfo "
        "<< /Registry (Adobe) /Ordering (GB1) /Supplement 4 >> /DW 1000 "
        "/W [1 95 500] /FontDescriptor 5 0 R >>",
        "<< /Type /FontDescriptor /FontName /STSong-Light /Flags 6 "
        "/FontBBox [-25 -254 1000 880] /ItalicAngle 0 /Ascent 880 /Descent -120 "
        "/CapHeight 700 /StemV 80 >>",
    ]
    for i, page in enumerate(pages):
        stream = "BT\n/F1 12 Tf\n72 766 Td\n22 TL\n"
        for row in page:
            stream += "<" + row.encode("utf-16-be").hex() + "> Tj\nT*\n"
        stream += "ET\n"
        objects.append(
            "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] "
            f"/Resources << /Font << /F1 3 0 R >> >> /Contents {7 + 2 * i} 0 R >>"
        )
        objects.append(f"<< /Length {len(stream)} >>\nstream\n{stream}endstream")
    body = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = []
    for i, value in enumerate(objects, 1):
        offsets.append(len(body))
        body.extend(f"{i} 0 obj\n{value}\nendobj\n".encode("ascii"))
    start = len(body)
    size = len(objects) + 1
    table = f"xref\n0 {size}\n0000000000 65535 f \n"
    table += "".join(f"{n:010d} 00000 n \n" for n in offsets)
    trailer = f"trailer\n<< /Size {size} /Root 1 0 R >>\nstartxref\n{start}\n%%EOF\n"
    return bytes(body) + (table + trailer).encode()


def _table(book):
    part = book["outline"][0]
    return (
        "section\tparagraphs\tpdf\tprinted\n"
        f"{part['id']}\t{len(part['paragraphs'])}\t{book['cursor']['pdf']}\t"
        f"{book['cursor']['printed']}\n"
    ).encode()


def validate(book: dict) -> None:
    """Reject text known to be unprintable before committing the manuscript."""
    _lines(book)
    for key in ("pdf", "printed"):
        value = str(book["cursor"][key])
        require(value and not any(c in value for c in "\r\n\t"), "章节表页码无效")


def render(role, book):
    """Compile one missing artifact from a verified edition."""
    if role == "chapter_table":
        return _table(book)
    return {"docx": _docx, "pdf": _pdf}[role](_lines(book))


def verify(role, raw, book):
    """Read the actual document runs, PDF text operators or table back in source order."""
    if role == "chapter_table":
        require(raw == _table(book), "章节表不符")
        return
    lines = _lines(book)
    if role == "docx":
        with ZipFile(BytesIO(raw)) as archive:
            require(archive.testzip() is None, "DOCX 校验失败")
            doc = xml.fromstring(archive.read("word/document.xml"))
            actual = [item.text or "" for item in doc.iter("{" + W + "}t")]
        require(actual == lines, "DOCX 正文不符")
    else:
        tokens = re.findall(rb"^<([0-9a-f]*)> Tj$", raw, re.M)
        actual = [bytes.fromhex(token.decode()).decode("utf-16-be") for token in tokens]
        require(
            raw.startswith(b"%PDF-1.4")
            and raw.endswith(b"%%EOF\n")
            and b"/FontDescriptor 5 0 R" in raw
            and b"5 0 obj\n<< /Type /FontDescriptor /FontName /STSong-Light" in raw
            and actual == _print_rows(lines),
            "PDF 正文不符",
        )
