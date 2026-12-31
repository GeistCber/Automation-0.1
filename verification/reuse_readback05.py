"""Read the three short P5 editions against the original fixtures, never a saved book.json."""

from importlib import import_module
from io import BytesIO
from pathlib import Path
import re
from xml.etree import ElementTree as xml
from zipfile import ZipFile

from jobs.edition.preview_files import Evidence
from kernel03.graph import require


def _expected(project, texts, references):
    chapters = project["chapters"]
    units = import_module("packages.project-translation.volume_source").units
    rows = units(project["source"], chapters)
    require(len(rows) == len(texts) == project["through"], "样本或授权未覆盖整卷")
    outline = [dict(chapter, paragraphs=[]) for chapter in chapters]
    by_id = {chapter["id"]: chapter["paragraphs"] for chapter in outline}
    for row, text in zip(rows, texts, strict=True):
        require(
            re.findall(r'<fn n="([0-9]+)">', text) == row["notes"],
            "预制译稿与原文注号或归属不同",
        )
        by_id[row["section"]].append(text)
    book = dict(
        title=project["title"],
        author=project["author"],
        outline=outline,
        bibliography=references,
    )
    return book, sum(len(row["notes"]) for row in rows)


def _word(raw, headings):
    with ZipFile(BytesIO(raw)) as archive:
        doc = xml.fromstring(archive.read("word/document.xml"))
    w = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    targets = {}
    for paragraph in doc.iter(w + "p"):
        for mark in paragraph.iter(w + "bookmarkStart"):
            targets[mark.get(w + "name")] = "".join(paragraph.itertext())
    links = list(doc.iter(w + "hyperlink"))
    contents = [targets[a.get(w + "anchor")] for a in links[: len(headings)]]
    require(contents == headings, "Word 目录未落在样本标题上")
    return len(links)


def _epub(raw, headings, notes):
    with ZipFile(BytesIO(raw)) as archive:
        path = xml.fromstring(archive.read("META-INF/container.xml")).find(".//{*}rootfile")
        package = xml.fromstring(archive.read(path.attrib["full-path"]))
        pages = {
            item.get("id"): xml.fromstring(archive.read("EPUB/" + item.get("href")))
            for item in package.find("{*}manifest")
        }
    spine = [pages[node.get("idref")] for node in package.find("{*}spine")]
    titles = [page.findtext("{*}body/{*}h1") for page in spine]
    require(titles == headings and len(pages) == len(spine) + 1, "EPUB 阅读顺序或附加章节错误")
    require(sum(len(page.findall(".//{*}aside")) for page in spine) == notes, "EPUB 注释数异常")
    return sum(len(page.findall(".//{*}a")) for page in pages.values())


def check(root: Path, project: dict, texts: list[str], references: list[dict]) -> dict:
    """Verify text, anchors and backlinks, then count links independently for these fixtures."""
    book, notes = _expected(project, texts, references)
    evidence = Evidence(root)
    files = {}
    for kind in ("docx", "pdf", "epub"):
        raw = evidence.read(f"final/book.{kind}")
        import_module("packages.project-translation.final_" + kind).verify(raw, book)
        files[kind] = raw
    evidence.verify()

    titles = [c["title"] for c in project["chapters"]]
    word_titles = titles + (["注释"] if notes else []) + (["书目"] if references else [])
    word = _word(files["docx"], word_titles)
    epub = _epub(files["epub"], titles + (["书目"] if references else []), notes)
    pdf = files["pdf"]
    outline = re.findall(rb"/Title <feff([0-9a-f]+)>", pdf)
    actual = [bytes.fromhex(s.decode()).decode("utf-16-be") for s in outline]
    require(actual == titles + (["参考书目"] if references else []), "PDF 书签与样本不符")
    pages = pdf.count(b"/Type /Page ")
    links = pdf.count(b"/Subtype /Link ")
    pairs = notes + len(references)
    require(
        pages == len(actual) + 1
        and links == epub == len(actual) + 2 * pairs
        and word == 2 * (len(word_titles) + pairs),
        "短卷页数或目录、注释和书目往返链接数不符",
    )
    return dict(
        chapters=len(titles),
        paragraphs=len(texts),
        notes=notes,
        references=len(references),
        docx_links=word,
        pdf_pages=pages,
        pdf_links=links,
        epub_links=epub,
    )
