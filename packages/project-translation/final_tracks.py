"""Independent auxiliary and collation deliverables against a frozen approved edition."""

from collections import defaultdict
import re
from xml.etree import ElementTree

from jobs.edition.preview_files import Evidence, private_root
from kernel03.graph import digest, require


def _text(value):
    return type(value) is str and value.strip()


def scope(volume, proof, line):
    require(line in ("auxiliary", "collation"), "业务线未授权")
    selection = volume.charter["tracks"][line]
    start, end = selection["first"] - 1, selection["last"]
    items = proof["index"][start:end]
    basis = dict(
        line=line,
        project=volume.pin,
        charter=proof["charter"],
        book=proof["book"],
        rules=selection["rules"],
        first=start + 1,
        last=end,
        next=volume.rows[end]["anchor"] if end < len(volume.rows) else "",
        evidence=[
            dict(
                anchor=u["anchor"],
                section=u["section"],
                number=u["number"],
                pages=u["pages"],
                source=digest(u["text"]),
                translation=u["translation_sha256"],
                receipt=u["receipt"],
            )
            for u in items
        ],
    )
    return basis, items


def _aux(row, item):
    require(
        set(row) == {"anchor", "translation", "questions"}
        and _text(row["translation"])
        and not re.search(r"<!|<\?|xmlns", row["translation"]),
        "辅助稿不完整或含外部标记",
    )
    try:
        body = ElementTree.fromstring("<p>" + row["translation"] + "</p>")
    except ElementTree.ParseError as exc:
        raise ValueError("辅助译文标记无效") from exc
    notes = list(body)
    require(
        all(
            n.tag == "fn" and set(n.attrib) == {"n"} and not len(n) and _text(n.text) for n in notes
        )
        and [n.get("n") for n in notes] == item["notes"]
        and re.search(r"[\u3400-\u9fff]", (body.text or "") + "".join(n.tail or "" for n in notes)),
        "辅助正文或注释归属错误",
    )


def _collate(row, item):
    require(
        set(row)
        == {
            "anchor",
            "translation_sha256",
            "source_quote",
            "translation_quote",
            "variant",
            "citation",
            "concept",
            "questions",
        }
        and row["translation_sha256"] == item["translation_sha256"]
        and all(
            _text(row[k])
            for k in ("variant", "citation", "concept", "source_quote", "translation_quote")
        )
        and row["source_quote"] in item["text"]
        and row["translation_quote"] in item["translation"],
        "底本、译稿版本、证据引文或核校结论不符",
    )


def _documents(volume, proof, line, packet):
    basis, items = scope(volume, proof, line)
    require(
        set(packet) == {"actor", "line", "target", "rows"}
        and packet["actor"] == volume.charter["roles"][line]
        and packet["line"] == line
        and packet["target"] == digest(basis)
        and type(packet["rows"]) is list
        and len(packet["rows"]) == len(items),
        "业务线、操作人、范围或版本不符",
    )
    records = defaultdict(list)
    by_section, by_page = defaultdict(list), defaultdict(list)
    unresolved = []
    for row, item, ref in zip(packet["rows"], items, basis["evidence"], strict=True):
        require(
            type(row) is dict
            and row.get("anchor") == item["anchor"]
            and type(row.get("questions")) is list,
            "独立稿件缺段、重段或错序",
        )
        for issue in row["questions"]:
            require(
                type(issue) is dict
                and set(issue) == {"question", "blocking"}
                and _text(issue["question"])
                and issue["blocking"] is False,
                "未决阻断项须先处理",
            )
            unresolved.append(dict(anchor=row["anchor"], **issue))
        if line == "auxiliary":
            _aux(row, item)
        else:
            _collate(row, item)
        seq = item["sequence"]
        key = f"batch-{seq:04d}.json" if line == "auxiliary" else "report.json"
        position = dict(file=key, row=len(records[key]) + 1, anchor=row["anchor"])
        by_section[item["section"]].append(position)
        for page in item["pages"]:
            by_page[str(page)].append(position)
        records[key].append(dict(evidence=ref, result=row))
    docs = {"submission.json": packet}
    for key, rows in records.items():
        docs[key] = dict(
            line=line,
            rules=basis["rules"],
            book=basis["book"],
            target=packet["target"],
            rows=rows,
        )
    if line == "auxiliary":
        docs["pages.json"] = dict(by_page)
        docs["chapters.json"] = dict(by_section)
    docs["index.json"] = dict(
        **basis,
        unresolved=unresolved,
        files={k: digest(v) for k, v in docs.items()},
    )
    docs["receipt.json"] = dict(
        line=line,
        actor=packet["actor"],
        target=packet["target"],
        index=digest(docs["index.json"]),
        line_complete=True,
        advances_formal=False,
    )
    return docs


def check(volume, proof, line):
    """Prove each line from its own submitted text and links. Never update the formal cursor."""
    require(line in ("auxiliary", "collation"), "未知业务线")
    e = Evidence(volume.root / line)
    docs = _documents(volume, proof, line, e.document("submission.json"))
    require({p.name for p in e.root.iterdir()} == set(docs), "独立业务线的必交件缺失或多余")
    for name, value in docs.items():
        e.read(name, digest(value))
    e.verify()
    return docs


def command(volume, proof, action, packet):
    line = packet["line"]
    basis, _ = scope(volume, proof, line)
    if action == "track":
        return dict(basis=basis, target=digest(basis))
    if action == "submit-line":
        docs = _documents(volume, proof, line, packet)
        folder = volume.root / line
        folder.mkdir(exist_ok=True)
        private_root(folder)
        if volume.adapter.exists(folder / "receipt.json"):
            require(check(volume, proof, line) == docs, "已收存另一版本")
        else:
            require({p.name for p in folder.iterdir()} <= set(docs), "有未核清文件")
            for name, value in docs.items():
                volume.adapter.save(folder, name, value)
    result = check(volume, proof, line)
    return dict(result["receipt.json"], through=basis["last"], next=basis["next"])
