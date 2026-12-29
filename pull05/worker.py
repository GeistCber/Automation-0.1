"""Local-only pull client and active invoker for the very same inventory action."""

import argparse
from contextlib import closing
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

from jobs.inventory import worker
from kernel03.graph import digest, encode, require
from pull05.broker import Broker
from pull05.plan import check_binding
from pull05.scheduler import Scheduler, run_once


def receipt(b, m):
    mode = m["worker_mode"]
    require(
        b.business == "inventory"
        and m["host"] == "local-count"
        and mode in b.seed["definition05"]["local_modes"],
        "未授权该本地执行方式",
    )
    return digest(
        [
            "local-count",
            mode,
            m["event"],
            m["thread"],
            m["generation"],
            b.rt.state()["facts"]["request"],
            m["ack"],
            m["candidate"],
        ]
    )


def invoke(material):
    # Only this fixed executable is permitted. No shell, inherited tokens or task-supplied path.
    command = [sys.executable, "-I", "-S", "-B", "-X", "utf8", str(Path(worker.__file__).resolve())]
    with tempfile.TemporaryDirectory() as scratch:
        proc = subprocess.run(
            command,
            cwd=scratch,
            input=encode(material).encode(),
            capture_output=True,
            timeout=10,
            env={k: os.environ[k] for k in ("SystemRoot", "WINDIR") if k in os.environ},
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    require(proc.returncode == 0 and len(proc.stdout) <= 8192, "盘点进程回执未知，需先对账")
    return json.loads(proc.stdout)


def run(home, event, thread, mode):
    with closing(Broker(home, event)) as b:
        check_binding(b.home, "local-count", thread, b.home)
        m = b.meta()
        require(
            (m["host"], m["thread"]) == ("local-count", thread)
            and mode in b.seed["definition05"]["local_modes"],
            "执行绑定不符",
        )
        if m["phase"] == "ready":
            claim = b.handle("claim", {"event": event}, "local-count", thread, worker_mode=mode)
            view = claim["view"]
            last = view["receipts"][-1]
            ack = dict(
                instance=view["instance"],
                revision=view["revision"],
                previous_executor=view["previous_executor"],
                last_batch=last["batch_id"],
                last_effect=last["effect_id"],
                stop_reason=view["last_stop"]["reason"],
                next_batch=view["batches"][-1]["id"],
            )
            args = {"event": event, "token": claim["token"]}
            request = b.handle("confirm", {**args, "ack": ack}, "local-count", thread)
            material = json.loads(request["work"].splitlines()[-1])
            answer = invoke(material) if mode == "invoke" else worker.compute(material)
            args["token"] = request.get("submit_token", args["token"])
            b.handle("submit", {**args, "answer": answer}, "local-count", thread)
            m = b.meta()
        require(
            m["phase"] in ("submitted", "checking", "review", "closed")
            and m.get("worker_mode") == mode,
            "已停止、仍在途或状态未知，需先对账",
        )
        proof = receipt(b, m)
        b.verify(thread, proof)
        b.audit()
        return {
            "event": event,
            "mode": mode,
            "executor": "local-count",
            "phase": b.meta()["phase"],
            "candidate": m["candidate"],
            "receipt": proof,
        }


def listen(home, thread, mode, duration):
    """Wait for one local action. A restarted listener also finds acknowledged, unfinished work."""
    from pull05.relay import deliver
    from pull05.plan import active

    require(0 < duration <= 86400, "监听时长须大于零且不超过一天")
    check_binding(home, "local-count", thread, home)
    deadline = time.monotonic() + duration
    with Scheduler(home) as q:
        try:
            while True:
                q.presence(thread, "online", ttl=15)
                run_once(home, target=thread)
                slot = q.db.execute(
                    "SELECT event FROM slots WHERE target=? AND local=1", (thread,)
                ).fetchone()
                if slot:
                    event = slot[0]
                    row = q.get(event)
                    p = row["payload"]
                    require(
                        p.get("kind") == "pull"
                        and p.get("host") == "local-count"
                        and p.get("thread") == thread,
                        "非本机盘点工作单，拒绝处理",
                    )
                    if row["hold"]:
                        return {"status": "held", "event": event}
                    if row["state"] == "uncertain":
                        d = active(home, p["name"])
                        require(mode in d.get("local_modes", []), "本地交付方式未授权")
                        delivery = deliver(home, event, None)["delivery"]
                        if not isinstance(delivery, dict):
                            return {"event": event, "status": delivery}
                    return run(home, event, thread, mode)
                left = deadline - time.monotonic()
                if left <= 0:
                    return {"status": "idle"}
                time.sleep(min(left, 0.5))
        finally:
            q.presence(thread, "offline")


def main(argv):
    p = argparse.ArgumentParser(description="本地盘点程序，完成后停在人工复核")
    p.add_argument("--mode", required=True, choices=("invoke", "pull"))
    p.add_argument("--home", required=True, type=Path)
    selector = p.add_mutually_exclusive_group(required=True)
    selector.add_argument("--event")
    selector.add_argument("--listen", type=float, metavar="SECONDS")
    p.add_argument("--thread", required=True)
    args = p.parse_args(argv)
    try:
        if args.listen is not None:
            return listen(args.home, args.thread, args.mode, args.listen)
        return run(args.home, args.event, args.thread, args.mode)
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError("子进程未返回，保留在途状态，先对账") from exc
