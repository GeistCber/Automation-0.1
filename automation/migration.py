"""Operator-only release change for a never-attempted, package-bound root event."""

import json
from pathlib import Path
import time

from automation import catalog
from jobs import registry
from kernel03.graph import digest, encode, load, require, validate_header
from pull05 import packages, plan
from pull05.broker import dbpath
from pull05.scheduler import Scheduler, _body


def _pending(home, queue, event):
    row = queue.get(event)
    p = row["payload"]
    require(
        row["state"] == "pending"
        and row["parent"] is None
        and row["trigger"] in ("manual", "timer", "external")
        and not row["key"].startswith("result/")
        and row["hold"] is None
        and row["decision"] is None
        and row["attempt"] is None
        and not queue.box.attempts(event)
        and not queue.db.execute("SELECT 1 FROM slots WHERE event=?", (event,)).fetchone()
        and not queue.db.execute("SELECT 1 FROM decisions WHERE child=?", (event,)).fetchone()
        and not dbpath(home, event).exists(),
        "只允许未暂停、从未尝试投递且尚未建单的根事件换版",
    )
    require(
        p.get("kind") == "pull"
        and row["scope"] == p.get("name")
        and row["target"] == p.get("thread")
        and isinstance(p.get("package05"), dict)
        and set(p["package05"]) == {"id", "version", "policy", "digest"},
        "原事件绑定不完整",
    )
    return row


def _original(home, queue, row, business, *, changing_release=False):
    p = row["payload"]
    definition = plan.queued_definition(home, p)
    if plan.sequence_pin(definition):
        require(not changing_release, "连续计划已锁定扩展，换版须另建定义")
        require(p["package05"]["digest"] == plan.sequence_pin(definition), "冻结扩展不符")
    fields = {"kind", "name", "plan", "host", "thread", "instruction", "package05"}
    if "sequence" in definition:
        fields.update(("routes", "stage"))
    if definition["flow"] is None:
        fields.add("flow_hash")
    require(
        definition["business"] == business
        and set(p) == fields
        and row["trigger"] in definition["events"]
        and p["host"] in definition["allowed_hosts"]
        and isinstance(p["instruction"], str)
        and len(p["instruction"]) <= 180,
        "原事件未获该定义授权",
    )
    plan.check_binding(home, p["host"], p["thread"])
    if "sequence" in definition:
        routes = plan.routes(home, definition)
        require(
            type(p["stage"]) is int
            and p["stage"] == 0
            and p["routes"] == routes
            and p["thread"] == routes[0]
            and p["host"] == definition["sequence"][0]["host"],
            "原批次或会话路由已变",
        )
    rules = plan.rules_for(definition)
    require(p["package05"]["policy"] == digest(rules), "原授权或限额已变")
    saved = queue.db.execute(
        "SELECT plan,body FROM queued_flows WHERE event=?", (row["event"],)
    ).fetchone()
    graph = definition["flow"]
    if graph is None:
        require(saved and saved["plan"] == p["plan"], "原流程快照缺失")
        graph = json.loads(saved["body"])
        require(digest(graph) == p.get("flow_hash"), "原流程快照摘要不符")
    else:
        require(not saved and "flow_hash" not in p, "内嵌流程与快照冲突")
    validate_header(graph)
    return rules, digest(graph)


def _bind(business, pin, rules, graph):
    directory, manifest = catalog.verify(business, pin["version"])
    require(
        manifest["id"] == pin["id"]
        and manifest["version"] == pin["version"]
        and digest(manifest) == pin["digest"],
        "扩展版本或摘要不符",
    )
    adapter = registry.adapter_for(business)
    path = directory / manifest["flow"] if "flow" in manifest else adapter.flow_path
    require(digest(load(path)) == graph, "版本流程与原冻结图不一致")
    require(
        packages.bind(adapter, rules, pin) == pin and digest(load(adapter.flow_path)) == graph,
        "执行绑定或原流程已变",
    )


def migrate(
    home: Path, event: str, business: str, version: str, expected: str, from_digest: str, text: str
) -> dict:
    """Change only the package pin. Delivery still performs its own live quota preflight."""
    require(isinstance(text, str) and text.strip() and len(text) <= 512, "需要明确的迁移依据")
    home = registry.safe_home(home)
    require((home / "scheduler05.sqlite3").is_file(), "原事件队列缺失")
    require((home / "definitions05.sqlite3").is_file(), "原定义库缺失")
    with Scheduler(home) as queue, queue.box.atomic():
        row = _pending(home, queue, event)
        payload = row["payload"]
        old = payload["package05"]
        require(old["digest"] == from_digest and version != old["version"], "来源已变或版本重复")
        rules, graph = _original(home, queue, row, business, changing_release=True)
        record = catalog.records().get(business)
        require(record and record["default"] == version and version, "目标版本尚未启用")
        new = {**old, "version": version, "digest": expected}
        audit = {
            "business": business,
            "event": event,
            "from": old,
            "to": new,
            "plan": payload["plan"],
            "flow_hash": graph,
            "evidence": text.strip(),
        }
        evidence = encode(audit)
        require(
            not queue.db.execute(
                "SELECT 1 FROM control_history WHERE scope=? AND action='migrate' AND evidence=?",
                (row["scope"], evidence),
            ).fetchone(),
            "拒绝重放旧迁移",
        )
        for pin in (old, new):
            _bind(business, pin, rules, graph)
        require(catalog.records()[business]["default"] == version, "核验期间目标版本已变")
        envelope = queue.box.get(event)["payload"]
        envelope["data"]["package05"] = new
        # Match Inbox.put's canonical spelling so a repeated trigger keeps the original event.
        queue.db.execute("UPDATE wake_events SET payload=? WHERE event=?", (_body(envelope), event))
        queue.db.execute(
            "INSERT INTO control_history VALUES(?, 'migrate', ?, ?)",
            (row["scope"], evidence, time.time()),
        )
        return {"status": "migrated", **audit}
