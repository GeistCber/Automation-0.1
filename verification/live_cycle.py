"""Explicit, billable acceptance on an initialized preview copy. Leaves it paused."""

import argparse
import json
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

CLI = Path(__file__).resolve().parents[1] / "main.py"


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def run(home):
    def command(action):
        return [sys.executable, "-B", "-X", "utf8", str(CLI), action, "--home", str(home)]

    def call(action):
        data = json.loads(subprocess.check_output(command(action)))
        if action not in ("history", "results"):
            report(action, data)
        return data

    def report(action, data):
        print(
            action,
            data["pid"],
            data["result"],
            data["mode"],
            data["reason"],
            "done",
            data["done"],
            "next",
            (data["next"] or {}).get("id"),
            flush=True,
        )

    initial = call("status")
    reconciled = (
        initial["mode"] == "paused" and initial["reason"] == "reconciled_waiting_for_resume"
    )
    require(
        (initial["mode"] == "preview" or reconciled)
        and not initial["done"]
        and not initial["active"]
        and initial["total"] == 3
        and not call("results"),
        "仅限三批样本的全新预览实例或已核账的零进度实例",
    )
    call("resume" if reconciled else "enable")
    proc = subprocess.Popen(command("run"), stdout=subprocess.PIPE)
    try:
        db = sqlite3.connect(
            (home / "memory.sqlite3").as_uri() + "?mode=ro", uri=True, isolation_level=None
        )
        try:
            deadline = time.monotonic() + 100
            while proc.poll() is None and time.monotonic() < deadline:
                s = json.loads(db.execute("SELECT body FROM memory").fetchone()[0])
                if (s["active"] or {}).get("turn"):
                    break
                time.sleep(0.04)
        finally:
            db.close()
        stop = call("stop")
        print("stop during turn", bool((stop["active"] or {}).get("turn")), flush=True)
        out, _ = proc.communicate(timeout=210)
        require(proc.returncode == 0, "首批执行异常，请检查 status 与 history")
        first = json.loads(out)
        report("run 1 exited", first)
        require(first["result"] == "closed" and first["done"] == 1, "首批未结案")
        before = call("history")
        blocked = call("run")
        require(
            blocked["result"] == "wait_for_user" and before == call("history"),
            "暂停时产生派发或写入",
        )
        ready = call("resume")
        require(ready["next"]["lines"] == [9, 10], "下一批错误")
        second = call("run")
        require(second["done"] == 2 and second["next"]["lines"] == [11, 12], "第二批或后继错误")
        records = call("results")
        require(
            len(records) == 2
            and [r["batch_id"] for r in records] == [initial["next"]["id"], ready["next"]["id"]],
            "批次重复或跳过",
        )
        require(len(set(r["binding"]["thread"] for r in records)) == 2, "必须新建会话")
        for r in records:
            print(
                r["batch_id"],
                r["binding"]["server_pid"],
                r["binding"]["thread"],
                r["transport"]["turn"],
                r["transport"]["observed"],
                flush=True,
            )
    finally:
        if call("status")["mode"] != "paused":
            call("stop")


if __name__ == "__main__":
    args = argparse.ArgumentParser(description=__doc__)
    args.add_argument("--home", type=Path, required=True)
    args.add_argument("--live", action="store_true", required=True, help="允许真实 Codex 调用")
    sys.stdout.reconfigure(encoding="utf-8")
    run(args.parse_args().home.resolve(strict=True))
