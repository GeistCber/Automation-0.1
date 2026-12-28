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
        "demo", "init", "status", "audit", "enable", "run", "stop", "resume", "history", "results", "reconcile",
        "handoff"])
    host_choice = parser.add_mutually_exclusive_group()
    host_choice.add_argument("--agy", type=Path, help="反重力 CLI 可执行文件路径，仅用于 handoff")
    host_choice.add_argument("--codex", action="store_true", help="明确选用全新的 Codex 会话接手")
    parser.add_argument("--resume-one", action="store_true", help="接手核对通过后在同一会话执行一批")
    parser.add_argument("--home", type=Path, help="独立实例目录，须含副本子目录“哲学著作首版中译”")
    parser.add_argument("--reserve", type=int, choices=range(101), metavar="0..100", help="仅初始化时可设")
    parser.add_argument("--confirm-exited", metavar="ATTEMPT", help="已确认旧进程结束的未结编号")
    args = parser.parse_args()
    if args.action != "handoff" and (args.agy or args.codex or args.resume_one):
        parser.error("--agy、--codex 和 --resume-one 只用于 handoff")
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
    readonly = (args.action in ("status", "history", "results", "audit")
                or (args.action == "handoff" and not args.resume_one))
    with closing(Memory(db, create=init, readonly=readonly)) as mem:
        if init:
            mem.initialize(plan, args.reserve)
        elif args.action == "handoff":
            from adapters.antigravity_acp import Antigravity
            from kernel.transfer import checkpoint, handoff
            if not args.agy and not args.codex:
                parser.error("请显式选择 --agy 路径 或 --codex")
            checkpoint(mem)
            with (Antigravity(args.agy) if args.agy else Codex()) as host:
                print(json.dumps({"connected": host.bind()}, ensure_ascii=False), file=sys.stderr, flush=True)
                if args.codex and not host.bind()["model"].lower().startswith("gpt-"):
                    raise ValueError("此 Codex 接手入口要求服务默认模型为 GPT")
                info = handoff(engine(mem), job, host, args.resume_one)
                return {**info, **summary(mem.state())}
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
