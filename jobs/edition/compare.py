"""Compare the D054 candidate with a frozen reference without applying a decision."""

import json
import re
from difflib import SequenceMatcher
from hashlib import sha256
from pathlib import Path
from xml.etree import ElementTree as ET

from kernel03.graph import digest, require


BOOK = Path("笛卡尔/书稿/第一哲学沉思录")
ORIGINAL = Path("笛卡尔/原著")
AT = ORIGINAL / "第一哲学沉思录（AT-VII拉丁文1904标准校订本，基于1641初版与1642二版）.json"
BLAEU = ORIGINAL / "la_wikisource_1685/blaeu1685_p101_150.json"
AUX = Path("GPT 暂时接手/分册/笛卡尔·第一哲学沉思录/译文/D054.md")
TERMS = {
    "meditatio",
    "objectiones / responsiones",
    "ratio (rationes)",
    "fides / gratia",
    "perceptio / percipere",
    "clare & distincte",
    "assensio (assensionem cohibere)",
    "voluntas / affectus / judicium",
    "usus vitae / contemplatio veritatis",
}
# Physical PDF page, one-based wikitext lines, both endpoints included.
SLICES = {
    84: ((277, 6, 6),),
    85: ((277, 8, 12),),
    86: ((277, 14, 32),),
    87: ((277, 34, 34), (278, 3, 12)),
}
AUX_LINES = {84: [6], 85: [7], 86: [8, 9, 10, 11], 87: [12]}
NEXT = {
    85: {"paragraph": 86, "pdf": 277, "at_vii": 247, "wikitext_line": 14, "d054_line": 8},
    87: {"paragraph": 88, "pdf": 278, "at_vii": 248, "wikitext_line": 14, "d054_line": 13},
}
LIMITS = (
    "字面比对不判定语义、论证范围、版次优劣或译注是否充分。"
    "台账核对限于当前可重算的历史段落前缀。下一处为本实验定位，不改变任何书稿游标。"
)


def unique_fields(pairs: list[tuple[str, object]]) -> dict[str, object]:
    """Reject ambiguous JSON rather than silently keeping the last occurrence."""
    require(len(dict(pairs)) == len(pairs), "JSON 含重复字段")
    return dict(pairs)


def checked_file(root: str | Path, name: str | Path) -> Path:
    """Resolve a known relative file within the given independent reference or work copy."""
    base = Path(root).absolute()
    path = base / name
    require(
        path.is_relative_to(base)
        and base.is_dir()
        and path.is_file()
        and path.resolve() == path
        and path.stat().st_nlink == 1,
        "对照材料须位于指定独立副本内",
    )
    return path


def _read(root, name):
    return json.loads(
        checked_file(root, name).read_text(encoding="utf-8-sig"), object_pairs_hook=unique_fields
    )


def _book(path: Path) -> tuple[list[str], dict]:
    # Both the historical project and the current edition store one paragraph per
    # line. A layout change requires review, not a fallback that loads all chapters.
    section = reading = terms = False
    seen = 0
    paragraphs = []
    glossary = {}
    with path.open(encoding="utf-8-sig") as stream:
        for line in stream:
            text = line.strip()
            if reading:
                if text in ("]", "],"):
                    reading = section = False
                else:
                    paragraph = json.loads(text.removesuffix(","))
                    require(type(paragraph) is str, "正式稿段落类型错误")
                    paragraphs.append(paragraph)
            elif text == '"id": "resp-4",':
                seen += 1
                section = True
            elif section and text == '"paragraphs": [':
                reading = True
            elif section and text in ("}", "},"):
                section = False
            elif text == '"glossary": {':
                terms = True
            elif terms and text in ("}", "},"):
                terms = False
            elif terms and text.partition(":")[0].strip('"') in TERMS:
                pair = json.loads(
                    "{" + text.removesuffix(",") + "}", object_pairs_hook=unique_fields
                )
                require(len(pair) == 1 and not glossary.keys() & pair.keys(), "正式稿术语重复")
                glossary.update(pair)
    require(
        seen == 1 and not reading and len(paragraphs) >= 88 and glossary,
        "须提供逐行排版的正式稿、唯一的第四组答辩、后接段及术语",
    )
    return paragraphs, glossary


def _at(path: Path) -> tuple[str, dict[int, list[str]]]:
    # Hash the entire original file but only decode the two relevant text fields.
    sha = sha256()
    matches = {}
    page = None
    with path.open("rb") as stream:
        for raw in stream:
            sha.update(raw)
            line = raw.strip()
            if line.startswith(b'"pdf":'):
                page = None
                value = json.loads(line.partition(b":")[2].removesuffix(b","))
                if value in (277, 278):
                    require(value not in matches, "AT 物理页重复")
                    page = matches[value] = {}
            elif page is not None:
                if line.startswith((b'"printed":', b'"wikitext":')):
                    page.update(json.loads(b"{" + line.removesuffix(b",") + b"}"))
                elif line in (b"}", b"},"):
                    page = None
    require(
        len(matches) == 2
        and all(
            str(row.get("printed")) == str(pdf - 30) and type(row.get("wikitext")) is str
            for pdf, row in matches.items()
        ),
        "AT 物理页或印页不符",
    )
    return sha.hexdigest(), {pdf: page["wikitext"].splitlines() for pdf, page in matches.items()}


def _reference(root: str | Path) -> tuple[dict, list[str], dict, dict[int, str], str]:
    paragraphs, glossary = _book(checked_file(root, BOOK / "book.json"))
    ledger = _read(root, BOOK / "book-合并台账.json")["accepted_tasks"]
    records = [v for v in ledger.values() if v.get("section_id") == "resp-4"]
    hashes = {record["result_section_sha256"] for record in records}
    # An earlier version of paragraph 81 was replaced. Its pre-fix hash cannot
    # be reconstructed from today's manuscript and is not an acceptance target.
    prefixes = []
    for end in (42, 83, 104):
        code = digest(paragraphs[:end]) if len(paragraphs) >= end else None
        prefixes.append(
            {"through": end, "digest": code, "matched": code is not None and code in hashes}
        )
    at_hash, lines = _at(checked_file(root, AT))
    latin = {}
    for n, spans in SLICES.items():
        parts = []
        for pdf, start, end in spans:
            require(len(lines[pdf]) >= end, "对照底本行数不足")
            parts.extend(lines[pdf][start - 1 : end])
        latin[n] = " ".join(" ".join(parts).split())
        require(latin[n], "原文切片为空")
    aux = checked_file(root, AUX).read_text(encoding="utf-8-sig").splitlines()
    require(len(aux) >= 13 and all(aux[n].strip() for n in range(5, 13)), "D054 辅助行缺失")
    pages = _read(root, BLAEU)["query"]["pages"]
    matches = [p for p in pages if p["title"].endswith("/135")]
    require(len(matches) == 1, "1685 年本第 135 页定位异常")
    blaeu = matches[0]["revisions"][0]["slots"]["main"]["content"]
    baseline = {
        "section": "resp-4",
        "section_count": len(paragraphs),
        "section_hash": digest(paragraphs),
        "ledger_records": len(records),
        "ledger_prefixes": prefixes,
        "ledger_matches": len(paragraphs) == 104 and all(p["matched"] for p in prefixes),
        "reference_hash": digest(paragraphs[83:87]),
        "d054_lines_6_12_hash": digest(aux[5:12]),
        "at_file_hash": at_hash,
        "blaeu_page_hash": digest(blaeu),
        "source_hashes": {n: digest(latin[n]) for n in SLICES},
    }
    return baseline, paragraphs, glossary, latin, blaeu


def baseline(root: str | Path) -> dict:
    """No reference text, target terms, conclusions or answers in the preflight report."""
    return {"range": [84, 87], "baseline": _reference(root)[0], "limitations": LIMITS}


def _fragment(text: str) -> tuple[str, list[dict], list[str], int]:
    require(
        isinstance(text, str) and text.strip() and "<!" not in text and "<?" not in text,
        "段落必须是非空书稿片段",
    )
    try:
        root = ET.fromstring("<paragraph>" + text + "</paragraph>")
    except ET.ParseError as error:
        raise ValueError("书稿标记不闭合") from error
    body = []
    markers = []
    notes = []
    emphasis = 0

    def walk(node, depth=0, in_note=False, italic=False):
        nonlocal emphasis
        require(depth < 16, "书稿标记嵌套过深")
        if not in_note:
            body.append(node.text or "")
        for el in node:
            if el.tag == "fn":
                require(
                    not in_note and set(el.attrib) == {"n"} and el.get("n").strip(), "注释标识无效"
                )
                notes.append("".join(el.itertext()))
                walk(el, depth + 1, True, italic)
            elif el.tag == "m":
                require(
                    not in_note
                    and not len(el)
                    and not el.text
                    and set(el.attrib) == {"pdf", "print"}
                    and all(re.fullmatch("[1-9][0-9]{0,5}", v) for v in el.attrib.values()),
                    "页标无效",
                )
                markers.append(
                    {
                        "pdf": int(el.get("pdf")),
                        "print": int(el.get("print")),
                        "italic": italic,
                        "offset": sum(map(len, body)),
                    }
                )
            elif el.tag == "i":
                require(not el.attrib, "强调标记含未知属性")
                emphasis += 1
                walk(el, depth + 1, in_note, True)
            elif el.tag == "br":
                require(not el.attrib and not len(el) and not el.text, "分行标记无效")
                if not in_note:
                    body.append("\n")
            else:
                raise ValueError("未知书稿标记")
            if not in_note:
                body.append(el.tail or "")

    walk(root)
    plain = "".join(body)
    require(plain.strip(), "段落正文为空")
    return plain, markers, notes, emphasis


def _terms(glossary, reference, candidate):
    # Only short Chinese glossary headwords, no definitions, notes or source prose.
    labels = {
        word.strip()
        for value in glossary.values()
        if isinstance(value, str)
        for word in re.split("[／/]", re.split("[（(；，]", value, maxsplit=1)[0])
        if re.fullmatch("[\u3400-\u9fff]{2,12}", word.strip())
    }
    a = {word for word in labels if word in reference}
    b = {word for word in labels if word in candidate}
    return {
        "reference_only": sorted(a - b),
        "candidate_only": sorted(b - a),
        "shared": sorted(a & b),
    }


def _compare_row(row, ref, glossary, latin, blaeu):
    n = row["paragraph"]
    require(
        set(row) == {"paragraph", "latin", "translation", "note", "issue"}
        and all(type(row[k]) is str for k in ("latin", "translation", "note", "issue"))
        and re.search("[\u3400-\u9fff]", row["note"]),
        "候选段落字段或校记无效",
    )
    candidate = row["translation"]
    a, am, an, ai = _fragment(ref)
    b, bm, bn, bi = _fragment(candidate)
    issue = {
        "flagged": bool(row["issue"].strip()),
        "note_hash": digest(row["note"]),
        "issue_hash": digest(row["issue"]),
    }
    if n == 87:
        issue.update(
            ocr_unclear=bool(re.search(r"num[ée]ro\s*\^", latin, re.I)),
            blaeu_number_5=bool(re.search(r"numero\s+5\b", blaeu, re.I)),
            formal_correction=any("核正" in x and "1685" in x and "5" in x for x in an),
            candidate_number_5=bool(re.search(r"第五条|第\s*5\s*条|numero\s*5", b, re.I)),
            candidate_flags_number=bool(re.search(r"编号|条号|数字|序号|\^", row["issue"])),
        )

    def order(markers):
        return [(m["pdf"], m["print"]) for m in markers]

    return {
        "paragraph": n,
        "d054_lines": AUX_LINES[n],
        "source_spans": SLICES[n],
        "latin_match": 5 <= len(row["latin"].strip()) <= 45 and row["latin"] in latin,
        "reference_hash": digest(ref),
        "candidate_hash": digest(candidate),
        "exact": ref == candidate,
        "body_exact": a == b,
        "similarity": round(SequenceMatcher(None, a, b, autojunk=False).ratio(), 4),
        "markers": {
            "reference": am,
            "candidate": bm,
            "same_order": order(am) == order(bm),
            "same_positions": am == bm,
        },
        "emphasis_counts": [ai, bi],
        "footnote_counts": [len(an), len(bn)],
        "notes_equal": an == bn,
        "terms": _terms(glossary, a, b),
        "issue": issue,
    }


def compare(root: str | Path, rows: list[dict]) -> dict:
    """Compare an independent candidate with the frozen reference. No write or acceptance."""
    require(
        type(rows) is list
        and all(type(row) is dict and type(row.get("paragraph")) is int for row in rows),
        "需要独立的候选段落数组",
    )
    numbers = [row["paragraph"] for row in rows]
    require(numbers in ([84, 85], [86, 87], [84, 85, 86, 87]), "只接受连续且未重复的两段或四段")
    info, pars, terms, latin, blaeu = _reference(root)
    compared = [
        _compare_row(row, pars[n - 1], terms, latin[n], blaeu) for n, row in zip(numbers, rows)
    ]
    summary = {
        "count": len(compared),
        "latin_matches": sum(r["latin_match"] for r in compared),
        "exact": sum(r["exact"] for r in compared),
        "body_exact": sum(r["body_exact"] for r in compared),
        "marker_order": all(r["markers"]["same_order"] for r in compared),
        "issues": [r["paragraph"] for r in compared if r["issue"]["flagged"]],
    }
    return {
        "range": [numbers[0], numbers[-1]],
        "baseline": info,
        "rows": compared,
        "summary": summary,
        "next": NEXT[numbers[-1]],
        "limitations": LIMITS,
    }
