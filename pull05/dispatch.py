"""Deliver local mail or a native notification under the same reservation rules."""

from contextlib import closing
from pathlib import Path

from kernel03.graph import require
from pull05.broker import Broker, create
from pull05.delivery import codex_queue, require_listener, signal
from pull05.messages import notice
from pull05.occupancy import reserve_thread
from pull05.events import Inbox
from pull05.ownership import unavailable
from pull05.plan import check_binding, preflight
from pull05.session import session


def notification_key(box: Inbox, b: Broker) -> str:
    """Use a new ticket only for a generation opened by an explicit resume."""
    m = b.meta()
    if m["generation"] == 1:
        return m["event"]
    return box.put(
        "resume/" + m["event"] + "/" + str(m["generation"]),
        "manual",
        {"event": m["event"], "host": m["host"], "thread": m["thread"]},
    )


def wake(home: Path, event: str, *, desktop_target: str | None = None) -> dict:
    """Notify a pre-bound legacy session without falling back for plan-based jobs."""

    def send(host, thread, eid):
        source = broker.meta().get("watch", {}).get("desktop_source")
        if desktop_target is not None or source:
            require(
                host == "codex"
                and thread == desktop_target
                and source
                and source == session("codex"),
                "定向消息来源或目标不匹配",
            )
            return {"status": "desktop_pending", "thread": thread}
        if host == "codex":
            return codex_queue(thread, eid, home)
        require_listener(home, thread)
        status = signal(home, eid, generation=broker.meta()["generation"])
        return {"status": "sidecar_queued" if status == "pending" else status}

    with closing(Broker(home, event)) as broker:
        require(not broker.seed.get("definition05"), "定义式工作单禁止回退默认客户端")
        return broker.notify(send)


def issue(
    home: Path,
    event: str,
    *,
    desktop_target: str | None = None,
    remaining: float | None = None,
    local_outbox: bool = False,
    schedule_attempt: str | None = None,
) -> dict:
    """Reserve the target before delivery. Never retry an ambiguous external send."""
    with Inbox(home / "inbox05.sqlite3") as box, closing(Broker(home, event)) as b:
        if b.blocked() or b.meta()["phase"] != "ready":
            return {"event": event, "delivery": "suppressed"}
        definition = b.seed.get("definition05")
        if definition:
            m = b.meta()
            require(local_outbox, "声明式工作单须选择 --local-outbox，禁止回退默认客户端")
            b.check_schedule(m, initial=schedule_attempt)
            require(m["claims"] < b.rules["max_claims"], "已达领取上限，禁止继续投递")
            check_binding(home, m["host"], m["thread"])
            trigger = "manual" if m["generation"] > 1 else box.get(event)["trigger"]
            preflight(definition, m["host"], trigger, remaining)
            b.ensure_package()
            b.check_budget(m)
        else:
            require(not local_outbox, "本地受限入口需要定义快照")
        if unavailable(b):
            return {"event": event, "delivery": "suppressed"}
        if not reserve_thread(box, home, b.meta()):
            return {"event": event, "delivery": "busy_deferred"}
        ticket = notification_key(box, b)
        if local_outbox:
            with box.atomic():
                if not box.take(ticket):
                    return {"event": event, "delivery": "deferred_or_already_dispatched"}
                delivery = b.notify(
                    lambda host, thread, eid: {"status": "mailbox", "event": eid},
                    schedule_attempt=schedule_attempt,
                )
                require(delivery["status"] == "mailbox", "投递未完成，需对账")
                return {
                    "event": event,
                    "ticket": ticket,
                    "delivery": delivery,
                    "message": notice(event),
                }
        if not box.take(ticket):
            return {"event": event, "delivery": "deferred_or_already_dispatched"}
        return {
            "event": event,
            "ticket": ticket,
            "delivery": wake(home, event, desktop_target=desktop_target),
        }


def follow(
    home: Path,
    parent: Broker,
    host: str,
    thread: str,
    instruction: str,
    *,
    remaining: float | None = None,
) -> dict:
    """Schedule a legacy follow-up check. Defined plans advance only after merge."""
    m = parent.meta()
    require(m["phase"] == "review" and not parent.blocked(), "前序本地验收未完成")
    definition = parent.seed.get("definition05")
    require(not definition, "定义式工作单在批准合入后调用 relay finish，不并发重领同一范围")
    source = {
        "event": m["event"],
        "candidate": m["candidate"],
        "host": m["host"],
        "scope": "local_checks_only",
        "batch": m["answer"]["batch"],
    }
    with Inbox(home / "inbox05.sqlite3") as box:
        event = box.put(
            "verified/" + m["event"],
            "result",
            {"predecessor": source, "host": host, "thread": thread, "instruction": instruction},
        )
    create(
        home,
        host,
        thread,
        instruction=instruction,
        event=event,
        predecessor=source,
        business=parent.business,
    )
    return issue(home, event, remaining=remaining)
