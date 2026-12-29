"""Pure graph validation and transition evaluation. JSON contains no executable code."""

import hashlib
import json
import re
from pathlib import Path


def require(ok, message):
    if not ok:
        raise ValueError(message)


def encode(value):
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    )


def digest(value):
    return hashlib.sha256(encode(value).encode("utf-8")).hexdigest()


def load(path):
    def unique(pairs):
        require(len(pairs) == len(dict(pairs)), "JSON 字段重复")
        return dict(pairs)

    return json.loads(Path(path).read_text("utf-8-sig"), object_pairs_hook=unique)


def valid(key):
    return isinstance(key, str) and re.fullmatch(r"[\w.-]{1,96}", key)


def validate_header(g):
    """Check a graph's identity and entry point before task materials are available."""
    require(
        isinstance(g, dict) and set(g) == {"id", "version", "start", "states", "edges"},
        "定义须包含 id、version、start、states、edges",
    )
    require(valid(g["id"]) and type(g["version"]) is int and g["version"] > 0, "流程标识或版本无效")
    nodes, edges = g["states"], g["edges"]
    require(
        isinstance(nodes, dict)
        and valid(g["start"])
        and g["start"] in nodes
        and isinstance(edges, list),
        "缺少入口或流转表",
    )
    return nodes, edges


def validate(g, contract):
    """A state requests a named capability, waits for a signal, or ends the instance."""
    nodes, edges = validate_header(g)
    finals = set()
    for key, node in nodes.items():
        require(
            valid(key)
            and isinstance(node, dict)
            and isinstance(node.get("label"), str)
            and node["label"].strip(),
            "阶段缺少标识或名称",
        )
        if set(node) == {"label", "final"} and node["final"] is True:
            finals.add(key)
        elif set(node) == {"label", "action"}:
            require(
                valid(node["action"]) and node["action"] in contract["actions"],
                "动作未经授权 " + key,
            )
        else:
            require(set(node) == {"label", "wait"} and node["wait"] is True, "阶段类型有误 " + key)
    require(finals and g["start"] not in finals, "需要入口和终点")
    ids, groups = set(), {}
    for e in edges:
        require(
            type(e) is dict
            and set(e) in ({"id", "from", "on", "to"}, {"id", "from", "on", "to", "if"})
            and all(valid(e[k]) for k in ("id", "from", "to", "on")),
            "流转格式无效",
        )
        src, dst = e["from"], e["to"]
        require(src in nodes and dst in nodes and src not in finals, "无效的阶段引用 " + e["id"])
        require(e["id"] not in ids, "流转编号重复")
        ids.add(e["id"])
        action = nodes[src].get("action")
        cond = e.get("if", {})
        require(
            type(cond) is dict
            and all(valid(k) and type(v) in (bool, int, str) for k, v in cond.items()),
            "条件仅支持字段与标量相等",
        )
        if action:
            config = contract["actions"][action]
            require(
                e["on"] == config["event"] and set(cond) <= set(config["writes"]),
                "事件或判断字段不匹配",
            )
        else:
            require(not cond, "人工信号按事件名区分，不携带动作结果")
        group = groups.setdefault((src, e["on"]), [])
        for other in group:
            require(
                any(encode(cond[k]) != encode(other[k]) for k in cond.keys() & other.keys()),
                "同一事件的条件可能同时成立 " + e["id"],
            )
        group.append(cond)
    forward, backward = {g["start"]}, set(finals)
    for _ in nodes:
        for e in edges:
            if e["from"] in forward:
                forward.add(e["to"])
            if e["to"] in backward:
                backward.add(e["from"])
    require(set(nodes) == forward, "存在不可达阶段")
    require(set(nodes) == backward, "存在无法抵达终点的阶段")
    return g


def decide(g, stage, event, payload):
    edges = [
        e
        for e in g["edges"]
        if e["from"] == stage
        and e["on"] == event
        and all(
            k in payload and encode(payload[k]) == encode(v) for k, v in e.get("if", {}).items()
        )
    ]
    require(len(edges) == 1, f"{stage} 收到 {event} 时没有唯一匹配的出口")
    return edges[0]


def check_entry(g, stage, contract, facts):
    require(stage in g["states"], "目标阶段不存在")
    node = g["states"][stage]
    needs = (
        contract["final_requires"]
        if node.get("final")
        else contract["actions"][node["action"]]["needs"]
        if "action" in node
        else []
    )
    missing = set(needs) - facts.keys()
    require(not missing, "缺少阶段所需证据 " + ", ".join(sorted(missing)))
    return node
