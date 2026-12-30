"""Operator-owned definitions. An installed revision never alters a prior work order."""

import argparse
from contextlib import closing
import json
import math
from pathlib import Path
import sqlite3

from kernel03.graph import digest, encode, load, require, valid
from jobs.registry import adapter_for, allows_local_modes, safe_home


LIMITS = ("max_rows", "max_request_bytes", "max_response_bytes", "max_claims")
FIELDS = {
    "name",
    "version",
    "business",
    "scope",
    "terms",
    "limits",
    "allowed_hosts",
    "events",
    "reserve_percent",
    "flow",
}
EVENTS = {"timer", "manual", "external", "result"}


def check(d):
    _checked_adapter(d)
    return d


def _checked_adapter(d):
    from pull05.broker import policy

    cap = policy()
    require(
        type(d) is dict
        and set(d)
        in (
            FIELDS,
            FIELDS | {"local_modes"},
            FIELDS | {"sequence", "native"},
            FIELDS | {"native"},
            FIELDS | {"sequence", "native", "same_session"},
            FIELDS | {"sequence", "native", "host_handoff"},
        )
        and valid(d["name"])
        and type(d["version"]) is int
        and d["version"] > 0
        and valid(d["business"]),
        "定义字段或版本无效",
    )
    allowed_hosts = set(cap["allowed_hosts"])
    if "local_modes" in d:
        modes = d["local_modes"]
        require(
            allows_local_modes(d["business"])
            and type(modes) is list
            and modes
            and all(m in ("pull", "invoke") for m in modes)
            and len(set(modes)) == len(modes)
            and type(d["allowed_hosts"]) is list
            and "local-count" in d["allowed_hosts"],
            "本地执行只授权内置盘点程序及显式交付方式",
        )
        allowed_hosts.add("local-count")
    for field, allowed in (("allowed_hosts", allowed_hosts), ("events", EVENTS)):
        v = d[field]
        require(
            type(v) is list
            and v
            and all(type(x) is str and x in allowed for x in v)
            and len(set(v)) == len(v),
            "执行者或事件未获授权",
        )
    lim = d["limits"]
    require(
        type(lim) is dict
        and set(lim) == set(LIMITS)
        and all(type(lim[k]) is int and 0 < lim[k] <= cap[k] for k in LIMITS),
        "限额只能在已授权范围内收紧",
    )
    require(type(d["reserve_percent"]) is int and 0 <= d["reserve_percent"] <= 100, "预留额度无效")
    scope = d["scope"]
    require(type(scope) is list and 0 < len(scope) <= lim["max_rows"], "工作范围超出批量")
    adapter = _contract(d)
    adapter.check_scope(scope)
    if "native" in d:
        require(
            d["native"] is True and "local-count" not in d["allowed_hosts"], "需要显式原生会话证据"
        )
    same = "same_session" in d
    handoff = "host_handoff" in d
    method = "check_same_session" if same else "check_sequence"
    check_sequence = getattr(adapter, "check_host_handoff" if handoff else method, None)
    require(bool(check_sequence) == ("sequence" in d), "有序批次与业务契约不匹配")
    if "sequence" in d:
        steps = d["sequence"]
        require(
            type(steps) is list
            and (len(steps) >= 2 if same or handoff else len(steps) == 2)
            and "result" in d["events"],
            "需要连续多批及前序触发授权" if same or handoff else "需要两批及前序触发授权",
        )
        fields = {"host", "scope", "thread"} if handoff else {"host", "scope"}
        for item in steps:
            require(
                type(item) is dict
                and set(item) == fields
                and item["host"] in d["allowed_hosts"]
                and type(item["scope"]) is list
                and 0 < len(item["scope"]) <= lim["max_rows"],
                "执行步骤未获授权",
            )
            adapter.check_scope(item["scope"])
        if handoff:
            _check_handoff(d, steps)
        elif same:
            require(
                len(d["allowed_hosts"]) == 1
                and steps[0]["scope"] == scope
                and len({digest(s["scope"]) for s in steps}) == len(steps),
                "同端计划须单一宿主、首批范围一致且不得重复批次",
            )
        else:
            require(
                steps[0]["host"] != steps[1]["host"] and steps[0]["scope"] == scope,
                "首批范围不符或缺少独立接续者",
            )
        check_sequence(steps)
    require(
        type(d["terms"]) is list
        and len(d["terms"]) <= 32
        and all(type(t) is str and t.strip() and len(t) <= 160 for t in d["terms"]),
        "术语清单无效",
    )
    require(d["flow"] is None or type(d["flow"]) is dict, "流程必须是内嵌图或 null")
    return adapter


def _check_handoff(d, steps):
    from pull05.messages import UUID

    require(
        len(d["events"]) > 1
        and len(d["allowed_hosts"]) >= 2
        and {s["host"] for s in steps} == set(d["allowed_hosts"])
        and steps[0]["scope"] == d["scope"]
        and len({digest(s["scope"]) for s in steps}) == len(steps),
        "换端计划须明确首批、触发方式和不同宿主，不得重复批次",
    )
    owners = {}
    previous = None
    for step in steps:
        host, thread = step["host"], step["thread"]
        require(
            type(thread) is str
            and UUID.fullmatch(thread)
            and thread == thread.lower()
            and owners.get(thread, host) == host
            and (not previous or previous["host"] != host or previous["thread"] == thread),
            "换端须指定唯一归属的目标会话，相邻同端不可换绑",
        )
        owners[thread] = host
        previous = step


def sequence_pin(d):
    """Only explicitly versioned sequences use the multi-stage queue protocol."""
    return d.get("same_session", d.get("host_handoff"))


def _contract(d):
    adapter = adapter_for(d["business"])
    if "same_session" in d or "host_handoff" in d:
        resolve = getattr(adapter, "sequence_adapter", None)
        pin = sequence_pin(d)
        require(callable(resolve) and type(pin) is str and pin, "缺少连续批次契约")
        return resolve(pin)
    return adapter


def read_definition(path):
    return check(load(path))


def rules_for(d):
    from pull05.broker import policy

    check(d)
    return {**policy(), **d["limits"], "allowed_hosts": list(d["allowed_hosts"])}


def graph_for(d):
    return check(d)["flow"]


def minimum_bytes(d, seed, host, instruction):
    adapter = _checked_adapter(d)
    require(host in d["allowed_hosts"], "该定义未授权此执行者")
    allowed = d["scope"]
    if d.get("sequence"):
        step = d["sequence"][stage_for(d, seed.get("predecessor"))]
        require(step["host"] == host, "执行者与定义步骤不符")
        allowed = step["scope"]
    require(adapter.authorized_scope(seed) == allowed, "材料与已授权的批次范围不一致")
    return len(encode([seed["fixed"], d["terms"], instruction, seed.get("issues", [])]).encode())


def stage_for(d, predecessor) -> int:
    """Legacy chains have exactly one successor. New chains carry an audited ordinal."""
    if predecessor is None:
        return 0
    if not sequence_pin(d):
        return 1
    index = predecessor.get("stage")
    require(type(index) is int and 0 <= index < len(d["sequence"]) - 1, "前序批次越界")
    return index + 1


def check_session(d, payload, index, thread):
    """Recheck the immutable route and ordinal independently of current defaults."""
    steps = d["sequence"]
    handoff = "host_handoff" in d
    targets = [s["thread"] for s in steps] if handoff else [thread] * len(steps)
    require(
        d["native"] is True
        and type(index) is int
        and 0 <= index < len(steps)
        and payload.get("kind") == "pull"
        and payload.get("name") == d["name"]
        and payload.get("plan") == digest(d)
        and type(payload.get("stage")) is int
        and payload["stage"] == index
        and payload.get("host") == steps[index]["host"]
        and (handoff or steps[index]["host"] == steps[0]["host"])
        and payload.get("thread") == thread == targets[index]
        and payload.get("routes") == targets
        and type(payload.get("package05")) is dict
        and payload["package05"].get("digest") == sequence_pin(d),
        "连续批次、绑定或路由不符",
    )
    if handoff:
        fields = {"kind", "name", "plan", "host", "thread", "instruction", "package05"}
        fields.update(("stage", "routes"))
        if d["flow"] is None:
            fields.add("flow_hash")
        if index:
            fields.add("receipt")
        require(
            set(payload) == fields
            and type(payload["instruction"]) is str
            and len(payload["instruction"]) <= 180
            and (index == 0 or payload["instruction"] == "")
            and set(payload["package05"]) == {"id", "version", "digest", "policy"},
            "交接载荷不能夹带其他指令或授权",
        )


def check_sender(d, payload, envelope, trigger):
    """A receiver must still have the immediate sender fixed by the same route."""
    previous = envelope["data"]
    index = payload["stage"] - 1
    check_session(d, previous, index, envelope["target"])
    require(
        envelope["scope"] == d["name"]
        and trigger in d["events"]
        and (index == 0) == (trigger != "result")
        and (index == 0) == (envelope["parent"] is None)
        and previous["package05"] == payload["package05"]
        and previous.get("flow_hash") == payload.get("flow_hash"),
        "交出端与冻结计划不符，须对账",
    )


def check_result(decision, payload, attempt):
    """A matching receipt alone never grants permission to deliver a successor."""
    require(
        decision
        and decision["attempt"] == attempt
        and decision["outcome"] == "accepted"
        and decision["next_target"] == payload["thread"]
        and decision["evidence"] == payload.get("receipt")
        and encode(decision["payload"]) == encode(payload),
        "前序决定与后继不符",
    )


def validate_seed(d, seed, host, instruction):
    size = minimum_bytes(d, seed, host, instruction)
    require(size <= d["limits"]["max_request_bytes"], "最小上下文超出字节预算")


def preflight(d, host, trigger, remaining):
    check(d)
    require(host in d["allowed_hosts"] and trigger in d["events"], "事件类型或执行者不在授权内")
    if d["reserve_percent"] or remaining is not None:
        require(
            type(remaining) in (float, int)
            and math.isfinite(remaining)
            and d["reserve_percent"] < remaining <= 100,
            "余量未知或已到预留线，未派发",
        )


def _db(home):
    path = safe_home(home) / "definitions05.sqlite3"
    require(
        path.resolve() == path and (not path.exists() or path.stat().st_nlink == 1),
        "定义库需要独立文件",
    )
    db = sqlite3.connect(path)
    db.execute(
        "CREATE TABLE IF NOT EXISTS plans(name TEXT,version INTEGER,hash TEXT,body TEXT,"
        "PRIMARY KEY(name,version))"
    )
    return db


def install(home, d, *, expected=None):
    """Compare-and-swap. Existing instances retain their seed and maximum grants."""
    check(d)
    with closing(_db(home)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute(
            "SELECT version,hash,business FROM (SELECT version,hash,"
            "json_extract(body,'$.business') business FROM plans WHERE name=?) "
            "ORDER BY version DESC LIMIT 1",
            (d["name"],),
        ).fetchone()
        if row and row[1] == digest(d):
            return {"status": "unchanged", "digest": row[1]}
        require(
            (not row and expected is None)
            or (row and expected == row[1] and d["version"] > row[0] and row[2] == d["business"]),
            "换版须指定当前摘要、更高版本和相同业务",
        )
        db.execute(
            "INSERT INTO plans VALUES(?,?,?,?)", (d["name"], d["version"], digest(d), encode(d))
        )
    return {"status": "installed", "version": d["version"], "digest": digest(d)}


def active(home, name):
    with closing(_db(home)) as db:
        row = db.execute(
            "SELECT hash,body FROM plans WHERE name=? ORDER BY version DESC LIMIT 1", (name,)
        ).fetchone()
    require(row, "未安装定义")
    d = check(json.loads(row[1]))
    require(digest(d) == row[0], "定义记录已变化")
    return d


def options(d):
    return dict(business=d["business"], rules=rules_for(d), definition=d, flow=graph_for(d))


def frozen_definition(home, payload) -> dict:
    """Look up the exact recorded definition without activating any extension."""
    with closing(_db(home)) as db:
        row = db.execute(
            "SELECT body FROM plans WHERE name=? AND hash=?", (payload["name"], payload["plan"])
        ).fetchone()
    require(row, "原定义缺失，保留排队工作单待核")
    d = json.loads(row[0])
    require(digest(d) == payload["plan"] and d["name"] == payload["name"], "原定义摘要不符")
    return d


def queued_definition(home, payload):
    """Only package-bound events can resolve an older installed definition by digest."""
    from jobs.registry import JOBS
    from pull05.packages import Unavailable

    if "package05" not in payload:
        return active(home, payload["name"])
    d = frozen_definition(home, payload)
    # A partially damaged standalone installation may have no usable interface at all.
    # Keep the pending order on hold even when there is no sibling to supply its schema.
    if d["business"] not in JOBS:
        raise Unavailable("扩展不可用，保留原单待核（无完整的已登记业务接口）")
    return check(d)


def _workspace(home, cwd):
    root = safe_home(home)
    p = Path(cwd).absolute()
    require(
        p.resolve(strict=True) == p and p.is_dir() and p.is_relative_to(root),
        "工作区须在当前独立副本内且不能通过链接跳转",
    )
    return str(p)


def bind(home, host, thread, cwd):
    from pull05.delivery import UUID

    require(
        host in ("codex", "antigravity", "local-count") and UUID.fullmatch(thread or ""),
        "绑定的宿主或会话无效",
    )
    directory = _workspace(home, cwd)
    with closing(_db(home)) as db, db:
        db.execute(
            "CREATE TABLE IF NOT EXISTS routes("
            "host TEXT,thread TEXT,workspace TEXT,PRIMARY KEY(host,thread))"
        )
        db.execute("INSERT OR IGNORE INTO routes VALUES(?,?,?)", (host, thread, directory))
        require(
            db.execute(
                "SELECT workspace FROM routes WHERE host=? AND thread=?", (host, thread)
            ).fetchone()
            == (directory,),
            "拒绝覆盖已登记的会话工作区",
        )
    return {"host": host, "workspace_bound": True}


def check_binding(home, host, thread, cwd=None):
    with closing(_db(home)) as db:
        require(
            db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='routes'"
            ).fetchone(),
            "尚未登记本机工作区",
        )
        row = db.execute(
            "SELECT workspace FROM routes WHERE host=? AND thread=?", (host, thread)
        ).fetchone()
    require(row and _workspace(home, row[0] if cwd is None else cwd) == row[0], "会话或工作区不符")


def check_target(home, step):
    """A named thread must identify exactly one native host in this copy."""
    thread = step["thread"]
    check_binding(home, step["host"], thread, home)
    with closing(_db(home)) as db:
        rows = db.execute("SELECT host FROM routes WHERE lower(thread)=?", (thread,)).fetchall()
    require(rows == [(step["host"],)], "目标会话归属不唯一，暂停交接")
    return thread


def routes(home, d):
    """Freeze one unambiguous local binding per stage for a new chain."""
    if "host_handoff" in d:
        return [check_target(home, step) for step in d["sequence"]]
    with closing(_db(home)) as db:
        out = []
        for step in d["sequence"]:
            rows = db.execute("SELECT thread FROM routes WHERE host=?", (step["host"],)).fetchall()
            require(len(rows) == 1, "每个执行者须登记唯一的测试会话")
            check_binding(home, step["host"], rows[0][0])
            out.append(rows[0][0])
    if "same_session" in d:
        require(len(set(out)) == 1, "同端连续计划不可更换会话")
    else:
        require(len(set(out)) == len(out), "不同宿主不可复用同一会话标识")
    return out


def main(argv):
    from pull05.broker import Broker
    from pull05.ownership import merge, result

    p = argparse.ArgumentParser(description="0.5 操作端定义管理和独立副本成果库")
    p.add_argument("action", choices=["install", "show", "bind", "merge", "result"])
    p.add_argument("--home", type=Path, required=True)
    p.add_argument("--definition", type=Path)
    p.add_argument("--expected")
    p.add_argument("--name")
    p.add_argument("--event")
    p.add_argument("--candidate")
    p.add_argument("--host")
    p.add_argument("--thread")
    p.add_argument("--workspace", type=Path)
    a = p.parse_args(argv)
    if a.action == "install":
        require(a.definition, "缺少定义路径")
        return install(a.home, read_definition(a.definition), expected=a.expected)
    if a.action == "show":
        d = active(a.home, a.name)
        return {"definition": d, "digest": digest(d)}
    if a.action == "bind":
        return bind(a.home, a.host, a.thread, a.workspace or a.home)
    with closing(Broker(a.home, a.event)) as b:
        return result(b) if a.action == "result" else merge(b, a.candidate)
