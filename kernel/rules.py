"""Optional, per-instance lifecycle extensions. Rules are data, never expressions to execute."""

import hashlib
import json
import math

from .memory import encode


POINTS = {
    "before_claim": {"wait", "pause"},
    "before_commit": {"review", "record"},
    "after_close": {"pause", "ready", "record"},
}
FIELDS = {
    "task",
    "track",
    "definition",
    "executor",
    "instance",
    "done",
    "batch",
    "answer",
    "effect",
}


def ensure(ok, message):
    if not ok:
        raise ValueError(message)


def number(value):
    return type(value) in (int, float) and math.isfinite(value)


def validate_filter(spec, phase):
    ensure(type(spec) is dict, "条件必须是对象")
    for key, value in spec.items():
        field = key.split(".")[0]
        ensure(field in FIELDS and all(key.split(".")), "未知字段 " + key)
        ensure("." not in key or field in ("batch", "answer"), "该字段不支持子字段 " + key)
        ensure(field != "answer" or phase in ("before_commit", "after_close"), "此时没有模型结果")
        if type(value) is dict:
            ensure(len(value) == 1, "每个条件使用一个运算符")
            op, arg = next(iter(value.items()))
            if op in ("gte", "lte"):
                ensure(number(arg), "比较条件需要数字")
            elif op == "within":
                ensure(
                    isinstance(arg, list)
                    and len(arg) == 2
                    and all(map(number, arg))
                    and arg[0] <= arg[1],
                    "区间必须有有序的两个端点",
                )
            elif op in ("in", "any_in", "contains"):
                ensure(
                    (op in ("in", "any_in") and isinstance(arg, list) and len(arg) > 0)
                    or (op == "contains" and isinstance(arg, str) and arg),
                    "集合条件有误",
                )
            else:
                raise ValueError("未知运算符 " + op)
        else:
            ensure(isinstance(value, (str, bool)) or number(value), "条件值无效")


def validate(doc):
    ensure(
        type(doc) is dict and set(doc) == {"name", "scope", "rules"},
        "扩展需要 name、scope 和 rules",
    )
    ensure(isinstance(doc["name"], str) and doc["name"].strip(), "扩展名称不能为空")
    validate_filter(doc["scope"], "before_claim")
    ensure(type(doc["rules"]) is list, "rules 需要有序列表")
    ids = set()
    for rule in doc["rules"]:
        ensure(type(rule) is dict and set(rule) == {"id", "at", "when", "do"}, "规则字段有误")
        rid, point = rule["id"], rule["at"]
        ensure(isinstance(rid, str) and rid.strip() and rid not in ids, "步骤名称为空或重复")
        ids.add(rid)
        ensure(
            isinstance(point, str)
            and point in POINTS
            and isinstance(rule["do"], str)
            and rule["do"] in POINTS[point],
            "当前节点不支持该动作",
        )
        validate_filter(rule["when"], point)
    return doc


def load(path):
    def unique(items):
        ensure(len(dict(items)) == len(items), "扩展中存在重复字段")
        return dict(items)

    return validate(json.loads(path.read_text("utf-8-sig"), object_pairs_hook=unique))


def version(doc):
    return hashlib.sha256(encode(doc).encode()).hexdigest() if doc else None


def match(spec, facts):
    for key, expected in spec.items():
        value = facts
        for part in key.split("."):
            if (
                isinstance(value, list)
                and value
                and all(isinstance(item, dict) and part in item for item in value)
            ):
                value = [item[part] for item in value]
                continue
            if not isinstance(value, dict) or part not in value:
                return False
            value = value[part]
        if not isinstance(expected, dict):
            ok = type(value) is type(expected) and value == expected
        else:
            op, x = next(iter(expected.items()))
            if op == "in":
                ok = any(type(item) is type(value) and item == value for item in x)
            elif op == "any_in":
                ok = isinstance(value, list) and any(
                    type(v) is type(n) and v == n for v in value for n in x
                )
            elif op == "contains":
                ok = isinstance(value, (list, str)) and x in value
            elif op == "within":
                items = value if type(value) is list else [value]
                ok = bool(items) and all(number(n) and x[0] <= n <= x[1] for n in items)
            elif op in ("gte", "lte"):
                ok = number(value) and (value >= x if op == "gte" else value <= x)
            else:
                raise ValueError("无效条件")
        if not ok:
            return False
    return True


def evaluate(doc, point, state, batch, executor, answer=None):
    if not doc:
        return []
    validate(doc)
    plan = state["plan"]
    facts = dict(
        task=plan["task"],
        definition=plan["definition"],
        effect=plan["effect"],
        track=plan.get("track"),
        done=state["done"],
        batch=batch,
        executor=executor,
        instance=state["instance_id"],
        answer=answer,
    )
    if point == "before_claim" and not match(doc["scope"], facts):
        return [{"id": "outside_scope", "do": "wait"}]
    return [
        {"id": rule["id"], "do": rule["do"]}
        for rule in doc["rules"]
        if rule["at"] == point and match(rule["when"], facts)
    ]


def configure(mem, command, doc=None):
    """Explicit activation, rollback or removal. Never alter the job plan or old receipts."""
    with mem.edit() as s:
        ensure(
            not s["active"] and s["mode"] in ("preview", "paused"),
            "仅在预览或暂停的批次边界切换扩展",
        )
        stack = s.setdefault("extension_history", [])
        previous = s.get("extension")
        if command == "undo":
            ensure(stack, "没有上一版")
            chosen = stack.pop()
        else:
            ensure(command in ("apply", "remove"), "无效的扩展操作")
            chosen = validate(doc) if command == "apply" else None
            ensure(chosen != previous, "相同版本已经生效")
            stack.append(previous)
        s["extension"] = chosen
        mem.event(
            s,
            "extension_changed",
            {
                "operation": command,
                "previous": version(previous),
                "version": version(chosen),
                "name": chosen["name"] if chosen else None,
                "snapshot": chosen,
            },
        )


def explain(s, doc, executor):
    plan = s["plan"]
    remaining = plan["batches"][s["done"] :]
    rows = []
    for batch in remaining:
        reasons = evaluate(doc, "before_claim", s, batch, executor)
        rows.append({"batch": batch["id"], "blocked_by": reasons})
    return {
        "name": doc["name"] if doc else None,
        "version": version(doc),
        "executor": executor,
        "done": s["done"],
        "remaining_at_current_state": rows,
        "rules": doc["rules"] if doc else [],
        "read_only": True,
    }
