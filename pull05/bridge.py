"""A durable, targeted native outbox. No launch, account fallback or unverified redelivery."""

import argparse
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import sys
import time

from kernel03.graph import digest, require
from pull05 import hook, native_proof, plan, relay
from pull05.broker import Broker, dbpath
from pull05.codex_stop import resolve
from pull05.delivery import signal
from pull05.messages import UUID, packet
from pull05.scheduler import Scheduler, attached_online, is_online, run_once


def _eligible(b, m):
    d = b.seed.get("definition05", {})
    require(
        d.get("native") is True
        and m.get("schedule_attempt")
        and m["notify"] == "mailbox"
        and not b.blocked()
        and m["phase"] == "ready",
        "缺少可投递的原生队列工作单",
    )
    b.check_schedule(m)
    plan.check_binding(b.home, m["host"], m["thread"], b.home)
    b.check_budget(m)
    b.check_material()
    return d


def _codex(thread, root, source, project):
    require(
        root
        and project
        and UUID.fullmatch(source or "")
        and source != thread
        and source == os.environ.get("CODEX_THREAD_ID")
        and os.environ.get("CODEX_HOME")
        and Path(os.environ["CODEX_HOME"]).resolve(strict=True)
        == root.absolute()
        == root.resolve(strict=True)
        and not any(
            os.environ.get(k) for k in ("OPENAI_API_KEY", "CODEX_API_KEY", "OPENAI_BASE_URL")
        ),
        "需明确授权的来源、目标项目及当前登录区",
    )
    path = resolve(thread, root)
    require(path.is_relative_to(root / "sessions"), "原生目标会话未在活动区")
    with path.open("rb") as f:
        meta = json.loads(f.readline())["payload"]
    require(
        meta["id"] == thread
        and meta["originator"] == "Codex Desktop"
        and meta["model_provider"] == "openai"
        and Path(meta["cwd"]).resolve(strict=True) == project.resolve(strict=True),
        "目标工作区或客户端不符",
    )
    return path


def _sidecar(home, thread):
    file = home / "sidecar05.sqlite3"
    require(
        file.is_file() and file.resolve() == file and file.stat().st_nlink == 1,
        "未启用独立测试 Sidecar",
    )
    with closing(sqlite3.connect(file.as_uri() + "?mode=ro", uri=True)) as db:
        require(
            db.execute("SELECT thread,phase FROM app").fetchall() == [(thread, "listening")],
            "反重力专用通道未在线",
        )
    return (
        Path.home()
        / ".gemini/antigravity/brain"
        / thread
        / ".system_generated/logs/transcript.jsonl"
    )


def take(home, event, host, thread, *, root=None, source=None, project=None):
    """One-use output. Losing the handoff requires reconciliation, never a second send."""
    with closing(Broker(home, event)) as b, b.transaction(check_package=True) as m:
        _eligible(b, m)
        require(attached_online(b.sql, thread), "接收端状态已过期或忙碌")
        require(
            (m["host"], m["thread"]) == (host, thread) and "native_link" not in m,
            "通道不符或已尝试通知，请先核对原窗",
        )
        if host == "codex":
            path = _codex(thread, root, source, project)
        else:
            require(host == "antigravity" and not any((source, project, root)), "非法目标")
            if not hook.registered_stop(b.home, m):
                return {"status": "stop_hook_needed", "event": event, "generation": m["generation"]}
            path = _sidecar(b.home, thread)
        prompt = packet(b, m)
        link = {
            "host": host,
            "thread": thread,
            "generation": m["generation"],
            "path": str(path),
            "attempt": m["schedule_attempt"],
            "prompt_hash": digest(prompt),
            "source": source,
            "client_python": Path(sys.executable).as_posix(),
            "client_app": (Path(__file__).resolve().parents[1] / "automation05.py").as_posix(),
            "started": time.time(),
            **native_proof.pin(path),
        }
        m["native_link"] = link
        if host == "antigravity":
            link["hook_python"] = sys.executable
            b.log("stop_config_matched", generation=m["generation"])
        m["watch"] = {
            **{k: link[k] for k in ("host", "thread", "generation", "path", "offset")},
            "channel": "bridge",
            "since": link["started"],
        }
        b.log("native_outbox", host=host, generation=m["generation"], message=link["prompt_hash"])
    if host == "codex":
        return {"event": event, "thread": thread, "message": prompt, "status": "desktop_pending"}
    return {"event": event, "status": signal(home, "native/" + event + "/" + str(m["generation"]))}


def consume(home, thread, key):
    """Called by the pre-bound Antigravity Sidecar. A crash after this point is uncertain."""
    _, event, gen = key.split("/")
    with closing(Broker(home, event)) as b, b.transaction(check_package=True) as m:
        _eligible(b, m)
        link, prompt = _bound(b, m)
        require(attached_online(b.sql, thread), "目标已离线、忙碌或报到过期")
        require(
            m["host"] == "antigravity"
            and thread == m["thread"]
            and str(m["generation"]) == gen
            and not link.get("attempted")
            and 0 <= time.time() - link["started"] <= 120
            and hook.registered_stop(b.home, m)
            and all(link[k] == v for k, v in native_proof.pin(link["path"]).items()),
            "通知失效、已发送或目标会话出现新活动",
        )
        link["attempted"] = True
        b.log("native_sending", generation=m["generation"])
        return prompt


def _bound(b, m):
    link = m.get("native_link")
    prompt = packet(b, m)
    require(
        link
        and all(link[k] == m[k] for k in ("host", "thread", "generation"))
        and link["prompt_hash"] == digest(prompt)
        and link["attempt"] == m["schedule_attempt"],
        "原生通知与领取不匹配",
    )
    return link, prompt


def check_active(b, m):
    link, prompt = _bound(b, m)
    require(m["host"] == "codex" or link.get("attempted"), "专用入口尚未发出")
    turn = native_proof.observe(link, prompt)
    if m["phase"] == "ready":
        link["turn"] = m["watch"]["turn"] = turn
        b.log("native_observed", generation=m["generation"], turn=turn)
    require(link.get("turn") == turn, "在途轮次变化")


def _retained(b, m, link):
    return (
        m["phase"] in ("submitted", "checking")
        and m.get("candidate")
        and not m.get("lease")
        and b.interrupted_submission(m, link.get("turn"))
    )


def check_answer(b, m):
    link, prompt = _bound(b, m)
    reader = native_proof.interrupted_receipt if _retained(b, m, link) else native_proof.observe
    turn = reader(link, prompt, m["candidate"])
    require(turn == link.get("turn"), "候选不属于当前轮次")
    return turn


def reconcile(home, event):
    """A completed conversation with no stored candidate remains held for investigation."""
    with closing(Broker(home, event)) as b:
        m = b.meta()
        if m["phase"] in ("paused", "review", "closed"):
            b.audit()
            if m["phase"] == "review" and b.output and not m.get("comparison"):
                b.output.compare_and_record(b)
            return {"status": m["phase"], "event": event}
        link, prompt = _bound(b, m)
        retained = _retained(b, m, link)
        if m["host"] == "codex" and not retained:
            turn = native_proof.interruption(link, prompt)
            if turn:
                b.native_stop(
                    m["thread"],
                    m["generation"],
                    {
                        "source": "codex.turn_aborted",
                        "reason": "interrupted",
                        "turn": turn,
                        "received": time.time(),
                    },
                )
                return {"status": b.meta()["phase"], "event": event}
        try:
            turn = check_answer(b, m) if retained else native_proof.completed(link, prompt)
        except ValueError:
            if retained:
                return {"status": "retained_unverified", "redeliver": False, "event": event}
            return {"status": "pending_or_unmatched", "event": event, "phase": m["phase"]}
        if m["phase"] not in ("submitted", "checking"):
            with b.transaction() as current:
                if current == m and not link.get("unknown"):
                    current["native_link"]["unknown"] = True
                    b.log("native_result_unknown", generation=m["generation"], turn=turn)
            return {"event": event, "status": "ended_without_receipt", "redeliver": False}
        b.verify(m["thread"], turn)
        if b.output:
            b.output.compare_and_record(b)
        return {"status": "review", "event": event, "turn": turn, "candidate": m["candidate"]}


def close_batch(home, event, candidate):
    """Only an operator-approved candidate can create the next durable queue event."""
    from pull05.ownership import merge

    with closing(Broker(home, event)) as b:
        require(b.seed.get("definition05", {}).get("native"), "仅处理原生定义")
        saved = merge(b, candidate)
        m = b.meta()
    child = relay.finish(home, event)
    return {
        **saved,
        "event": event,
        "batch": m["answer"]["batch"],
        "next": child,
        "state": "queued" if child else "copy_complete",
    }


def pump(home, host, thread, *, remaining=None, expected=None, **binding):
    """Process one target. An existing slot survives a restart and never causes a blind resend."""
    plan.check_binding(home, host, thread, home)
    results = run_once(home, target=thread, event=expected)
    for item in results:
        if item["status"] == "route_unavailable" and item["event"] == expected:
            return item
    with Scheduler(home) as q:
        event = q.local_event(thread)
        if event is None:
            return {"status": "no_active_mail"}
        require(not expected or expected == event, "目标忙碌，禁止取走其它工作单")
        row = q.get(event)
        p = row["payload"]
        require(
            p.get("kind") == "pull"
            and p.get("host") == host
            and p.get("thread") == thread
            and plan.queued_definition(home, p).get("native"),
            "通道未获授权",
        )
        if row["hold"]:
            return {"status": "held"}
        present = q.read_presence(thread)
    if row["state"] == "uncertain":
        if not is_online(present):
            return {"status": "offline_or_busy"}
        delivery = relay.deliver(home, event, remaining)["delivery"]
        if not isinstance(delivery, dict):
            return {"event": event, "status": delivery}
    with closing(Broker(home, event)) as b:
        b.ensure_package()
        definition = b.seed["definition05"]
        require(digest(definition) == p["plan"], "原生工作单与排队定义不符")
        m = b.meta()
    if m.get("native_link"):
        return reconcile(home, event)
    if m["phase"] == "ready" and m["notify"] == "pending" and m["generation"] > 1:
        # Only an explicit resume can open this generation. Retain the original queue slot.
        from pull05.dispatch import issue

        if not is_online(present):
            return {"status": "offline_or_busy"}
        sent = issue(home, event, remaining=remaining, local_outbox=True)["delivery"]
        if not isinstance(sent, dict):
            return {"event": event, "status": sent}
        with closing(Broker(home, event)) as b:
            m = b.meta()
    if m["phase"] != "ready" or m["notify"] != "mailbox":
        return {"event": event, "status": m["phase"]}
    if not is_online(present):
        return {"status": "offline_or_busy"}
    plan.preflight(
        definition,
        host,
        row["trigger"] if m["generation"] == 1 else "manual",
        remaining,
    )
    return take(home, event, host, thread, **binding)


def _chain_row(home, queue, first, event, parents):
    """Follow only the named root's next hop, including after a process restart."""
    row = queue.get(event)
    p = row["payload"]
    root = queue.get(first) if parents else row
    origin = root["payload"]
    require(
        event not in parents
        and root["parent"] is None
        and row["parent"] == (parents[-1] if parents else None)
        and p.get("kind") == "pull"
        and p["plan"] == origin["plan"],
        "工作单不属于本次授权流程",
    )
    # Inspect the frozen record without choosing a default or loading an extension
    # just to display an unmaterialized order. Legacy chains retain their two-hop cap.
    index = len(parents)
    d = plan.frozen_definition(home, origin) if "routes" in origin or "stage" in origin else {}
    if not plan.sequence_pin(d):
        require(index < 2, "检测到意外的后继事件")
        return row
    thread = row["target"] if "host_handoff" in d else origin["thread"]
    plan.check_session(d, p, index, thread)
    more = index + 1 < len(d["sequence"])
    decision = row["decision"]
    require(
        p["thread"] == row["target"]
        and p["name"] == row["scope"]
        and p.get("package05") == origin.get("package05")
        and p.get("flow_hash") == origin.get("flow_hash")
        and (
            not decision
            or (
                row["state"] == "delivered"
                and decision["outcome"] in ("accepted", "stop")
                and bool(row["child"]) == (more and decision["outcome"] == "accepted")
            )
        ),
        "连续批次、绑定或路由不符",
    )
    if parents:
        prior = queue.get(parents[-1])
        require(
            row["trigger"] == "result" and prior["child"] == event,
            "前序决定与后继不符",
        )
        plan.check_result(prior["decision"], p, prior["attempt"])
    return row


def supervise(home, first, *, seconds, remaining=None):
    """Advance one already-bound chain; never create or select a desktop or infer approval."""
    require(0 < seconds <= 3600, "限定本次观察时长")
    end = time.monotonic() + seconds
    event = first
    parents = []
    while True:
        with Scheduler(home) as q:
            row = _chain_row(home, q, first, event, parents)
            p = row["payload"]
            if row["hold"]:
                return {"event": event, "status": "held"}
            if row["decision"]:
                if row["child"]:
                    parents.append(event)
                    event = row["child"]
                    continue
                return {
                    "event": event,
                    "status": "complete" if row["decision"]["outcome"] == "accepted" else "held",
                }
        needs_delivery = row["state"] != "delivered"
        if not needs_delivery:
            with closing(Broker(home, event)) as b:
                m = b.meta()
                require(
                    b.seed["definition05"].get("native")
                    and p["plan"] == digest(b.seed["definition05"]),
                    "原生定义不匹配",
                )
                if m["phase"] == "closed":
                    if b.rt.state()["facts"]["decision"] == "reject":
                        relay.finish(home, event)
                        return {"status": "rejected", "event": event}
                    closed = close_batch(home, event, m["candidate"])
                    if not closed["next"]:
                        return closed
                    parents.append(event)
                    event = closed["next"]
                    continue
                needs_delivery = m["phase"] == "ready" and not m.get("native_link")
        if needs_delivery:
            with Scheduler(home) as q:
                if not q.route_ready(row, local=True):
                    return {"event": event, "status": "route_unavailable"}
                live = q.read_presence(p["thread"])
            if p["host"] != "antigravity":
                return {"event": event, "status": "desktop_connector_needed"}
            # Only the already registered Sidecar can receive a successor.
            if not is_online(live):
                return {"event": event, "status": "offline_or_busy"}
            _sidecar(home, p["thread"])
            progress = pump(home, p["host"], p["thread"], expected=event, remaining=remaining)
            if progress["status"] not in (
                "pending",
                "sending",
                "sent_unconfirmed",
                "pending_or_unmatched",
            ):
                return progress
        else:
            progress = reconcile(home, event)
            if progress["status"] != "pending_or_unmatched":
                return progress
        if time.monotonic() >= end:
            return {"event": event, "status": "unresolved", "redeliver": False}
        time.sleep(min(1, max(0, end - time.monotonic())))


def trace(home, first):
    """A redacted receipt trail. No prompts, personal paths, model input or tokens."""
    from pull05.ownership import result

    chain = []
    parents = []
    event = first
    with Scheduler(home) as q:
        while event:
            row = _chain_row(home, q, first, event, parents)
            p = row["payload"]
            out = {
                "event": event[:12],
                "trigger": row["trigger"],
                "queue": row["state"],
                "attempt": (row["attempt"] or "")[:12],
                "host": p["host"],
                "thread": p["thread"][:12],
                "plan": p["name"],
                "definition": p["plan"][:12],
                "hold": row["hold"],
                "parent": (row["parent"] or "")[:12],
                "successor": (row["child"] or "")[:12],
                **({"package05": p["package05"]} if "package05" in p else {}),
            }
            if dbpath(home, event).exists():
                with closing(Broker(home, event)) as b:
                    b.audit()
                    m = b.meta()
                    d = b.seed["definition05"]
                    require(
                        digest(d) == p["plan"]
                        and d.get("native")
                        and row["attempt"] == m["schedule_attempt"]
                        and (
                            "host_handoff" not in d
                            or (m["host"], m["thread"]) == (p["host"], row["target"])
                        ),
                        "调度与业务绑定不符",
                    )
                    out.update(
                        version=d["version"],
                        batch=b.seed["base"]["batch"]["id"],
                        turn=m.get("native_link", {}).get("turn", "")[:12],
                        generation=m["generation"],
                        phase=m["phase"],
                        claims=m["claims"],
                        candidate=m.get("candidate", "")[:12],
                        comparison=m.get("comparison", "")[:12],
                        decision=b.rt.state()["facts"].get("decision"),
                        blocked=b.blocked(),
                        events=[
                            dict(kind=k, at=at)
                            for k, at in b.sql.execute("SELECT kind,at FROM delivery ORDER BY seq")
                        ],
                    )
                    if m.get("merged"):
                        out["receipt"] = result(b)["receipt"][:12]
            else:
                with closing(plan._db(home)) as db:
                    ver = db.execute(
                        "SELECT version FROM plans WHERE name=? AND hash=?", (p["name"], p["plan"])
                    ).fetchone()
                require(ver, "定义记录不存在")
                out.update(version=ver[0], phase="not_materialized", claims=0)
            chain.append(out)
            parents.append(event)
            event = row["child"]
    return {"chain": chain}


def main(argv):
    p = argparse.ArgumentParser(description="原生已有会话的队列交接，仅使用明确绑定的入口")
    p.add_argument("op", choices=("pump", "reconcile", "close", "supervise", "trace"))
    p.add_argument("--home", required=True, type=Path)
    p.add_argument("--event")
    p.add_argument("--host", choices=("codex", "antigravity"))
    p.add_argument("--thread")
    p.add_argument("--candidate")
    p.add_argument("--source")
    p.add_argument("--root", type=Path)
    p.add_argument("--project", type=Path)
    p.add_argument("--remaining", type=float)
    p.add_argument("--seconds", type=float, default=120)
    a = p.parse_args(argv)
    if a.op == "trace":
        return trace(a.home, a.event)
    if a.op == "close":
        return close_batch(a.home, a.event, a.candidate)
    if a.op == "supervise":
        return supervise(a.home, a.event, seconds=a.seconds, remaining=a.remaining)
    if a.op == "reconcile":
        return reconcile(a.home, a.event)
    require(a.event, "必须明确指定本次待办")
    return pump(
        a.home,
        a.host,
        a.thread,
        remaining=a.remaining,
        root=a.root,
        source=a.source,
        project=a.project,
        expected=a.event,
    )
