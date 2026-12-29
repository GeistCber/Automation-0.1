"""Automation 0.4. No arguments runs an isolated offline demo."""

import argparse
from contextlib import closing
import json
import re
from pathlib import Path
import sqlite3
import sys

from actions04.host import ROOT
from actions04.providers import ProviderHost
from jobs.handoff04 import ACP_PACKAGES, handoff_from_copy
from jobs.review03 import safe_home
from jobs.review04 import audit_copy, check_copy, seed_from_copy
from kernel03.graph import load, require
from kernel03.runtime import Runtime


def summary(db):
    s = db.state()
    pending = s["pending"]
    out = {k: s[k] for k in ("instance", "rev", "stage", "mode", "reason", "last_stop")}
    out["action"] = pending["action"] if pending else None
    out["transport"] = pending["status"] if pending else "closed"
    seed = db.inputs(s)
    out["batch"] = seed["fixed"]["source"]["batch"]["id"]
    if seed.get("providers"):
        out["executor"] = seed["providers"]["codex.review"]
        if out["action"] in seed["providers"]:
            out["slot"] = out["action"]
            out["action"] = seed["providers"][out["slot"]]
    if out["action"] == "human.review" and out["transport"] == "ready":
        out.update(transport="waiting_for_operator", token=s["entry"])
    if s.get("receipt"):
        out.update(
            receipt=s["receipt"]["id"], decision=s["facts"]["decision"], actor=s["facts"]["actor"]
        )
    return out


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "action",
        nargs="?",
        default="demo",
        choices="demo init status resume step pause show decide audit history".split(),
    )
    parser.add_argument("--home", type=Path)
    parser.add_argument("--name", default="", help="隔离不同实测批次，旧库不会覆盖")
    parser.add_argument(
        "--executor", choices=["codex", "antigravity"], help="仅初始化时选择执行者，默认 codex"
    )
    parser.add_argument("--live", action="store_true", help="仅对当前一步允许一次真实模型请求")
    parser.add_argument("--token")
    parser.add_argument("--choice", choices=["approve", "reject"])
    args = parser.parse_args()
    op = args.action
    if args.executor and op != "init":
        parser.error("仅 init 可绑定执行者，已有实例不能改派")
    if args.live and op != "step":
        parser.error("--live 只用于 step")
    if (op == "decide" and not (args.token and args.choice)) or (
        op != "decide" and (args.token or args.choice)
    ):
        parser.error("decide 需要 --choice 和 --token")
    if op == "demo":
        from actions04.demo import demo

        return demo()
    require(args.home, "请指定 0.4 独立实测目录")
    home = safe_home(args.home)
    require(re.fullmatch(r"[a-zA-Z0-9_-]{0,40}", args.name), "实例名无效")
    dbfile = home / ("automation04" + ("-" + args.name if args.name else "") + ".sqlite3")
    host = ProviderHost()
    if op == "init":
        graph = load(ROOT / "review.json")
        seed = seed_from_copy(home)
        providers = None
        if args.executor == "antigravity":
            seed["fixed"]["handoff"] = handoff_from_copy(home, seed["base"])
            providers = ACP_PACKAGES
        seed = host.bind(seed, graph, providers=providers)
    with closing(
        Runtime(dbfile, create=op == "init", readonly=op in ("status", "show", "history", "audit"))
    ) as db:
        if op == "init":
            db.initialize(seed, graph)
        elif op == "history":
            providers = db.inputs(db.state()).get("providers", {})
            return [
                {
                    "seq": e["state"]["rev"],
                    "at": e["at"],
                    "kind": e["kind"],
                    "stage": e["state"]["stage"],
                    "detail": e["detail"],
                    **(
                        {"package": providers[e["detail"]["action"]]}
                        if e["detail"].get("action") in providers
                        else {}
                    ),
                }
                for e in db.history()
            ]
        elif op == "audit":
            return {**summary(db), "audit": audit_copy(home, db)}
        elif op == "show":
            s = db.state()
            return {**summary(db), "facts": {k: v for k, v in s["facts"].items() if k != "request"}}
        elif op == "pause":
            db.control("pause")
        elif op != "status":
            s = db.state()
            check_copy(home, db.inputs(s))
            if op == "resume":
                db.control("resume")
            elif op == "step":
                if args.live:
                    require(
                        s["pending"] and db.inputs(s)["grants"][s["pending"]["action"]] == "model",
                        "当前不是模型步骤",
                    )
                host.step(db, live=args.live)
            elif op == "decide":
                audit_copy(home, db)
                host.decide(db, args.token, args.choice, "operator")
        return summary(db)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    try:
        print(json.dumps(main(), ensure_ascii=False, indent=2))
    except (KeyError, ValueError, TypeError, RuntimeError, sqlite3.Error, OSError) as exc:
        print("操作未完成 · " + str(exc), file=sys.stderr)
        raise SystemExit(2)
