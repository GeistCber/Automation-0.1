"""Post-submission review gate and append-only work-copy paragraphs. No book file writes."""

from jobs.edition.compare import compare
from kernel03.graph import digest, encode, require


def compare_candidate(b, m: dict) -> dict:
    """Bind textual comparison to the same candidate, original text and historical receipts."""
    require(m.get("candidate") and m["candidate"] == digest(m["answer"]), "未收存候选或候选变化")
    report = compare(b.home.parent / "reference", m["answer"]["rows"])
    base = report["baseline"]
    source = b.seed["fixed"]["source"]
    require(
        base["ledger_matches"]
        and report["summary"]["marker_order"]
        and report["summary"]["latin_matches"] == 2
        and all(
            base["source_hashes"][r["paragraph"]] == digest(r["latin"]) for r in source["rows"]
        ),
        "底本范围、引文、页标或正式台账待核",
    )
    return report


def compare_and_record(b) -> dict:
    """Record comparison evidence once and reject later changes to its inputs."""
    with b.transaction() as m:
        require(m["phase"] == "review" and not b.blocked(), "只可对照待审候选")
        report = compare_candidate(b, m)
        fingerprint = digest(report)
        if "comparison" in m:
            require(m["comparison"] == fingerprint, "参考稿或对照结果变化")
        else:
            m["comparison"] = fingerprint
            b.log(
                "compared",
                candidate=m["candidate"],
                comparison=fingerprint,
                reference=report["baseline"]["reference_hash"],
                summary=report["summary"],
            )
        return report


def gate(b, m: dict) -> dict:
    """Recheck the saved comparison before approval or merge."""
    report = compare_candidate(b, m)
    require(m.get("comparison") == digest(report), "须先完成当前候选的独立对照，且参考稿不得改变")
    return report


def write(b, m: dict, receipt: str) -> None:
    "Runs in the receipt transaction. Failure rolls the paragraph block and receipt back together."
    report = gate(b, m)
    instance = b.seed["base"]["instance"]
    sql = b.sql
    sql.execute("""CREATE TABLE IF NOT EXISTS stops.copy_paragraphs(
        instance TEXT,paragraph INTEGER,body TEXT,event TEXT,candidate TEXT,receipt TEXT,
        PRIMARY KEY(instance,paragraph))""")
    sql.execute(
        "CREATE TABLE IF NOT EXISTS stops.copy_cursor(\n"
        "        instance TEXT PRIMARY KEY,last INTEGER,next INTEGER,"
        "event TEXT,receipt TEXT,comparison TEXT)"
    )
    cursor = sql.execute(
        "SELECT last,next,event,receipt FROM stops.copy_cursor WHERE instance=?", (instance,)
    ).fetchone()
    parent = b.seed.get("predecessor")
    expected = (85, 86, parent["event"], parent["receipt"]) if parent else None
    require(cursor == expected, "副本游标不匹配，禁止跳段合入")
    if parent:
        from json import loads

        prior = sql.execute(
            "SELECT paragraph,body FROM stops.copy_paragraphs WHERE instance=? AND receipt=? "
            "ORDER BY paragraph",
            (instance, parent["receipt"]),
        ).fetchall()
        body = sql.execute(
            "SELECT body FROM stops.results WHERE event=?", (parent["event"],)
        ).fetchone()
        require(
            body
            and [(x["paragraph"], encode(x)) for x in loads(body[0])["rows"]] == prior
            and loads(prior[-1][1])["translation"] == parent["last_paragraph"],
            "前批译文被改动",
        )
    for row in m["answer"]["rows"]:
        sql.execute(
            "INSERT INTO stops.copy_paragraphs VALUES(?,?,?,?,?,?)",
            (instance, row["paragraph"], encode(row), m["event"], m["candidate"], receipt),
        )
    last = m["answer"]["rows"][-1]["paragraph"]
    require(report["next"]["paragraph"] == last + 1, "后续定位不匹配")
    sql.execute(
        "INSERT OR REPLACE INTO stops.copy_cursor VALUES(?,?,?,?,?,?)",
        (instance, last, last + 1, m["event"], receipt, m["comparison"]),
    )
    b.log("copy_cursor", last=last, next=report["next"], receipt=receipt)


def check_written(b, m: dict, receipt: str) -> None:
    """Confirm a repeated merge still points to the approved work-copy paragraphs."""
    rows = b.sql.execute(
        "SELECT paragraph,body FROM stops.copy_paragraphs WHERE instance=? AND event=? "
        "AND candidate=? AND receipt=? ORDER BY paragraph",
        (b.seed["base"]["instance"], m["event"], m["candidate"], receipt),
    ).fetchall()
    require(
        rows == [(r["paragraph"], encode(r)) for r in m["answer"]["rows"]],
        "副本译段与已批准成果不一致",
    )
