"""Rebind one unissued root after a proven local construction failure. Never dispatch."""

from contextlib import closing, contextmanager
import json
from pathlib import Path
import sqlite3
import time

from automation.migration import _bind, _original
from jobs.registry import safe_home
from kernel03.graph import digest, encode, require
from pull05 import plan
from pull05.broker import dbpath
from pull05.scheduler import Scheduler, _body


@contextmanager
def _guard(path):
    """Prevent concurrent local delivery or plan edits. Write only to the scheduler."""
    require(
        path.is_file() and path.resolve() == path and path.stat().st_nlink == 1,
        "缺少独立的收件库或定义库",
    )
    with closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True)) as db:
        db.execute("BEGIN IMMEDIATE")
        yield db


def _no_traces(db, event, tables):
    existing = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    for table in tables:
        # Only the fixed table names below are accepted, never identifiers from a work order.
        if table in existing:
            require(
                not db.execute(f"SELECT 1 FROM {table} WHERE event=?", (event,)).fetchone(),
                "已有领取、停止或结果记录，须先对账",
            )


def _unissued(queue, inbox, event, from_plan):
    row = queue.get(event)
    p = row["payload"]
    attempts = queue.box.attempts(event)
    require(
        row["state"] == "uncertain"
        and row["hold"] == "wait"
        and row["parent"] is None
        and row["decision"] is None
        and row["trigger"] in ("external", "timer", "manual")
        and not row["key"].startswith("result/")
        and p.get("kind") == "pull"
        and p.get("plan") == from_plan
        and p.get("name") == row["scope"]
        and p.get("thread") == row["target"]
        and isinstance(p.get("package05"), dict)
        and set(p["package05"]) == {"id", "version", "digest", "policy"}
        and len(attempts) == 1
        and attempts[0]["attempt"] == row["attempt"]
        and attempts[0]["outcome"] is None
        and not queue.db.execute("SELECT 1 FROM decisions WHERE child=?", (event,)).fetchone()
        and queue.db.execute(
            "SELECT 1 FROM slots WHERE event=? AND scope=? AND target=? AND local=1",
            (event, row["scope"], row["target"]),
        ).fetchone(),
        "仅限原本地投递尝试中因材料预算等待的首批事件",
    )
    require(
        not inbox.execute(
            "SELECT 1 FROM wake_events WHERE event=? OR key=?", (event, "scheduled/" + event)
        ).fetchone()
        and not inbox.execute("SELECT 1 FROM wake_attempts WHERE event=?", (event,)).fetchone(),
        "已有入箱或投递记录，须先对账",
    )
    _no_traces(inbox, event, ("occupied",))
    return row


def _proof(queue, row, limit):
    # A manually supplied 'wait' reason is not a construction-failure receipt.
    scope = (row["scope"],)
    recent = queue.db.execute(
        "SELECT action,evidence FROM control_history WHERE scope=? ORDER BY rowid DESC LIMIT 2",
        scope,
    ).fetchall()
    evidence = queue.db.execute("SELECT evidence FROM holds WHERE scope=?", scope).fetchone()[0]
    require(
        [tuple(item) for item in recent] == [("wait", evidence), ("material_budget", evidence)],
        "等待与最近一次建单预算证明不符",
    )
    data = json.loads(evidence)
    required = data.get("required") if isinstance(data, dict) else None
    p = row["payload"]
    expected = dict(
        kind="material_budget",
        event=row["event"],
        attempt=row["attempt"],
        plan=p["plan"],
        payload=digest(p),
        required=required,
        limit=limit,
    )
    require(
        type(required) is int and required > limit and encode(expected) == evidence,
        "建单预算证明与原事件不符",
    )
    return required


def retry(home: Path, event: str, from_plan: str, to_plan: str, text: str) -> dict:
    """Change only the request ceiling. Preserve the original slot, attempt, route and package."""
    require(isinstance(text, str) and text.strip() and len(text) <= 512, "需要明确的调整依据")
    home = safe_home(home)
    target = dbpath(home, event)
    require((home / "scheduler05.sqlite3").is_file(), "原调度库缺失")
    with (
        _guard(home / "inbox05.sqlite3") as inbox,
        _guard(home / "definitions05.sqlite3"),
        Scheduler(home) as queue,
        queue.box.atomic(),
    ):
        row = _unissued(queue, inbox, event, from_plan)
        require(not any(home.glob(target.name + "*")), "已有工作单或残留文件，须先对账")
        stops = home / "stops05.sqlite3"
        if stops.exists() or stops.is_symlink():
            require(
                stops.is_file() and stops.resolve() == stops and stops.stat().st_nlink == 1,
                "原停止库异常，须先对账",
            )
            with closing(sqlite3.connect(stops.as_uri() + "?mode=ro", uri=True)) as db:
                _no_traces(db, event, ("holds", "owners", "legacy_work", "accepted", "results"))
        p = row["payload"]
        original = plan.queued_definition(home, p)
        limit = original["limits"]["max_request_bytes"]
        required = _proof(queue, row, limit)
        new = plan.active(home, row["scope"])
        new_limit = new["limits"]["max_request_bytes"]
        expected = dict(
            original,
            version=original["version"] + 1,
            limits=dict(original["limits"], max_request_bytes=new_limit),
        )
        require(
            digest(new) == to_plan and encode(new) == encode(expected) and new_limit >= required,
            "只允许已安装的下一版提高材料预算至足够值，其他字段须完全一致",
        )
        rules, graph = _original(home, queue, row, original["business"])
        pin = p["package05"]
        _bind(original["business"], pin, rules, graph)
        policy = digest(plan.rules_for(new))
        require(policy == digest(dict(rules, max_request_bytes=new_limit)), "其他授权不得改变")
        audit = dict(
            event=event,
            attempt=row["attempt"],
            from_plan=from_plan,
            to_plan=to_plan,
            old_limit=limit,
            new_limit=new_limit,
            required=required,
            flow_hash=graph,
            from_policy=pin["policy"],
            to_policy=policy,
            evidence=text.strip(),
        )
        envelope = queue.box.get(event)["payload"]
        envelope["data"].update(plan=to_plan, package05=dict(pin, policy=policy))
        queue.db.execute("UPDATE wake_events SET payload=? WHERE event=?", (_body(envelope), event))
        if "flow_hash" in p:
            queue.db.execute("UPDATE queued_flows SET plan=? WHERE event=?", (to_plan, event))
        queue.db.execute("DELETE FROM holds WHERE scope=? AND reason='wait'", (row["scope"],))
        recorded = queue.db.execute(
            "INSERT INTO control_history VALUES(?, 'budget_rebound', ?, ?)",
            (row["scope"], encode(audit), time.time()),
        )
        require(recorded.rowcount == 1, "预算恢复审计未写入")
        return {"status": "budget_rebound", **audit}
