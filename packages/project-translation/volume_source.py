"""Reassemble complete source paragraphs before selecting a bounded chapter prefix."""

import re

from kernel03.graph import digest, require, valid

_NOTE = re.compile(r'<fn n="([1-9][0-9]*)">([^<]*)</fn>')


def _text(value):
    return (
        type(value) is str
        and value.strip()
        and value.splitlines() == [value]
        and not re.search(r"[\x00-\x08\x0b-\x1f\ud800-\udfff\ufffe\uffff]", value)
    )


def _notes(text, start):
    """Source syntax is literal text plus canonical numbered notes, never arbitrary XML."""
    notes = []
    for match in _NOTE.finditer(text):
        number, body = match.groups()
        require(number == str(start + len(notes)) and body.strip(), "原文注号不连续或注释为空")
        notes.append(number)
    body = _NOTE.sub("", text)
    require(body.strip() and "<" not in body, "原文正文为空或有非法、嵌套或残缺标记")
    return notes


def _sections(chapters):
    require(type(chapters) is list and chapters, "须指定章节目录")
    names = []
    for chapter in chapters:
        require(
            type(chapter) is dict
            and set(chapter) == {"id", "title"}
            and valid(chapter["id"])
            and chapter["id"] not in (".", "..")
            and _text(chapter["title"]),
            "章节标识或标题无效",
        )
        names.append(chapter["id"])
    require(len(set(names)) == len(names), "章节标识重复")
    return names


def _parts(source):
    require(type(source) is dict and set(source) == {"pages"}, "原卷格式无效")
    pages = source["pages"]
    require(type(pages) is list and pages, "缺少原页")
    previous = None
    for page in pages:
        require(
            type(page) is dict
            and set(page) == {"pdf", "printed", "parts"}
            and type(page["pdf"]) is int
            and page["pdf"] > 0
            and (previous is None or page["pdf"] == previous + 1)
            and _text(page["printed"])
            and type(page["parts"]) is list
            and page["parts"],
            "原卷缺页、乱序或页码与段片不全",
        )
        previous = page["pdf"]
        for index, part in enumerate(page["parts"]):
            require(
                type(part) is dict
                and set(part) == {"section", "number", "text", "end"}
                and type(part["number"]) is int
                and type(part["end"]) is bool
                and (part["end"] or index == len(page["parts"]) - 1)
                and _text(part["text"]),
                f"PDF {previous} 原文段片无效",
            )
            yield previous, page["printed"], part


def units(source, chapters):
    """One complete unit per paragraph, including its notes and the precise page breaks."""
    names = _sections(chapters)
    chapter = 0
    number = note = 1
    fragments, rows = [], []
    for pdf, printed, part in _parts(source):
        section = part["section"]
        if section != names[chapter]:
            require(
                not fragments
                and number > 1
                and chapter + 1 < len(names)
                and names[chapter + 1] == section,
                f"PDF {pdf} 章节接缝错位或有缺段",
            )
            chapter += 1
            number = note = 1
        require(part["number"] == number, f"PDF {pdf} 段号跳跃、重复或缺续片")
        fragments.append((pdf, printed, part["text"]))
        if part["end"]:
            text = "".join(fragment for _, _, fragment in fragments)
            notes = _notes(text, note)
            rows.append(
                dict(
                    section=section,
                    number=number,
                    text=text,
                    pages=[page for page, _, _ in fragments],
                    notes=notes,
                    anchor=digest([section, number, fragments]),
                )
            )
            fragments = []
            number += 1
            note += len(notes)
    require(not fragments and chapter == len(names) - 1, "末段未完或章节缺失")
    return rows


def select(rows, offset, through, limits):
    """Select from units() using absolute paragraph counts. Never split the first unit."""
    require(
        type(rows) is list
        and rows
        and type(offset) is int
        and type(through) is int
        and 0 <= offset <= through <= len(rows),
        "已交付范围或授权上限无效",
    )
    require(
        type(limits) is dict
        and set(limits) == {"units", "pages", "bytes"}
        and all(type(n) is int and n > 0 for n in limits.values()),
        "段、页及原文字节预算须为正整数",
    )
    if offset == len(rows):
        return []
    require(offset < through, "下一段超出授权范围")
    selected = []
    pages = set()
    size = 0
    for index in range(offset, min(through, offset + limits["units"])):
        row = rows[index]
        if row["section"] != rows[offset]["section"]:
            break
        pages.update(row["pages"])
        size += len(row["text"].encode("utf-8")) + (1 if selected else 0)
        if len(pages) > limits["pages"] or size > limits["bytes"]:
            require(selected, f"完整原文单元超限，需 {len(pages)} 页、{size} 字节，保留原段")
            break
        selected.append(row)
    return selected
