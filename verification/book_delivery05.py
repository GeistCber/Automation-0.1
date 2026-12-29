"""Offline content replay of the historical §84–104 batch. No WPS or publication."""

from hashlib import sha256
import json
from pathlib import Path
import runpy
import tempfile
from xml.etree import ElementTree as ET
from zipfile import ZipFile

from jobs.edition import compare, inplace
from kernel03.graph import digest, encode, require


BOOK = compare.BOOK / "book.json"
LEDGER = compare.BOOK / "book-合并台账.json"
OUTPUT = Path("笛卡尔/中译/第一哲学沉思录")
START = "descartes-meditations-resp-4-part2-fix-p81-2026-12-27"
FINISH = "descartes-meditations-resp-4-part3-2026-12-29"
REPLAY = "offline-reconstructed-resp-4-84-104"
TOOLS = {
    "合并译文片段.py": "061e6da13c60de8eaf329a00098805e0ededae8662a442da20664e8d913cc6ed",
    "编译书稿.py": "c168ae86a98a48cf0117d0c02ebc577f987c252d6f0288ead427dd639cfdd2f4",
    "编译EPUB.py": "0b9d9dd12bdd1d5982485cc9e9f1eda4602045e82d6a7b7dcdf9eb7ef89bceef",
}
AT_HASH = "82fd192eabbbaf8eb28b60c80b7411ff6120d2d25ee24f85b48d0ad500ab2732"
BASE_HASH = "7255cf1c6b991df4b1e64cde18b8d89923e192f60defcf1569676e2abfda489b"
REFERENCE_HASH = "4643a98e7833c4b7857bc798032111d31b47c435f6f6e694803fd4e9597b978f"
LEDGER_HASH = "d84f98ccc0637d04e149f48e813d83a5484dc355dc2a88ca4876cf23d0488e43"


def _bytes(root, name, expected):
    data = compare.checked_file(root, name).read_bytes()
    require(sha256(data).hexdigest() == expected, f"复演来源与核对版本不符 {name}")
    return data


def _tool(root, name):
    # Only these three reviewed snapshots are executable. Never call build() or main().
    relative = Path("工具") / name
    _bytes(root, relative, TOOLS[name])
    return runpy.run_path(str(root / relative))


def _previous(reference, before, additions):
    _bytes(reference, BOOK, REFERENCE_HASH)
    rows, _ = compare._book(compare.checked_file(reference, BOOK))
    require(len(before) == 83 and before + additions == rows, "历史章节与前文或新增段落不符")
    ledger = json.loads(
        _bytes(reference, LEDGER, LEDGER_HASH), object_pairs_hook=compare.unique_fields
    )
    accepted = ledger["accepted_tasks"]
    require(list(accepted)[23:25] == [START, FINISH], "历史台账顺序不符")
    for task, paragraphs in ((START, before), (FINISH, rows)):
        receipt = accepted[task]
        require(
            receipt["section_id"] == "resp-4"
            and receipt["operation"] == "revise_full"
            and receipt["result_section_sha256"] == digest(paragraphs),
            "历史章节摘要与台账不符",
        )
    prior = dict(list(accepted.items())[:24])
    return {**ledger, "accepted_tasks": prior}, accepted[FINISH]


def _merge(root, raw, rows, additions, previous, historical):
    path, ledger = root / BOOK, root / LEDGER
    fragment = dict(
        task_id=REPLAY,
        section_id="resp-4",
        mode="revise",
        expected_section_sha256=digest(rows),
        paragraphs=rows + additions,
    )
    request = root / "reconstructed.json"
    request.write_bytes(encode(fragment).encode())
    ledger.write_bytes(encode(previous).encode())
    start = ledger.read_bytes()
    apply = _tool(root, "合并译文片段.py")["apply_merge"]
    preview = apply(path, request, ledger, dry_run=True)
    require(
        preview["status"] == "dry_run_ok"
        and path.read_bytes() == raw
        and ledger.read_bytes() == start,
        "预演修改了镜像或未通过",
    )
    result = apply(path, request, ledger)
    after, end = path.read_bytes(), ledger.read_bytes()
    expected, section_hash = inplace._extend(raw, 83, additions)
    require(
        result["status"] == "applied"
        and result["operation"] == "revise_full"
        and preview["section_sha256_after"] == result["section_sha256_after"] == section_hash
        and section_hash == historical["result_section_sha256"]
        and after == expected,
        "合入超出获准增量或已有字节发生变化",
    )
    records = json.loads(end, object_pairs_hook=compare.unique_fields)["accepted_tasks"]
    last = records.pop(REPLAY)
    require(
        records == previous["accepted_tasks"]
        and last["fragment_sha256"] == digest(fragment)
        and last["result_section_sha256"] == section_hash
        and last["operation"] == "revise_full",
        "回执内容或历史记录不符",
    )
    duplicate = apply(path, request, ledger)
    require(
        duplicate["status"] == "no_op"
        and duplicate["reason"] == "already_applied"
        and (after, end) == (path.read_bytes(), ledger.read_bytes()),
        "重放产生了重复的书稿或台账写入",
    )
    return dict(
        previous_records=len(records),
        previous_digest=digest(records),
        task=REPLAY,
        checks=[preview["status"], result["status"], duplicate["status"]],
        fragment=digest(fragment),
        historical_fragment=historical["fragment_sha256"],
        through_83=digest(rows),
        through_104=section_hash,
        additions=digest(additions),
        preserved_bytes=True,
        book_sha256=sha256(after).hexdigest(),
    )


def _docx(root, old, new):
    try:
        tool = _tool(root, "编译书稿.py")
    except ModuleNotFoundError:
        return {"status": "missing_dependency"}
    baseline = root / "prepared-83.docx"
    output = root / OUTPUT.with_suffix(".docx")
    tool["prepare"](old, baseline)
    append = tool["append_chapters"]
    changed = append(new, baseline, output)
    require(changed == {"resp-4": 21}, "DOCX 增量与章节不符")
    require(not append(new, output, None, apply_changes=False), "DOCX 回读仍有增量")
    with ZipFile(output) as package:
        require(package.testzip() is None, "DOCX 损坏")
        body = package.read("word/document.xml")
        notes = package.read("word/footnotes.xml")
    return dict(
        status="content_verified",
        changed=changed,
        body=sha256(body).hexdigest(),
        notes=sha256(notes).hexdigest(),
        baseline="prepared_from_83",
    )


def _epub(root, new, additions):
    output = root / OUTPUT.with_suffix(".epub")
    result = _tool(root, "编译EPUB.py")["build_epub"](root / BOOK, output)
    with ZipFile(output) as package:
        require(package.testzip() is None and result["status"] == "ok", "EPUB 损坏")
        nav = ET.fromstring(package.read("OEBPS/nav.xhtml"))
        links = nav.findall(".//{*}nav[@id='toc']//{*}a")
        require(len(links) == len(new["outline"]), "EPUB 目录长度不符")
        for link, entry in zip(links, new["outline"]):
            filename, anchor = link.attrib["href"].split("#")
            page = package.read("OEBPS/" + filename)
            document = ET.fromstring(page)
            require(
                anchor == "sec-" + entry["id"]
                and document.find(f".//{{*}}section[@id='{anchor}']") is not None,
                "EPUB 目录跳转目标缺失或顺序错误",
            )
            if entry["id"] == "resp-4":
                chapter = page
    section = ET.fromstring(chapter).find(".//{*}section[@id='sec-resp-4']")
    rows = [
        p
        for p in section.findall("{*}p")
        if p.get("class") not in ("section-orig", "section-coords")
    ]
    require(len(rows) == 104, "EPUB 第四组答辩段数不符")
    references = [ref for p in rows[83:] for ref in p.findall(".//{*}a[@class='fn-ref']")]
    notes = {n.get("id"): n for n in section.findall(".//{*}aside")}
    for ref in references:
        target = notes[ref.attrib["href"].removeprefix("#")]
        backlink = target.find(".//{*}a[@class='fn-back']")
        require(
            backlink is not None and backlink.get("href") == "#" + ref.get("id"),
            "EPUB 注释返回不符",
        )
    markers = sum(len(p.findall(".//{*}span[@class='page-marker']")) for p in rows[83:])
    tags = ET.fromstring("<batch>" + "".join(additions) + "</batch>")
    require(
        markers == len(list(tags.iter("m"))) and len(references) == len(list(tags.iter("fn"))),
        "EPUB 页标或脚注数量有异",
    )
    return dict(
        status="content_verified",
        toc=len(links),
        added_note_pairs=len(references),
        added_markers=markers,
        chapter=sha256(chapter).hexdigest(),
    )


def replay(original: Path, base: Path, reference: Path, paragraphs: list[str]) -> dict:
    """Accept only the 21 recorded paragraphs. Return evidence, never manuscript text."""
    require(
        type(paragraphs) is list
        and len(paragraphs) == 21
        and all(type(p) is str for p in paragraphs),
        "须按段序传入 §84–104",
    )
    roots = (original, base, reference)
    temp = Path(tempfile.gettempdir()).resolve()
    require(
        all(p.is_absolute() and p.resolve() == p and not temp.is_relative_to(p) for p in roots)
        and len(set(roots)) == 3,
        "来源和临时目录须独立",
    )
    raw = _bytes(base, BOOK, BASE_HASH)
    old = json.loads(raw, object_pairs_hook=compare.unique_fields)
    require(
        old["source"] == compare.AT.as_posix()
        and old["title"] == OUTPUT.name
        and not old.get("coauthors")
        and old["cursor"]["section"] == "resp-4",
        "原著路径、封面或游标不符",
    )
    rows = inplace._section(old)
    prior, historical = _previous(reference, rows, paragraphs)
    inputs = {(original, Path("工具") / name): code for name, code in TOOLS.items()}
    inputs.update({(base, BOOK): BASE_HASH, (base, compare.AT): AT_HASH})
    with tempfile.TemporaryDirectory(prefix="book-content-") as tmp:
        root = Path(tmp).resolve() / "哲学著作首版中译"
        for (folder, relative), expected in inputs.items():
            path = root / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(_bytes(folder, relative, expected))
        (root / OUTPUT.parent).mkdir(parents=True, exist_ok=True)
        merge = _merge(root, raw, rows, paragraphs, prior, historical)
        new = json.loads((root / BOOK).read_bytes(), object_pairs_hook=compare.unique_fields)
        word = _docx(root, old, new)
        epub = _epub(root, new, paragraphs)
        require(not (root / OUTPUT.with_suffix(".pdf")).exists(), "复演不得导出 PDF")
    inputs.update({(reference, BOOK): REFERENCE_HASH, (reference, LEDGER): LEDGER_HASH})
    for (folder, relative), expected in inputs.items():
        _bytes(folder, relative, expected)
    return dict(
        mode="temporary_historical_content_replay",
        tools=dict(TOOLS),
        path=(Path("哲学著作首版中译") / BOOK).as_posix(),
        merge=merge,
        docx=word,
        epub=epub,
        inputs_unchanged=True,
        formal_write=False,
        limits=[
            "重建片段采用独立任务号，未复原原片段、实际审批、§104 游标或本批术语变更。",
            "DOCX 起稿来自 §83，EPUB 仅验内容。未运行 WPS、PDF 导出或阅读器验收。",
            "本次使用已核对的现行脚本，不能证明历史工具版本或实时模型翻译质量。",
        ],
    )
