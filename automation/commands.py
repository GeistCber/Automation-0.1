"""Operations behind the command line, independent of argument parsing."""

import json
import sys
import time
from argparse import Namespace
from contextlib import closing
from pathlib import Path

from kernel03.graph import digest, require
from pull05 import mcp
from pull05.broker import Broker, create
from pull05.delivery import notice
from pull05.dispatch import follow, issue, notification_key
from pull05.events import Inbox
from pull05.monitor import arm, watch
from pull05.plan import active, options, preflight
from pull05.session import session, tools


def list_jobs(home: Path) -> list[dict]:
    """List summaries without exposing claim or review tokens."""
    rows = []
    for file in sorted(home.glob("native05-*.sqlite3")):
        event = file.stem.removeprefix("native05-")
        with closing(Broker(home, event)) as broker:
            m = broker.meta()
            rows.append(
                {
                    "event": event,
                    "host": m["host"],
                    "phase": m["phase"],
                    "batch": broker.seed["base"]["batch"]["id"],
                    "claims": m["claims"],
                    "candidate": m.get("candidate", "")[:12],
                }
            )
    return rows


def serve_agent(home: Path, args: Namespace):
    """Read one JSON packet or start the stdio MCP session."""
    require(args.host and not args.thread, "访客不能自报会话 ID")
    handler = tools(home, args.host)
    if args.op == "mcp":
        return mcp.serve(handler)
    packet = json.loads(
        sys.stdin.buffer.read(65537).decode("utf-8-sig"), object_pairs_hook=mcp._unique
    )
    return mcp.call(handler, packet["name"], packet["arguments"])


def emit(home: Path, args: Namespace) -> str:
    """Record the event with the digest of its approved definition, if present."""
    require(args.key and args.host and args.thread, "需要唯一业务键和指定原生会话")
    require(not args.key.startswith(("scheduled/", "resume/", "verified/")), "保留的内部事件键")
    require(not args.local_outbox or args.plan, "创建本地待办须指定 --plan")
    require(not args.plan or not args.send or args.local_outbox, "定义式派发须使用 --local-outbox")
    require(args.trigger != "result", "前序结果只能通过 verify 触发")
    payload = {"host": args.host, "thread": args.thread, "instruction": args.text}
    kwargs = {}
    if args.plan:
        definition = active(home, args.plan)
        preflight(definition, args.host, args.trigger, args.remaining)
        payload["definition"] = digest(definition)
        kwargs = options(definition)
    with Inbox(home / "inbox05.sqlite3") as box, box.atomic():
        event = box.put(args.key, args.trigger, payload, due=args.due)
        create(home, args.host, args.thread, instruction=args.text, event=event, **kwargs)
    return event


def wait_until_due(home: Path, event: str) -> None:
    """Release the database handles before sleeping until the ticket is due."""
    require(event, "需要已登记事件")
    with Inbox(home / "inbox05.sqlite3") as box, closing(Broker(home, event)) as broker:
        ticket = notification_key(box, broker)
        remaining = box.get(ticket)["due"] - time.time()
    if remaining > 0:
        time.sleep(remaining)


def deliver(home: Path, event: str, args: Namespace) -> dict:
    """Arm any requested stop observer before the first delivery attempt."""
    require(event, "需指定事件")
    require(not (args.stop_channel == "hook" and args.watch_seconds), "单独钩子模式禁止启动观察器")
    if args.watch_seconds or args.probe_seconds or args.stop_channel or args.review_only:
        with closing(Broker(home, event)) as broker:
            m = broker.meta()
            if args.desktop_outbox:
                require(m["host"] == "codex" and args.thread == m["thread"], "定向消息目标不符")
            eligible = m["phase"] == "ready" and m["notify"] == "pending" and not broker.blocked()
        if eligible:
            arm(
                home,
                event,
                probe_seconds=args.probe_seconds,
                codex_home=args.codex_home,
                channel=args.stop_channel,
                review_only=args.review_only,
                desktop_source=session("codex") if args.desktop_outbox else None,
            )
    result = issue(
        home,
        event,
        desktop_target=args.thread if args.desktop_outbox else None,
        remaining=args.remaining,
        local_outbox=args.local_outbox,
    )
    if (
        args.desktop_outbox
        and isinstance(result["delivery"], dict)
        and result["delivery"].get("status") == "desktop_pending"
    ):
        result["message"] = notice(event)
    if args.watch_seconds and isinstance(result["delivery"], dict):
        result["watch"] = watch(home, event, args.watch_seconds)
    return result


def _verify(home: Path, broker: Broker, args: Namespace) -> dict:
    """Reconcile a confirmed delivery before requesting any follow-up."""
    require(
        not args.then_host or not broker.seed.get("definition05"),
        "定义式后继需先批准并通过 relay finish 触发",
    )
    result = broker.verify(args.thread, args.turn or "")
    with Inbox(home / "inbox05.sqlite3") as box:
        ticket = notification_key(box, broker)
        entry = box.get(ticket)
        if entry and entry["state"] == "uncertain":
            box.reconcile(ticket, entry["attempt"], "delivered", args.turn)
    if args.then_host:
        require(args.then_thread and args.text and args.send, "后续任务需绑定目标、说明及 --send")
        result["follow"] = follow(
            home, broker, args.then_host, args.then_thread, args.text, remaining=args.remaining
        )
    return result


def inspect_or_control(home: Path, event: str, args: Namespace) -> dict:
    """Use a single broker for the requested control operation or report."""
    with closing(Broker(home, event)) as broker:
        if args.op == "hook-spec":
            from pull05.hook import specification

            return specification(home, broker.meta())
        if args.op in ("pause", "correct", "resume"):
            return broker.control(args.op, text=args.text, host=args.host, thread=args.thread)
        if args.op == "verify":
            return _verify(home, broker, args)
        if args.op == "decide":
            return broker.decide(args.token, args.choice)
        reviewer = None
        if args.op in ("report", "resolve-issue"):
            from jobs.reports import REPORTS

            if broker.seed.get("package05"):
                broker.ensure_package()
            reviewer = getattr(broker.adapter, "reviewer", REPORTS.get(broker.business))
            if args.op == "resolve-issue":
                require(reviewer, "当前业务未登记疑点复核")
                return reviewer.resolve(broker, args.token, args.issue, args.text)
        out = broker.status()
        if args.op in ("report", "audit"):
            m = broker.meta()
            out.update(
                audit=broker.audit(),
                stop_evidence=broker.stop_evidence(),
                flow=broker.rt.state()["flow"],
                thread=m["thread"],
                candidate=m.get("candidate"),
                ack=m.get("ack"),
                turn=m.get("turn"),
            )
            if m.get("answer"):
                out["answer"] = m["answer"]
            if reviewer:
                out.update(reviewer.supplement(broker, m))
            if m["phase"] == "review" and args.op == "report":
                out["review_token"] = broker.rt.state()["entry"]
        return out
