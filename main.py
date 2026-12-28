"""Automation 0.1 CLI. No arguments runs a disposable offline example."""
import argparse
import json
import os
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

from adapters.codex_stdio import Codex
from jobs.descartes import BASE, Review, read
from kernel.engine import Engine, control, summary, verify_memory
from kernel.memory import Memory


def engine(mem):
    return Engine(mem, read(BASE / "automation.json"), read(BASE / "lifecycle.json"))


def main():
    parser = argparse.ArgumentParser(description="一次唤醒只核校一批。默认离线演示。")
    parser.add_argument("action", nargs="?", default="demo", choices=[
        "demo", "init", "status", "audit", "enable", "run", "stop", "resume", "history", "results", "reconcile"])
    parser.add_argument("--home", type=Path, help="独立实例目录，须含副本子目录“哲学著作首版中译”")
    parser.add_argument("--reserve", type=int, choices=range(101), metavar="0..100", help="仅初始化时可设")
    parser.add_argument("--confirm-exited", metavar="ATTEMPT", help="已确认旧进程结束的未结编号")
    args = parser.parse_args()
    if args.action == "demo":
        from verification.offline import demo
        return demo()
    if not args.home or (args.action != "init" and args.reserve is not None):
        parser.error("请指定 --home 实例目录。仅 init 接受 --reserve")
    home = args.home.resolve(strict=True)
    source = (home / "哲学著作首版中译").resolve()
    original = Path("D:/书/哲学著作首版中译").resolve()
    db = home / "memory.sqlite3"
    if (source == original or home.is_relative_to(original) or source.parent != home
            or db.resolve().parent != home or db.is_symlink()
            or (db.exists() and db.stat().st_nlink != 1)):
        raise ValueError("需要独立副本与独立数据库，拒绝原书库或外部链接")
    job = Review(source)
    init = args.action == "init"
    if init:
        plan = job.plan()
    readonly = args.action in ("status", "history", "results", "audit")
    with closing(Memory(db, create=init, readonly=readonly)) as mem:
        if init:
            mem.initialize(plan, args.reserve)
        elif args.action in ("enable", "resume", "stop", "reconcile"):
            control(mem, args.action, args.confirm_exited)
        elif args.action in ("history", "results"):
            return mem.records({"history": "events", "results": "receipts"}[args.action])
        elif args.action == "audit":
            mem.db.execute("BEGIN")
            s = mem.state()
            reports, events = verify_memory(mem, s)
            if mem.db.execute("PRAGMA integrity_check").fetchall() != [("ok",)] or job.plan() != s["plan"]:
                raise ValueError("数据库或书库快照不匹配")
            for b, rec in zip(s["plan"]["batches"], reports):
                job.validate(b, rec["attempt_id"], rec["answer"])
                history = {e["kind"]: e["data"] for e in events if e["attempt_id"] == rec["attempt_id"]}
                if (history["execution_started"]["thread"] != rec["binding"]["thread"]
                        or history["turn_accepted"]["turn"] != rec["transport"]["turn"]
                        or history["candidate_located"]["result_revision"] != rec["result_revision"]):
                    raise ValueError("会话、轮次或候选摘要不符")
            return {"result": "audit_ok", "verified_reports": len(reports),
                    "events": len(events), **summary(s)}
        result = engine(mem).wake(job, Codex) if args.action == "run" else args.action
        return {"pid": os.getpid(), "result": result, **summary(mem.state())}


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    try:
        print(json.dumps(main(), ensure_ascii=False, indent=2))
    except (ValueError, KeyError, OSError, sqlite3.Error, RuntimeError) as exc:
        print(f"操作未完成 ({type(exc).__name__}) {exc}", file=sys.stderr)
        sys.exit(2)
