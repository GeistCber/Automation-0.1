"""Rehearse approved copy receipts at the historical relative path in a disposable mirror."""

import argparse
from contextlib import closing
from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path
import re
import shutil
import tempfile

from jobs.edition import adapter, compare
from kernel03.graph import digest, load, require
from pull05 import ownership
from pull05.broker import Broker, dbpath


BOOK = compare.BOOK / "book.json"
TARGET = Path("哲学著作首版中译") / BOOK
PATHS = {"book": BOOK, "source": compare.AT, "D054": compare.AUX}


@dataclass
class _Batch:
    entry: dict
    rows: list
    parent: dict | None
    instance: str
    prefix: str


def _stage(source, mirror, name):
    """Only fixed inputs from a quiescent copy. Never open a supplied database for writing."""
    path = compare.checked_file(source, name)
    if path.suffix == ".sqlite3":
        require(
            not any(Path(str(path) + suffix).exists() for suffix in ("-wal", "-journal", "-shm")),
            "需要已关闭且完成检查点的离线副本",
        )
    target = mirror / name
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(path, target)


def _section(book):
    sections = [item for item in book["outline"] if item["id"] == "resp-4"]
    require(len(sections) == 1, "第四组答辩定位不唯一")
    paragraphs = sections[0]["paragraphs"]
    require(type(paragraphs) is list and all(type(p) is str for p in paragraphs), "译段格式异常")
    return paragraphs


def _extend(raw, through, additions):
    """Splice at one verified array boundary, leaving BOM, spelling and whitespace intact."""
    book = json.loads(raw, object_pairs_hook=compare.unique_fields)
    paragraphs = _section(book)
    require(len(paragraphs) == through, "副本译段位置已变")
    text = raw.decode("utf-8")
    locations = []
    for match in re.finditer(r'(?m)^[ \t]*"paragraphs"[ \t]*:[ \t]*(\[)(\r?\n[ \t]+)', text):
        value, end = json.JSONDecoder().raw_decode(text, match.start(1))
        if value == paragraphs:
            locations.append((len(text[: end - 1].rstrip()), match[2]))
    require(len(locations) == 1, "无法唯一定位原译段字节边界")
    at, indent = locations[0]
    delta = "".join("," + indent + json.dumps(s, ensure_ascii=False) for s in additions)
    projected = (text[:at] + delta + text[at:]).encode("utf-8")
    paragraphs.extend(additions)
    require(json.loads(projected, object_pairs_hook=compare.unique_fields) == book, "增量越界")
    return projected, digest(paragraphs)


def _approved(source, home, event, candidate, *, latest):
    _stage(source, home, dbpath(source, event).name)
    with closing(Broker(home, event)) as b:
        b.sql.execute("PRAGMA query_only=ON")
        b.audit()
        b.sql.execute("BEGIN")
        m = b.meta()
        state = b.rt.state()
        facts = state["facts"]
        require(
            b.business == "edition"
            and m["phase"] == state["mode"] == "closed"
            and not b.blocked()
            and facts.get("actor") == "operator"
            and facts.get("decision") == "approve"
            and candidate == m.get("candidate") == facts.get("reviewed_hash")
            and m.get("merged") == digest([b.scope, event, candidate, state["rev"]]),
            "只可演练明确批准且已合入的当前候选",
        )
        result = ownership.result(b)
        report = b.output.gate(b, m)
        instance = b.seed["base"]["instance"]
        rows = result["answer"]["rows"]
        last = rows[-1]["paragraph"]
        receipt = result["receipt"]
        require(
            b.sql.execute(
                "SELECT 1 FROM stops.results WHERE scope=? AND event=? AND candidate=?",
                (b.scope, event, candidate),
            ).fetchone(),
            "合入账候选摘要不符",
        )
        if latest:
            cursor = b.sql.execute(
                "SELECT last,next,event,receipt,comparison FROM stops.copy_cursor WHERE instance=?",
                (instance,),
            ).fetchone()
            require(cursor == (last, last + 1, event, receipt, m["comparison"]), "已非当前副本游标")
            count = b.sql.execute(
                "SELECT COUNT(*) FROM stops.copy_paragraphs WHERE instance=?", (instance,)
            ).fetchone()[0]
            require(count == last - 83, "成果数量与副本游标不符")
        step = dict(
            event=event,
            candidate=candidate,
            receipt=receipt,
            comparison=m["comparison"],
            through=last,
            unresolved=facts["proof"]["unresolved"],
        )
        prefix = next(p for p in report["baseline"]["ledger_prefixes"] if p["through"] == 83)
        return _Batch(step, rows, b.seed.get("predecessor"), instance, prefix["digest"])


def rehearse(home, event, candidate):
    """No destination option. No new approval, receipt, task or official cursor is created."""
    home = Path(home).absolute()
    temp = Path(tempfile.gettempdir()).resolve()
    require(home.resolve() == home and temp in home.parent.parents, "仅支持独立临时实验副本")
    snapshot = load(adapter.CHECKPOINT)
    require(
        all(snapshot["refs"][k] == path.as_posix() for k, path in PATHS.items()),
        "须保留原项目相对目录",
    )
    # Broker startup can initialize tables or place a package hold. Audit a private copy.
    with tempfile.TemporaryDirectory() as folder:
        mirror = Path(folder).resolve() / "work"
        for name in ("stops05", "scheduler05", "checkpoint-02", "prior-04"):
            _stage(home, mirror, name + ".sqlite3")
        for relative in PATHS.values():
            _stage(home, mirror, Path("哲学著作首版中译") / relative)
        ledger = compare.BOOK / "book-合并台账.json"
        for relative in (*PATHS.values(), ledger, compare.BLAEU):
            _stage(home.parent, mirror.parent, Path("reference") / relative)
        latest = _approved(home, mirror, event, candidate, latest=True)
        batches = [latest]
        if parent := latest.parent:
            first = _approved(home, mirror, parent["event"], parent["candidate"], latest=False)
            require(
                not first.parent
                and first.entry["receipt"] == parent["receipt"]
                and first.rows[-1]["translation"] == parent["last_paragraph"],
                "首批合入回执或末段不符",
            )
            batches.insert(0, first)
        return _project(mirror, batches, snapshot)


def _project(mirror, batches, snapshot):
    target = mirror / TARGET
    original = target.read_bytes()
    require(sha256(original).hexdigest() == snapshot["file_sha256"]["book"], "书稿字节变化")
    old = _section(json.loads(original, object_pairs_hook=compare.unique_fields))
    require(len(old) == 83, "仅支持 §83 冻结副本")
    raw = original
    latest = batches[-1]
    for index, batch in enumerate(batches):
        scope = adapter.SCOPES[index]
        require(
            latest.instance == batch.instance
            and digest(old) == batch.prefix
            and tuple(r["paragraph"] for r in batch.rows) == scope,
            "原稿前缀、实例或批次不符",
        )
        require(target.read_bytes() == raw, "镜像被修改")
        additions = [r["translation"] for r in batch.rows]
        raw, batch.entry["section_sha256"] = _extend(raw, scope[0] - 1, additions)
        stage = target.with_suffix(".tmp")
        stage.write_bytes(raw)
        require(stage.read_bytes() == raw, "镜像增量写入不完整")
        stage.replace(target)
        require(target.read_bytes() == raw, "镜像回读不符")
    through = latest.entry["through"]
    return {
        "mode": "temporary_rehearsal",
        "target": TARGET.as_posix(),
        "original_sha256": sha256(original).hexdigest(),
        "preview_sha256": sha256(raw).hexdigest(),
        "batches": [batch.entry for batch in batches],
        "copy_cursor": {"last": through, "next": through + 1},
        "formal_write": "blocked",
        "reason": "原末批为 §84–104。抽样未获整批修订授权，不改原稿、正式游标或台账，不编译。",
    }


def main(argv):
    parser = argparse.ArgumentParser(prog="automation inplace", description="临时副本原路径演练")
    for name in ("home", "event", "candidate"):
        parser.add_argument("--" + name, required=True)
    args = parser.parse_args(argv)
    return rehearse(args.home, args.event, args.candidate)
