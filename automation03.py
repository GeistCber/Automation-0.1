"""Automation 0.3 entry. Default demo is disposable. Legacy main.py and watch.py are unchanged."""

import argparse
import json
import re
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

from kernel03.graph import load, require, validate
from kernel03.runtime import Runtime


def describe(db):
    s = db.state()
    graph = db.graph(s)
    seed = db.inputs(s)
    p = s["pending"]
    old = seed["legacy"]
    return {
        "instance": s["instance"],
        "revision": s["rev"],
        "mode": s["mode"],
        "reason": s["reason"],
        "flow": s["flow"],
        "version": s["version"],
        "stage": s["stage"],
        "label": graph["states"][s["stage"]]["label"],
        "last_stop": s["last_stop"],
        "pending": {k: v for k, v in p.items() if k != "payload"} if p else None,
        "signals": [e["on"] for e in graph["edges"] if e["from"] == s["stage"]]
        if p and not p["action"]
        else [],
        "batch": seed["batch"]["id"],
        "material": seed["material"],
        "contract": s["contract"],
        "parent": {
            "id": old["state"]["instance_id"],
            "events": len(old["events"]),
            "receipts": len(old["receipts"]),
            "stop": old["state"]["reason"],
        },
        "facts": sorted(s["facts"]),
        "receipt": s.get("receipt"),
    }


def execute(args):
    op = args.action
    if op == "demo":
        from verification.demo03 import demo

        return demo()
    from jobs.review03 import ReviewCopy, safe_home, CONTRACT

    require(args.home is not None, "需要独立的 --home 副本目录")
    require(bool(re.fullmatch(r"[a-zA-Z0-9_-]{1,50}", args.name)), "实例名称无效")
    home = safe_home(args.home)
    path = home / ("automation03-" + args.name + ".sqlite3")
    flow = load(args.flow) if args.flow else None
    if op == "init":
        validate(flow, CONTRACT)
        seed = ReviewCopy(home).seed()
    readonly = op in ("status", "history", "definition", "results", "audit") or (
        op == "migrate" and not args.apply
    )
    with closing(Runtime(path, readonly=readonly, create=op == "init")) as rt:
        if op == "init":
            rt.initialize(seed, flow)
        elif op == "history":
            return [
                {
                    "rev": e["state"]["rev"],
                    "at": e["at"],
                    "kind": e["kind"],
                    "stage": e["state"]["stage"],
                    "version": e["state"]["version"],
                    "detail": e["detail"],
                }
                for e in rt.history()
            ]
        elif op == "definition":
            return rt.graph(rt.state())
        elif op == "results":
            s = rt.state()
            return {"facts": s["facts"], "receipt": s.get("receipt")}
        elif op == "pause":
            rt.control(op)
        elif op != "status":
            job = ReviewCopy(home)
            job.check(rt.inputs(rt.state()))
            if op == "audit":
                return {**describe(rt), "audit": job.audit(rt)}
            if op == "resume":
                rt.control(op)
            if op == "step":
                rt.step(job.worker)
            if op == "signal":
                rt.advance(args.token, args.event)
            if op == "migrate":
                result = rt.migrate(flow, args.to, args.rev, apply=args.apply)
                if not args.apply:
                    return result
        return describe(rt)


def main():
    parser = argparse.ArgumentParser(description="Automation 0.3 · 无参数运行离线盘点迁移演示")
    parser.add_argument(
        "action",
        nargs="?",
        default="demo",
        choices=(
            "demo init status definition history results pause resume step signal migrate audit"
        ).split(),
    )
    parser.add_argument("--home", type=Path, help="独立书库和只读历史副本目录")
    parser.add_argument("--name", default="trial", help="0.3 实例名")
    parser.add_argument("--flow", type=Path, help="生命周期扩展 JSON")
    parser.add_argument("--to", help="新图中的目标阶段")
    parser.add_argument("--rev", type=int, help="当前暂停实例的写入序号")
    parser.add_argument("--apply", help="迁移预览返回的 confirmation，不提供时只读")
    parser.add_argument("--token", help="当前等待阶段的一次性标识")
    parser.add_argument("--event", help="当前阶段接受的人工事件")
    args = parser.parse_args()
    if bool(args.flow) != (args.action in ("init", "migrate")):
        parser.error("init 和 migrate 必须指定 --flow，其他命令只读实例已绑定的版本")
    if args.action == "migrate":
        if not args.to or not args.rev:
            parser.error("迁移需要 --to 和 --rev")
    elif args.to or args.rev is not None or args.apply:
        parser.error("--to、--rev 和 --apply 仅供 migrate")
    if args.action == "signal":
        if not args.token or not args.event:
            parser.error("人工信号需要 --token 和 --event")
    elif args.token or args.event:
        parser.error("仅 signal 接受 --token 和 --event")
    return execute(args)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    try:
        print(json.dumps(main(), ensure_ascii=False, indent=2))
    except (OSError, ValueError, RuntimeError, KeyError, TypeError, sqlite3.Error) as exc:
        print(f"未完成操作 · {exc}", file=sys.stderr)
        raise SystemExit(2)
