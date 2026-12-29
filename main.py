"""Automation 0.2 CLI. No arguments runs a disposable offline example."""

import argparse
import json
import os
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

from adapters.codex_stdio import Codex
from config import TRANSLATION_DIR
from jobs.descartes import BASE as BASE
from jobs.descartes import Review, read
from kernel.engine import Engine, control, summary, verify_memory
from kernel.memory import Memory


def engine(mem):
    return Engine(
        mem, read(TRANSLATION_DIR / "automation.json"), read(TRANSLATION_DIR / "lifecycle.json")
    )


def main():
    parser = argparse.ArgumentParser(
        description="Automation 0.2 · 一次唤醒只核校一批。默认离线演示。"
    )
    parser.add_argument(
        "action",
        nargs="?",
        default="demo",
        choices=[
            "demo",
            "init",
            "status",
            "audit",
            "enable",
            "run",
            "stop",
            "resume",
            "history",
            "results",
            "reconcile",
            "handoff",
            "rules",
            "approve",
            "reject",
            "rules-demo",
        ],
    )
    edits = parser.add_mutually_exclusive_group()
    edits.add_argument("--preview", type=Path, help="预览外部规则，不改变实例")
    edits.add_argument("--apply", type=Path, help="在批次边界应用规则")
    edits.add_argument("--remove", action="store_true", help="移除当前实例规则")
    edits.add_argument("--undo", action="store_true", help="恢复上一版实例规则")
    parser.add_argument("--executor", help="仅供 rules 预览执行者")
    parser.add_argument("--token", help="待复核步骤的一次性标识")
    host_choice = parser.add_mutually_exclusive_group()
    host_choice.add_argument("--agy", type=Path, help="反重力 CLI 可执行文件路径，仅用于 handoff")
    host_choice.add_argument("--codex", action="store_true", help="明确选用全新的 Codex 会话接手")
    parser.add_argument(
        "--resume-one", action="store_true", help="接手核对通过后在同一会话执行一批"
    )
    parser.add_argument("--home", type=Path, help="独立实例目录，须含副本子目录“哲学著作首版中译”")
    parser.add_argument(
        "--reserve", type=int, choices=range(101), metavar="0..100", help="仅初始化时可设"
    )
    parser.add_argument("--confirm-exited", metavar="ATTEMPT", help="已确认旧进程结束的未结编号")
    args = parser.parse_args()
    if args.action != "rules" and any(
        (
            args.preview and args.action != "rules-demo",
            args.apply,
            args.remove,
            args.undo,
            args.executor,
        )
    ):
        parser.error("扩展选项仅供 rules 使用")
    if (args.action in ("approve", "reject")) != bool(args.token):
        parser.error("approve 或 reject 必须指定 --token")
    if args.action != "handoff" and (args.agy or args.codex or args.resume_one):
        parser.error("--agy、--codex 和 --resume-one 只用于 handoff")
    if args.action == "rules-demo":
        if args.home or args.reserve is not None:
            parser.error("rules-demo 只使用临时实例")
        from verification.extension_demo import compare

        return compare(args.preview)
    if args.action == "demo":
        from verification.offline import demo

        return demo()
    if not args.home or (args.action != "init" and args.reserve is not None):
        parser.error("请指定 --home 实例目录。仅 init 接受 --reserve")
    home = args.home.resolve(strict=True)
    source = (home / "哲学著作首版中译").resolve()
    original = Path("D:/书/哲学著作首版中译").resolve()
    db = home / "memory.sqlite3"
    if (
        source == original
        or home.is_relative_to(original)
        or source.parent != home
        or db.resolve().parent != home
        or db.is_symlink()
        or (db.exists() and db.stat().st_nlink != 1)
    ):
        raise ValueError("需要独立副本与独立数据库，拒绝原书库或外部链接")
    job = Review(source)
    init = args.action == "init"
    if init:
        plan = job.plan()
    readonly = (
        args.action in ("status", "history", "results", "audit")
        or (args.action == "rules" and not (args.apply or args.remove or args.undo))
        or (args.action == "handoff" and not args.resume_one)
    )
    with closing(Memory(db, create=init, readonly=readonly)) as mem:
        if init:
            mem.initialize(plan, args.reserve)
        elif args.action == "rules":
            from kernel import rules

            if not readonly:
                if args.executor:
                    parser.error("--executor 仅用于预览")
                if args.apply:
                    rules.configure(mem, "apply", rules.load(args.apply))
                else:
                    rules.configure(mem, "undo" if args.undo else "remove")
            state = mem.state()
            doc = rules.load(args.preview) if args.preview else state.get("extension")
            return rules.explain(state, doc, args.executor or state["plan"]["adapter"])
        elif args.action in ("approve", "reject"):
            result = engine(mem).review(job, args.token, args.action == "approve")
            return {"result": result, **summary(mem.state())}
        elif args.action == "handoff":
            from adapters.antigravity_acp import Antigravity
            from kernel.transfer import checkpoint, handoff

            if not args.agy and not args.codex:
                parser.error("请显式选择 --agy 路径 或 --codex")
            checkpoint(mem)
            with Antigravity(args.agy) if args.agy else Codex() as host:
                print(
                    json.dumps({"connected": host.bind()}, ensure_ascii=False),
                    file=sys.stderr,
                    flush=True,
                )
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
            if (
                mem.db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]
                or job.plan() != s["plan"]
            ):
                raise ValueError("数据库或书库快照不匹配")
            for b, rec in zip(s["plan"]["batches"], reports):
                job.validate(b, rec["attempt_id"], rec["answer"])
                history = {
                    e["kind"]: e["data"] for e in events if e["attempt_id"] == rec["attempt_id"]
                }
                if (
                    history["execution_started"]["thread"] != rec["binding"]["thread"]
                    or history["turn_accepted"]["turn"] != rec["transport"]["turn"]
                    or history["candidate_located"]["result_revision"] != rec["result_revision"]
                ):
                    raise ValueError("会话、轮次或候选摘要不符")
            return {
                "result": "audit_ok",
                "verified_reports": len(reports),
                "events": len(events),
                **summary(s),
            }
        result = engine(mem).wake(job, Codex) if args.action == "run" else args.action
        return {"pid": os.getpid(), "result": result, **summary(mem.state())}


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    try:
        print(json.dumps(main(), ensure_ascii=False, indent=2))
    except (ValueError, KeyError, OSError, sqlite3.Error, RuntimeError) as exc:
        print(f"操作未完成 ({type(exc).__name__}) {exc}", file=sys.stderr)
        sys.exit(2)
