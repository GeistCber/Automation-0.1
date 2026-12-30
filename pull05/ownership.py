"""Per-workspace exclusion and append-only accepted results, separate from the drafts."""

import json

from kernel03.graph import digest, encode, require
from pull05.plan import sequence_pin


def _tables(b):
    # Broker.transaction owns both databases. executescript would commit mid-transition.
    b.sql.execute(
        "CREATE TABLE IF NOT EXISTS stops.owners("
        "scope TEXT PRIMARY KEY, event TEXT NOT NULL, generation INTEGER NOT NULL)"
    )
    b.sql.execute(
        "CREATE TABLE IF NOT EXISTS stops.legacy_work(scope TEXT NOT NULL, event TEXT PRIMARY KEY)"
    )
    b.sql.execute(
        "CREATE TABLE IF NOT EXISTS stops.accepted("
        "scope TEXT PRIMARY KEY, event TEXT UNIQUE NOT NULL, candidate TEXT NOT NULL)"
    )
    b.sql.execute(
        "CREATE TABLE IF NOT EXISTS stops.results("
        "scope TEXT PRIMARY KEY, event TEXT UNIQUE NOT NULL, candidate TEXT NOT NULL,"
        "receipt TEXT UNIQUE NOT NULL, body TEXT NOT NULL)"
    )


def unavailable(b):
    with b.transaction():
        _tables(b)
        checks = ("accepted", "owners") + (("legacy_work",) if b.seed.get("definition05") else ())
        return any(
            b.sql.execute("SELECT 1 FROM stops." + table + " WHERE scope=?", (b.scope,)).fetchone()
            for table in checks
        )


def reserve(b, m):
    """Called in the same write transaction as the claim. No expiring lease takeover."""
    _tables(b)
    require(
        not b.sql.execute("SELECT 1 FROM stops.accepted WHERE scope=?", (b.scope,)).fetchone(),
        "该批次已有批准回执，先核对成果",
    )
    if not b.seed.get("definition05"):
        require(
            not b.sql.execute("SELECT 1 FROM stops.owners WHERE scope=?", (b.scope,)).fetchone(),
            "同一范围已有在途工作单，须先对账",
        )
        b.sql.execute("INSERT OR IGNORE INTO stops.legacy_work VALUES(?,?)", (b.scope, m["event"]))
        return
    require(
        not b.sql.execute("SELECT 1 FROM stops.legacy_work WHERE scope=?", (b.scope,)).fetchone(),
        "同一范围已有旧版在途工作单，须先对账",
    )
    require(
        b.sql.execute(
            "INSERT OR IGNORE INTO stops.owners VALUES(?,?,?)",
            (b.scope, m["event"], m["generation"]),
        ).rowcount
        == 1,
        "同一范围已有在途工作单，须先对账",
    )


def release(b, m, *, merging=False):
    _tables(b)
    if m["phase"] == "paused" and m.get("held") == "submitted":
        return  # Only the already stored candidate may continue.
    b.sql.execute("DELETE FROM stops.legacy_work WHERE event=?", (m["event"],))
    if (
        (merging or b.seed.get("definition05"))
        and m["phase"] == "closed"
        and b.rt.state()["facts"].get("decision") == "approve"
    ):
        b.sql.execute(
            "INSERT OR IGNORE INTO stops.accepted VALUES(?,?,?)",
            (b.scope, m["event"], m["candidate"]),
        )
        require(
            b.sql.execute(
                "SELECT event,candidate FROM stops.accepted WHERE scope=?", (b.scope,)
            ).fetchone()
            == (m["event"], m["candidate"]),
            "已有其他批准回执",
        )
    b.sql.execute(
        "DELETE FROM stops.owners WHERE scope=? AND event=? AND generation=?",
        (b.scope, m["event"], m["generation"]),
    )


def merge(b, candidate):
    """Operator-only copy ledger. No path is accepted; never edits a user's source file."""
    b.audit()
    with b.transaction() as m:
        _tables(b)
        s = b.rt.state()
        facts = s["facts"]
        require(
            m["phase"] == "closed"
            and s["mode"] == "closed"
            and not b.blocked()
            and facts.get("actor") == "operator"
            and facts.get("decision") == "approve"
            and candidate
            == m.get("candidate")
            == facts.get("reviewed_hash")
            == digest(m.get("answer")),
            "必须是该候选的明确批准，且范围未冻结",
        )
        b.check_material()
        body = encode(m["answer"])
        receipt = digest([b.scope, m["event"], candidate, s["rev"]])
        row = b.sql.execute(
            "SELECT event,candidate,receipt,body FROM stops.results WHERE scope=?", (b.scope,)
        ).fetchone()
        if row:
            require(
                row == (m["event"], candidate, receipt, body) and m.get("merged") == receipt,
                "合入回执冲突，须对账",
            )
            if b.output:
                b.output.check_written(b, m, receipt)
            return {"status": "duplicate", "receipt": receipt}
        require("merged" not in m, "已有回执但成果缺失，须对账")
        if b.seed.get("definition05", {}).get("native"):
            b.check_schedule(m)
            require(
                any(
                    kind == "native_receipt_verified"
                    for (kind,) in b.sql.execute("SELECT kind FROM delivery")
                ),
                "原窗证据尚未验收",
            )
        for table in ("owners", "legacy_work"):
            require(
                not b.sql.execute(
                    "SELECT 1 FROM stops." + table + " WHERE scope=? AND event<>?",
                    (b.scope, m["event"]),
                ).fetchone(),
                "另有活动工作单",
            )
        release(b, m, merging=True)
        b.sql.execute(
            "INSERT INTO stops.results VALUES(?,?,?,?,?)",
            (b.scope, m["event"], candidate, receipt, body),
        )
        if b.output:
            b.output.write(b, m, receipt)
        m["merged"] = receipt
        b.log("merged", candidate=candidate, receipt=receipt)
        return {"status": "merged", "receipt": receipt}


def result(b):
    m = b.meta()
    require(m.get("merged"), "尚无合入成果")
    row = b.sql.execute(
        "SELECT receipt,body,candidate FROM stops.results WHERE scope=? AND event=?",
        (b.scope, m["event"]),
    ).fetchone()
    require(
        row and row[0] == m["merged"] and digest(json.loads(row[1])) == m["candidate"],
        "成果与回执不一致",
    )
    if sequence_pin(b.seed.get("definition05", {})):
        # finish can run in a new process without replaying merge's duplicate check.
        state = b.rt.state()
        facts = state["facts"]
        require(
            m["phase"] == state["mode"] == "closed"
            and facts.get("decision") == "approve"
            and facts.get("actor") == "operator"
            and row[2] == m["candidate"] == facts.get("reviewed_hash")
            and row[0] == digest([b.scope, m["event"], row[2], state["rev"]]),
            "合入成果与批准回执不符，须对账",
        )
    if b.output:
        b.output.check_written(b, m, row[0])
    return {"receipt": row[0], "answer": json.loads(row[1])}
