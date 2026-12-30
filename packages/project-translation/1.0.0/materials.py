"""Prepare the exact reading order without executing a reader from the project."""

import json

from kernel03.graph import digest, require, valid


def _interval(bounds, limit):
    require(
        type(bounds) is list
        and len(bounds) == 2
        and all(type(n) is int and n > 0 for n in bounds)
        and 0 <= bounds[1] - bounds[0] < limit,
        "范围或批量不符",
    )
    return range(bounds[0], bounds[1] + 1)


def _print(items):
    # Preserve the original reader's UTF-8 Windows stdout, including its final newline.
    return ("\n".join(items) + "\n").replace("\n", "\r\n").encode("utf-8")


def _lines(body):
    return [f"{n}|{s}" for n, s in enumerate(body.splitlines(), 1)]


def _pages(blobs, task, config, io):
    primary = _interval(task["pages"], config["max_pages"])
    compare = _interval(task["parallel_pages"], config["max_pages"])
    pages = [p for p in io.parse(blobs["source"])["pages"] if p["pdf"] in primary]
    require(
        [p["pdf"] for p in pages] == list(primary)
        and all(type(p["pdf"]) is int and str(p["printed"]).strip() for p in pages),
        "底本分页不全或乱序",
    )
    siblings = {}
    for item in io.parse(blobs["parallel"])["query"]["pages"]:
        page = int(item["title"].rsplit("/", 1)[-1])
        if page in compare:
            require(page not in siblings, "旁证页重复")
            siblings[page] = item["revisions"][0]["slots"]["main"]["content"]
    require(sorted(siblings) == list(compare), "旁证分页不全")
    return pages, [f"{n} {siblings[n]}" for n in compare]


def _groups(blobs, context, pages, parallel, config):
    def text(role):
        return blobs[role].decode("utf-8-sig")

    yield "rules", _print(text(k) for k in config["rules"])
    preface = [text(k) for k in config["context"]]
    yield "context", _print([*preface, json.dumps(context, ensure_ascii=False, indent=1)])
    for i in range(0, len(pages), 5):
        lines = []
        for page in pages[i : i + 5]:
            lines.append(f"PDF {page['pdf']} AT {page['printed']}")
            lines.extend(_lines(page["wikitext"]))
        yield f"primary-{i // 5 + 1}", _print(lines)
    yield "auxiliary", _print(_lines(text("aux")))
    for i in range(0, len(parallel), 3):
        yield f"parallel-{i // 3 + 1}", _print(parallel[i : i + 3])


def assemble(home, scope, config, io):
    task, blobs, size = io.inputs(home, scope, config)
    section = task["section"]
    require(valid(section), "章节标识无效")
    start, end = task["first"], task["last"]
    _interval([start, end], config["max_paragraphs"])
    name = f"{section}.P{start}-{end}"
    require(name == scope["batch"], "计划与材料段号不符")
    book = io.parse(blobs["book"])
    prior = [s["paragraphs"] for s in book["outline"] if s["id"] == section]
    require(
        len(prior) == 1
        and type(prior[0]) is list
        and len(prior[0]) == start - 1
        and all(type(p) is str and p.strip() for p in prior[0]),
        "书稿断点与授权范围不连续",
    )
    pages, parallel = _pages(blobs, task, config, io)
    cursor = book["cursor"]
    require(
        cursor["section"] == section
        and str(cursor["pdf"]) == str(pages[0]["pdf"])
        and str(cursor["printed"]) == str(pages[0]["printed"]),
        "底本起页与游标不符",
    )
    terms = task["terms"]
    require(
        type(book["glossary"]) is dict
        and type(terms) is list
        and all(type(k) is str and k in book["glossary"] for k in terms)
        and len(terms) == len(set(terms)),
        "指定术语缺失或重复",
    )
    context = dict(
        source=book["source"],
        cursor=cursor,
        previous=prior[0][-config["previous"] :],
        glossary=book["glossary"],
    )
    parts = dict(_groups(blobs, context, pages, parallel, config))
    total = sum(map(len, parts.values()))
    require(total <= config["reading_bytes"], "完整阅读材料超限")
    issues = task["issues"]
    require(
        type(issues) is list
        and all(
            type(q) is dict
            and set(q) == {"file", "line", "note"}
            and valid(q["file"])
            and type(q["line"]) is int
            and 0 < q["line"] <= len(blobs["aux"].decode("utf-8-sig").splitlines())
            and type(q["note"]) is str
            and q["note"].strip()
            for q in issues
        ),
        "交接疑点字段有误",
    )
    snapshot = dict(
        batch=dict(id=name, section=section, first=start, last=end),
        manifest=scope["sha256"],
        prefix=digest(prior[0]),
        cursor=digest(cursor),
        glossary={k: book["glossary"][k] for k in terms},
        issues=issues,
        markers=[dict(pdf=str(p["pdf"]), print=str(p["printed"])) for p in pages[1:]],
        input_bytes=size,
        reading_bytes=total,
        attachments=[
            dict(file=path, bytes=len(raw), sha256=io.fingerprint(raw))
            for path, raw in [
                ("work.md", blobs["brief"]),
                *(("reading/" + k + ".txt", v) for k, v in parts.items()),
            ]
        ],
    )
    return snapshot, parts
