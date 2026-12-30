"""Link the persistent scheduler to an explicitly bound local pull mailbox."""

import argparse
import json
import time
from contextlib import closing
from pathlib import Path

from kernel03.graph import digest, encode, require
from pull05.material import MaterialBudget
from pull05.publication import IncompleteOrder
from pull05.packages import Unavailable
from pull05 import queued_flow
from pull05.broker import Broker, create, dbpath
from pull05.events import Inbox
from pull05.plan import (
    active,
    check_binding,
    check_result,
    check_session,
    options,
    preflight,
    queued_definition,
    routes,
    sequence_pin,
    stage_for,
)
from pull05.scheduler import Scheduler


def schedule(home, key, name, host, thread, trigger, *, due=None, instruction=""):
    require(type(instruction) is str and len(instruction) <= 180, "要求过长")
    d = active(home, name)
    require(trigger in d["events"] and host in d["allowed_hosts"], "定义未授权事件或执行者")
    check_binding(home, host, thread)
    payload = {
        "kind": "pull",
        "name": name,
        "plan": digest(d),
        "host": host,
        "thread": thread,
        "instruction": instruction,
    }
    if "sequence" in d:
        targets = routes(home, d)
        require(
            host == d["sequence"][0]["host"] and thread == targets[0],
            "禁止跳过前序或换绑队列",
        )
        payload.update(routes=targets, stage=0)
    with Scheduler(home) as q:
        return queued_flow.enqueue(q, key, trigger, payload, d, due)


def _stage(home, row, d):
    p = row["payload"]
    idx = p.get("stage")
    require(
        type(idx) is int
        and 0 <= idx < len(d["sequence"])
        and (idx == 0) == (row["parent"] is None)
        and (idx == 0) == (row["trigger"] != "result")
        and p.get("kind") == "pull"
        and p["name"] == d["name"] == row["scope"]
        and p["plan"] == digest(d)
        and p.get("routes") == routes(home, d)
        and p["host"] == d["sequence"][idx]["host"]
        and p["thread"] == p["routes"][idx] == row["target"],
        "批次或路由变化",
    )
    if sequence_pin(d):
        check_session(d, p, idx, row["target"])
    return idx


def _predecessor(home, q, row, d):
    if "sequence" not in d:
        require(row["parent"] is None, "无后继授权")
        return None
    p = row["payload"]
    idx = _stage(home, row, d)
    if idx == 0:
        return None
    from pull05.ownership import result

    prior = q.get(row["parent"])
    require(
        _stage(home, prior, d) == idx - 1
        and prior["child"] == row["event"]
        and prior["state"] == "delivered"
        and prior["payload"].get("package05") == p.get("package05")
        and prior["payload"].get("flow_hash") == p.get("flow_hash"),
        "没有同一流程的批准记录",
    )
    decision = prior["decision"]
    check_result(decision, p, prior["attempt"])
    with closing(Broker(home, row["parent"])) as b:
        b.audit()
        m = b.meta()
        stored = result(b)
        require(
            m["host"] == d["sequence"][idx - 1]["host"]
            and m["thread"] == p["routes"][idx - 1]
            and m["schedule_attempt"] == prior["attempt"]
            and digest(b.seed["definition05"]) == p["plan"]
            and (b.seed.get("predecessor") or {}).get("event") == prior["parent"]
            and stage_for(d, b.seed.get("predecessor")) == idx - 1
            and not b.blocked()
            and m["phase"] == "closed"
            and stored["receipt"] == p["receipt"] == decision["evidence"]
            and b.rt.state()["facts"]["decision"] == "approve",
            "前序回执不匹配",
        )
        if sequence_pin(d):
            require(b.seed["package05"] == p["package05"], "前序执行版本不符")
            prior_content = b.adapter.handoff_for(b.seed, stored["answer"])
            prior_content = dict(prior_content, stage=idx - 1)
        else:
            prior_content = b.adapter.handoff_result(stored["answer"])
        return {
            **prior_content,
            "event": m["event"],
            "host": m["host"],
            "candidate": m["candidate"],
            "receipt": stored["receipt"],
        }


def sequence_inputs(home: Path, event: str):
    """Resolve one pending batch for read-only preparation, without reserving or sending it."""
    from jobs.registry import adapter_for
    from pull05 import packages
    from pull05.plan import rules_for

    with Scheduler(home) as queue:
        row = queue.get(event)
        p = row["payload"]
        d = queued_definition(home, p)
        require(
            sequence_pin(d)
            and not row["hold"]
            and row["state"] in ("pending", "uncertain")
            and row["trigger"] in d["events"],
            "仅可准备已排队且未暂停的连续批次",
        )
        parent = _predecessor(home, queue, row, d)
        adapter = adapter_for(d["business"])
        packages.bind(adapter, rules_for(d), p["package05"])
        return adapter, d, parent


def _receipt(home, row):
    """A committed mailbox write can be acknowledged after the sender crashes."""
    event = row["event"]
    if not dbpath(home, event).is_file():
        return False
    with closing(Broker(home, event)) as b:
        m = b.meta()
        p = row["payload"]
        require(
            m.get("schedule_attempt") == row["attempt"]
            and digest(b.seed["definition05"]) == p["plan"]
            and (m["host"], m["thread"], m["generation"]) == (p["host"], p["thread"], 1),
            "投递回执与当前尝试不符，需人工对账",
        )
        expected = {"generation": 1, "event": event, "attempt": row["attempt"], "status": "mailbox"}
        matches = [
            json.loads(log[0])
            for log in b.sql.execute("SELECT detail FROM delivery WHERE kind='notification'")
        ]
        if m["notify"] == "pending" and not matches:
            return False
        require(m["notify"] == "mailbox" and matches == [expected], "投递回执不唯一，需人工对账")
        if "host_handoff" in b.seed["definition05"]:
            b.check_schedule(m, initial=row["attempt"])
        return True


def _wait(home, q, row, error):
    """After inbox rollback, record a failed admission only against the same live attempt."""
    event = row["event"]
    with q.box.atomic():
        current = q.get(event)
        if (
            current["hold"]
            or current["state"] != "uncertain"
            or current["attempt"] != row["attempt"]
            or current["payload"] != row["payload"]
        ):
            return
        if isinstance(error, MaterialBudget) and not dbpath(home, event).exists():
            p = row["payload"]
            evidence = encode(
                dict(
                    kind="material_budget",
                    event=event,
                    attempt=row["attempt"],
                    plan=p["plan"],
                    payload=digest(p),
                    required=error.required,
                    limit=error.limit,
                )
            )
            q.db.execute(
                "INSERT INTO control_history VALUES(?,?,?,?)",
                (row["scope"], "material_budget", evidence, time.time()),
            )
        else:
            evidence = encode(dict(event=event, attempt=row["attempt"], reason=str(error)))
        q.hold(row["scope"], "wait", evidence)


def deliver(home, event, remaining):
    with Scheduler(home) as q:
        row = q.get(event)
        try:
            return _deliver(home, event, remaining, q, row)
        except (MaterialBudget, IncompleteOrder, Unavailable) as exc:
            _wait(home, q, row, exc)
            raise


def _deliver(home, event, remaining, q, row):
    """Hand off exactly the queued event; operator supplies fresh available quota."""
    from pull05.dispatch import issue

    p = row["payload"]
    require(
        p.get("kind") == "pull"
        and row["state"] == "uncertain"
        and not row["hold"]
        and row["target"] == p["thread"]
        and row["scope"] == p["name"]
        and any(
            x["event"] == event and x["attempt"] == row["attempt"] for x in q.mail(row["target"])
        ),
        "没有可投递的本机待办",
    )
    if _receipt(home, row):
        q.reconcile(event, row["attempt"], "delivered", "local mailbox " + event)
        return {"event": event, "delivery": {"status": "reconciled"}}
    d = queued_definition(home, p)
    require(digest(d) == p["plan"], "排队后定义已变化，需人工核对，不能套用新权限")
    preflight(d, p["host"], row["trigger"], remaining)
    check_binding(home, p["host"], p["thread"])
    # The new contract resolves its own parent at the creation boundary, including
    # when the caller enters through the Python API instead of this mailbox.
    parent = None if sequence_pin(d) else _predecessor(home, q, row, d)
    with Inbox(home / "inbox05.sqlite3") as box, box.atomic():
        current = q.get(event)
        require(
            current["attempt"] == row["attempt"]
            and not current["hold"]
            and current["state"] == "uncertain"
            and current["payload"] == p,
            "工作单或授权已变化，停止本次投递",
        )
        box.put("scheduled/" + event, row["trigger"], p, event=event, due=row["original_due"])
        create(
            home,
            p["host"],
            p["thread"],
            instruction=p["instruction"],
            event=event,
            predecessor=parent,
            schedule_attempt=row["attempt"],
            **options(d),
        )
    require(not q.get(event)["hold"], "调度已暂停")
    result = issue(
        home, event, remaining=remaining, local_outbox=True, schedule_attempt=row["attempt"]
    )
    if isinstance(result["delivery"], dict) and result["delivery"]["status"] == "mailbox":
        q.reconcile(event, row["attempt"], "delivered", "local mailbox " + event)
    return result


def finish(home, event, next_target=None):
    """Record the exact, approved copy receipt as input to the next action."""
    from pull05.ownership import result

    with closing(Broker(home, event)) as b, Scheduler(home) as q:
        row = q.get(event)
        m = b.meta()
        require(
            row["payload"].get("kind") == "pull"
            and row["payload"]["plan"] == digest(b.seed.get("definition05"))
            and m.get("schedule_attempt") == row["attempt"],
            "前序定义或尝试不匹配",
        )
        b.audit()
        require(not b.blocked(), "任务已冻结")
        if m["phase"] == "closed" and b.rt.state()["facts"].get("decision") == "reject":
            require(not next_target, "退回后须先核对，不得自动发布或追加后继")
            return q._finish(event, row["attempt"], "stop", "rejected " + m["candidate"])
        receipt = result(b)["receipt"]
        d = b.seed["definition05"]
        if d.get("sequence"):
            require(next_target is None, "连续任务的后继只能按定义生成")
            if not sequence_pin(d) and row["parent"]:
                # A historical terminal receipt requires no new dispatch authorization.
                return q._finish(event, row["attempt"], "accepted", receipt)
            if sequence_pin(d) and not row["decision"]:
                b.check_schedule(m)
            p = row["payload"]
            idx = _stage(home, row, d)
            parent = b.seed.get("predecessor")
            require(
                stage_for(d, parent) == idx
                and (parent or {}).get("event") == row["parent"]
                and (m["host"], m["thread"]) == (p["host"], p["thread"])
                and (not sequence_pin(d) or p["package05"] == b.seed["package05"]),
                "执行批次或目标与排队授权不符",
            )
            if idx + 1 == len(d["sequence"]):
                return q._finish(event, row["attempt"], "accepted", receipt)
            require(
                digest(queued_definition(home, p)) == digest(d),
                "后继路由或定义变化，暂停对账",
            )
            payload = {
                **p,
                "stage": idx + 1,
                "host": d["sequence"][idx + 1]["host"],
                "thread": p["routes"][idx + 1],
                "instruction": "",
                "receipt": receipt,
            }
            return q._finish(
                event,
                row["attempt"],
                "accepted",
                receipt,
                next_target=payload["thread"],
                payload=payload,
            )
        if next_target:
            require(
                next_target == "copy-audit" or next_target.startswith("local/"),
                "后继回执只能交给本地消费者",
            )
            require("result" in b.seed["definition05"]["events"], "未授权前序结果触发")
        return q._finish(
            event,
            row["attempt"],
            "accepted",
            receipt,
            next_target=next_target,
            payload={"kind": "receipt", "receipt": receipt} if next_target else None,
        )


def main(argv):
    p = argparse.ArgumentParser(description="独立调度到工作单的受限本机交接")
    p.add_argument("op", choices=("schedule", "deliver", "finish"))
    p.add_argument("--home", type=Path, required=True)
    for key in ("key", "plan", "host", "thread", "event", "next-target"):
        p.add_argument("--" + key)
    p.add_argument("--trigger", choices=("external", "manual", "timer"), default="external")
    p.add_argument("--due", type=float)
    p.add_argument("--remaining", type=float)
    p.add_argument("--text", default="")
    a = p.parse_args(argv)
    if a.op == "schedule":
        return {
            "event": schedule(
                a.home, a.key, a.plan, a.host, a.thread, a.trigger, due=a.due, instruction=a.text
            )
        }
    if a.op == "deliver":
        return deliver(a.home, a.event, a.remaining)
    return {"next": finish(a.home, a.event, a.next_target)}
