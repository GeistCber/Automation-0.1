"""Deterministic EPUB 3 for the approved Chinese volume. No files or external resources."""

from hashlib import sha256
from io import BytesIO
import json
import re
from uuid import NAMESPACE_URL, uuid5
from xml.etree import ElementTree as xml
from zipfile import ZIP_STORED, BadZipFile, ZipFile, ZipInfo

MIME = b"application/epub+zip"
CONTAINER = "META-INF/container.xml"
OPF = "EPUB/package.opf"
XHTML = "http://www.w3.org/1999/xhtml"
EPUB = "http://www.idpf.org/2007/ops"
MAX_BYTES = 32 << 20


def _check(ok, message):
    if not ok:
        raise ValueError(message)


def _text(value):
    _check(
        type(value) is str and value.strip() and all(c.isprintable() for c in value),
        "EPUB 书目信息或标题无效",
    )
    return value


def _input(book):
    outline = book["outline"]
    _check(type(outline) is list and outline, "缺少整卷章节")
    chapters = {_text(c["id"]): c for c in outline}
    order = book.get("chapter_order", list(chapters))
    _check(
        type(order) is list
        and len(chapters) == len(order) == len(outline)
        and set(order) == set(chapters),
        "目录重复或章序不符",
    )
    for chapter in outline:
        rows = chapter["paragraphs"]
        _text(chapter["title"])
        _check(type(rows) is list and rows, "章节缺正文")
    refs = book.get("bibliography", [])
    _check(type(refs) is list, "书目须按序登记")
    ids = set()
    citations = {}
    for i, entry in enumerate(refs, 1):
        key = _text(entry["id"])
        section, number = entry["section"], entry["number"]
        _check(
            key not in ids
            and section in chapters
            and type(number) is int
            and 1 <= number <= len(chapters[section]["paragraphs"]),
            "书目标识重复或来源段越界",
        )
        ids.add(key)
        _text(entry["title"])
        citations.setdefault((section, number), []).append(i)
    return [chapters[key] for key in order], refs, citations


def _link(node, target, label, **attrs):
    a = xml.SubElement(node, "a", href=target, **attrs)
    a.text = label
    return a


def _page(title):
    page = xml.Element(
        "html", {"xmlns": XHTML, "xmlns:epub": EPUB, "lang": "zh-Hans", "xml:lang": "zh-Hans"}
    )
    xml.SubElement(xml.SubElement(page, "head"), "title").text = title
    return page, xml.SubElement(page, "body")


def _inline(node, cid, notes, depth=0):
    _check(depth <= 16, "正文标记嵌套过深")
    content = [node.text or ""]
    for item in node:
        content.append(item.tail or "")
        if item.tag == "i" and not item.attrib:
            content.append(_inline(item, cid, notes, depth + 1))
        elif item.tag == "br" and not item.attrib and not len(item) and not item.text:
            continue
        else:
            _check(
                item.tag == "fn"
                and notes is not None
                and set(item.attrib) == {"n"}
                and item.get("n") == str(len(notes) + 1)
                and "".join(item.itertext()).strip(),
                "不支持的正文标记、注释嵌套或注号错位",
            )
            n = item.get("n")
            _inline(item, cid, None, depth + 1)
            aside = xml.Element("aside", {"epub:type": "footnote", "id": f"{cid}-note-{n}"})
            note = xml.SubElement(aside, "p")
            back = _link(note, f"#{cid}-call-{n}", f"〔{n}〕↩")
            back.tail = item.text
            note.extend(item)
            notes.append(aside)
            tail = item.tail
            item.clear()
            item.tag = "a"
            item.attrib.update(
                {"epub:type": "noteref", "id": f"{cid}-call-{n}", "href": f"#{cid}-note-{n}"}
            )
            xml.SubElement(item, "sup").text = f"〔{n}〕"
            item.tail = tail
    return "".join(content)


def _chapter(cid, chapter, citations):
    page, body = _page(chapter["title"])
    xml.SubElement(body, "h1", id=cid).text = chapter["title"]
    notes = []
    for number, text in enumerate(chapter["paragraphs"], 1):
        _check(
            type(text) is str and not re.search(r"<!|<\?|xmlns|\r", text),
            "段落中存在外部标记或非法字符",
        )
        para = xml.fromstring("<p>" + text + "</p>")
        para.set("id", f"{cid}-p{number}")
        _check(_inline(para, cid, notes).strip(), "正文为空")
        for i in citations.get((chapter["id"], number), []):
            _link(para, f"bibliography.xhtml#ref-{i}", f"[{i}]", id=f"cite-{i}")
        body.append(para)
    body.extend(notes)
    return page


def _bibliography(chapters, refs):
    page, body = _page("书目")
    xml.SubElement(body, "h1", id="bibliography").text = "书目"
    listing = xml.SubElement(body, "ol")
    indexes = {c["id"]: i for i, c in enumerate(chapters, 1)}
    for i, ref in enumerate(refs, 1):
        row = xml.SubElement(listing, "li", id=f"ref-{i}")
        row.text = ref["title"] + " "
        chapter = indexes[ref["section"]]
        label = f"返回第{chapter}章第{ref['number']}段"
        _link(row, f"c{chapter}.xhtml#cite-{i}", label)
    return page


def _documents(book):
    chapters, refs, citations = _input(book)
    title, author = _text(book["title"]), _text(book["author"])
    identity = json.dumps([title, author, chapters, refs], sort_keys=True).encode()
    uid = uuid5(NAMESPACE_URL, "urn:sha256:" + sha256(identity).hexdigest())
    container = xml.Element(
        "container", version="1.0", xmlns="urn:oasis:names:tc:opendocument:xmlns:container"
    )
    xml.SubElement(
        xml.SubElement(container, "rootfiles"),
        "rootfile",
        {"full-path": OPF, "media-type": "application/oebps-package+xml"},
    )
    package = xml.Element(
        "package",
        {"xmlns": "http://www.idpf.org/2007/opf", "version": "3.0", "unique-identifier": "uid"},
    )
    meta = xml.SubElement(package, "metadata", {"xmlns:dc": "http://purl.org/dc/elements/1.1/"})
    xml.SubElement(meta, "dc:identifier", id="uid").text = f"urn:uuid:{uid}"
    xml.SubElement(meta, "dc:title").text = title
    xml.SubElement(meta, "dc:creator").text = author
    xml.SubElement(meta, "dc:language").text = "zh-Hans"
    # A fixed build epoch prevents an interrupted compilation from generating a new edition.
    xml.SubElement(meta, "meta", property="dcterms:modified").text = "1980-01-01T00:00:00Z"
    manifest = xml.SubElement(package, "manifest")
    spine = xml.SubElement(package, "spine")
    nav, body = _page("目录")
    toc = xml.SubElement(body, "nav", {"epub:type": "toc"})
    xml.SubElement(toc, "h1").text = title
    listing = xml.SubElement(toc, "ol")
    docs = {CONTAINER: container, OPF: package}
    pages = {"nav": nav}
    for i, chapter in enumerate(chapters, 1):
        cid = f"c{i}"
        pages[cid] = _chapter(cid, chapter, citations)
    if refs:
        pages["bibliography"] = _bibliography(chapters, refs)
    for key, page in pages.items():
        name = key + ".xhtml"
        docs["EPUB/" + name] = page
        item = xml.SubElement(
            manifest, "item", {"id": key, "href": name, "media-type": "application/xhtml+xml"}
        )
        if key == "nav":
            item.set("properties", "nav")
        else:
            xml.SubElement(spine, "itemref", idref=key)
            _link(xml.SubElement(listing, "li"), name + "#" + key, page.findtext("body/h1"))
    return docs


def _xml(data):
    text = data.decode("utf-8")
    _check("<!" not in text and "<?" not in text, "EPUB 禁止外部标记")
    return xml.fromstring(text)


def _expected(book):
    try:
        return {k: xml.tostring(v, encoding="utf-8") for k, v in _documents(book).items()}
    except (KeyError, IndexError, TypeError, AttributeError, xml.ParseError) as exc:
        raise ValueError("EPUB 书稿元数据或正文格式无效") from exc


def render(book):
    """Create an uncompressed OCF archive with stable member names, dates and order."""
    out = BytesIO()
    with ZipFile(out, "w") as archive:
        for name, body in {"mimetype": MIME, **_expected(book)}.items():
            info = ZipInfo(name)
            info.create_system = 0
            archive.writestr(info, body)
    _check(out.tell() <= MAX_BYTES, "EPUB 超过整卷交付上限")
    return out.getvalue()


def _match(node, expected, path):
    """Compare expanded XML names, ordered mixed content and attributes, not the ZIP hash."""
    _check(
        node.tag == expected.tag
        and node.attrib == expected.attrib
        and node.text == expected.text
        and node.tail == expected.tail
        and len(node) == len(expected),
        "EPUB 元数据、章序、正文或锚点不符 " + path,
    )
    for child, target in zip(node, expected, strict=True):
        _match(child, target, path)


def _links(docs):
    """Resolve links against actual destination IDs. Each note and citation must round-trip."""
    anchors = {}
    links = []
    for path, page in docs.items():
        if not path.endswith(".xhtml"):
            continue
        for node in page.iter():
            if "id" in node.attrib:
                key = path, node.get("id")
                _check(key not in anchors, "EPUB 锚点重复")
                anchors[key] = node
            if node.tag == f"{{{XHTML}}}a" and node.get("id"):
                links.append((path, node))
    for path, link in links:
        file, _, fragment = link.get("href").partition("#")
        dest = "EPUB/" + file if file else path
        target = anchors.get((dest, fragment))
        _check(target is not None, "EPUB 缺少脚注或书目落点")
        refs = list(target.iter(f"{{{XHTML}}}a"))
        back = (path[5:] if file else "") + "#" + link.get("id")
        _check(len(refs) == 1 and refs[0].get("href") == back, "EPUB 脚注或书目无法返回")
    ns = {"h": XHTML, "p": "http://www.idpf.org/2007/opf"}
    toc = docs["EPUB/nav.xhtml"].findall(".//h:nav/h:ol/h:li/h:a", ns)
    spine = docs[OPF].findall("p:spine/p:itemref", ns)
    manifest = {n.get("id"): n.get("href") for n in docs[OPF].findall("p:manifest/p:item", ns)}
    for link, item in zip(toc, spine, strict=True):
        file, _, fragment = link.get("href").partition("#")
        title = anchors.get(("EPUB/" + file, fragment))
        _check(
            manifest[item.get("idref")] == file
            and title is not None
            and title.tag == f"{{{XHTML}}}h1"
            and title.text == link.text,
            "EPUB 目录与阅读顺序或章标题不符",
        )


def verify(raw, book):
    """Read actual ZIP members without extraction, reject undeclared or duplicated resources."""
    _check(type(raw) is bytes and 0 < len(raw) <= MAX_BYTES, "EPUB 文件大小无效")
    expected = _expected(book)
    try:
        with ZipFile(BytesIO(raw)) as archive:
            infos = archive.infolist()
            _check(
                len(infos) == len(expected) + 1
                and set(archive.namelist()) == {"mimetype", *expected}
                and infos[0].filename == "mimetype"
                and infos[0].header_offset == 0
                and not infos[0].extra
                and raw[8:10] == b"\x00\x00"
                and raw[26:30] == b"\x08\x00\x00\x00"
                and all(
                    i.compress_type == ZIP_STORED and not i.flag_bits & 1 and i.file_size > 0
                    for i in infos
                )
                and sum(i.file_size for i in infos) <= MAX_BYTES
                and archive.read("mimetype") == MIME,
                "EPUB 容器、类型或资源清单不符",
            )
            docs = {}
            for path, model in expected.items():
                docs[path] = _xml(archive.read(path))
                _match(docs[path], _xml(model), path)
            _links(docs)
    except (BadZipFile, RuntimeError, OSError, xml.ParseError) as exc:
        raise ValueError("EPUB 压缩包或 XML 无效") from exc
