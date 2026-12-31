"""Frozen book contract, approved corrections and source-to-delivery evidence."""

from contextlib import closing
import re

from jobs.edition.preview_files import Evidence, parse
from kernel03.graph import digest, encode, require, valid
from kernel03.runtime import Runtime
from pull05 import publication


def text(value):
    return type(value) is str and value.strip() and all(c.isprintable() for c in value)


def contract(volume):
    """A distinct root freezes the book, line permissions and edition before any event."""
    p = volume.project
    c = Evidence(volume.root).document("charter.json")
    require(
        set(c) == {"project", "version", "template", "bibliography", "terms", "tracks", "roles"}
        and c["project"] == volume.pin
        and type(c["version"]) is int
        and c["version"] == 1
        and c["template"] == "annotated-zh/1"
        and p["through"] == len(volume.rows)
        and type(c["terms"]) is dict
        and set(c["terms"]) == set(p["glossary"])
        and all(text(v) for v in c["terms"].values())
        and type(c["roles"]) is dict
        and set(c["roles"]) == {"auxiliary", "collation", "archivist", "owner"}
        and all(valid(v) for v in c["roles"].values())
        and len(set(c["roles"].values())) == 4
        and type(c["tracks"]) is dict
        and set(c["tracks"]) == {"auxiliary", "collation"}
        and type(c["bibliography"]) is list,
        "整卷须冻结底本全范围、模板、术语依据、各线范围及独立权限",
    )
    for line in c["tracks"].values():
        require(
            type(line) is dict
            and set(line) == {"first", "last", "rules"}
            and type(line["first"]) is type(line["last"]) is int
            and 1 <= line["first"] <= line["last"] <= len(volume.rows)
            and valid(line["rules"]),
            "独立业务线的范围或规则版本无效",
        )
    seen = set()
    positions = {(r["section"], r["number"]) for r in volume.rows}
    for ref in c["bibliography"]:
        require(
            type(ref) is dict
            and set(ref) == {"id", "title", "section", "number"}
            and valid(ref["id"])
            and text(ref["title"])
            and ref["id"] not in seen
            and type(ref["number"]) is int
            and (ref["section"], ref["number"]) in positions,
            "书目编号、文字或引用位置无效",
        )
        seen.add(ref["id"])
    require(Evidence(volume.root).read("charter.json") == encode(c).encode(), "结案契约编码不符")
    return c


def _returned(source, old, current, queue):
    event, candidate = old["event"], old["candidate"]
    name = f"native05-{event}.sqlite3"
    with source.database(name), closing(Runtime(source.path(name), readonly=True)) as rt:
        meta, state, seed = publication.inspect_order(rt, event)
        row = queue.execute(
            "SELECT request,child,w.attempt,w.state,w.payload FROM decisions d "
            "JOIN wake_events w USING(event) WHERE d.event=?",
            (event,),
        ).fetchone()
        require(row, "缺原退修调度决定")
        decision = parse(row[0])
        payload = parse(row[4])["data"]
        require(
            decision["outcome"] == "stop"
            and decision["evidence"] == "rejected " + candidate
            and not row[1]
            and decision["attempt"] == row[2] == meta["schedule_attempt"]
            and row[3] == "delivered"
            and seed["package05"] == payload["package05"] == current["package05"]
            and payload["plan"] == digest(current["definition05"])
            and payload["thread"] == meta["thread"]
            and payload["host"] == meta["host"]
            and state["facts"]["reviewed_hash"] == candidate
            and state["facts"]["actor"] == "operator"
            and old["review"]["target"] == meta["comparison"],
            "退修稿的调度、身份或审校依据不符",
        )
        for kind, value in (
            ("verified", dict(candidate=candidate)),
            ("native_receipt_verified", dict(candidate=candidate, turn=meta["turn"])),
        ):
            require(
                rt.db.execute("SELECT detail FROM delivery WHERE kind=?", (kind,)).fetchall()
                == [(encode(value),)],
                "退修稿缺少唯一核验记录",
            )
    return dict(event=event, candidate=candidate, review=old["review"], decision=digest(decision))


def _record(home, certificate):
    source = Evidence(home)
    event = certificate["event"]
    name = f"native05-{event}.sqlite3"
    with source.database(name), closing(Runtime(source.path(name), readonly=True)) as rt:
        m, _, seed = publication.inspect_order(rt, event)
        src = seed["fixed"]["source"]
        file = m["answer"]["rows"][0]
        candidate = source.document(src["candidate"], file["sha256"])
        require(
            m["candidate"] == certificate["candidate"]
            and m["merged"] == certificate["receipt"]
            and not m["formal_review"]["blockers"]
            and m["formal_review"]["verdict"] == "pass",
            "批准修订与交付记录不符",
        )
        changes = []
        with source.database("scheduler05.sqlite3") as queue:
            returns = [_returned(source, old, seed, queue) for old in src["history"]]
            require(
                not queue.execute("SELECT 1 FROM slots").fetchone()
                and queue.execute("SELECT count(*) FROM decisions").fetchone()
                == (len(returns) + 1,),
                "尚有占用或调度决定与稿次数不符",
            )
        with source.database("stops05.sqlite3") as ledger:
            require(
                ledger.execute(
                    "SELECT (SELECT count(*) FROM accepted), (SELECT count(*) FROM results),"
                    "(SELECT count(*) FROM formal_editions)"
                ).fetchone()
                == (1, 1, 1),
                "合入证据缺失或多余",
            )
        for previous in src["history"]:
            old = previous["attachment"]
            prior = source.document(old["file"], old["sha256"])
            for unit, before, after in zip(
                src["selection"], prior["paragraphs"], candidate["paragraphs"], strict=True
            ):
                if before != after:
                    changes.append(
                        dict(
                            anchor=unit["anchor"],
                            prior_event=previous["event"],
                            before_sha256=digest(before),
                            approved=after,
                            required=previous["review"]["blockers"],
                            approved_event=event,
                            candidate=certificate["candidate"],
                            receipt=certificate["receipt"],
                        )
                    )
        return dict(
            corrections=changes,
            returns=returns,
            review=m["formal_review"],
            notes=candidate["notes"],
            candidates={
                f["file"]: f["sha256"] for f in [*(h["attachment"] for h in src["history"]), file]
            },
            answer=file["sha256"],
            bind=digest(seed["definition05"]),
            package=seed["package05"]["digest"],
            flow=rt.state()["flow"],
        )


def approved_memory(volume):
    """Never feed rejected paragraphs back as approved context."""
    revisions = []
    for item in volume.history:
        home = volume.root / f"batch-{item['sequence']:04d}"
        revisions.extend(_record(home, item)["corrections"])
    return dict(
        glossary=volume.project["glossary"],
        rationale=volume.charter["terms"],
        corrections=revisions,
    )


def complete(volume):
    """Run after the package's full replay. No shortcuts via an earlier close receipt."""
    rows = volume.rows
    require(
        volume.history
        and not volume.block
        and not volume.pending
        and volume.offset == len(rows) == len(volume.texts())
        and volume.book["cursor"]["last"] == rows[-1]["anchor"]
        and not volume.book["cursor"]["next"]
        and volume.proposal() is None,
        "仍有待审、章界疑点或交付缺口，禁止整卷验收",
    )
    expected = set()
    entries = volume.ledger["accepted_tasks"]
    require(
        len(entries) == len(volume.history)
        and set(entries) == {r["receipt"] for r in volume.history}
        and len({r["event"] for r in volume.history}) == len(entries),
        "重复合入或台账缺失",
    )
    proofs, index = [], []
    for step in volume.history:
        prefix = f"batch-{step['sequence']:04d}"
        source = Evidence(volume.root / prefix)
        batch = source.document("batch.json", step["batch"])
        audit = _record(source.root, step)
        expected.update(
            prefix + suffix
            for suffix in (
                "",
                ".accepted.json",
                ".reserved.json",
                ".ready.json",
            )
        )
        expected.update(f"{prefix}.event-{i + 1}.json" for i in range(len(audit["candidates"])))
        if "boundary" in step:
            expected.add(prefix + ".boundary.json")
        require(
            {f.name for f in source.root.glob("candidate*.json")} == set(audit["candidates"]),
            "存在未审稿或缺少原稿",
        )
        end = source.document("checkpoint.json")
        require(
            batch["charter"] == digest(volume.charter)
            and audit["package"] == volume.adapter.pin
            and end["receipt"] == step["receipt"]
            and end["book"] == step["book"]
            and end["event"] == step["event"],
            "工作单、契约和交付版本不符",
        )
        if "boundary" in step:
            audit["boundary"] = Evidence(volume.root).document(
                prefix + ".boundary.json", step["boundary"]
            )
        proofs.append(dict(seal=step, evidence=audit, products=end["products"]))
        for unit in batch["selection"]:
            require(len(index) < len(rows) and unit == rows[len(index)], "漏段、重段或段序变化")
            index.append(
                dict(
                    **unit,
                    receipt=step["receipt"],
                    candidate=step["candidate"],
                    event=step["event"],
                    sequence=step["sequence"],
                )
            )
    require(
        expected == {path.name for path in volume.root.glob("batch-*")},
        "存在额外批次、未审记录或不明后继",
    )
    require(len(index) == len(rows), "首末覆盖不完整")
    for item, translation in zip(index, volume.texts(), strict=True):
        require(
            re.findall(r'<fn n="([^"]+)">', translation) == item["notes"],
            "译注与原文章内注号不符",
        )
        item.update(translation=translation, translation_sha256=digest(translation))
    return dict(
        project=volume.pin,
        charter=digest(volume.charter),
        release=volume.adapter.pin,
        book=digest(volume.book),
        first=rows[0]["anchor"],
        last=rows[-1]["anchor"],
        ledger=digest(volume.ledger),
        index=index,
        memory=approved_memory(volume),
        batches=proofs,
    )
