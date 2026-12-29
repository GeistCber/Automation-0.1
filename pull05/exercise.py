"""End-to-end offline exercise. Host names are labels; no desktop app is started."""

from contextlib import closing
import json
from pathlib import Path
import shutil
import tempfile

from kernel03.graph import require
from pull05.broker import Broker
from pull05 import mcp, ownership, plan, relay
from pull05.scheduler import Scheduler, run_once


SAMPLES = Path(__file__).resolve().parents[1] / "extensions" / "business05"
FIRST = "11111111-1111-4111-8111-111111111111"
SECOND = "22222222-2222-4222-8222-222222222222"


def receive(b):
    """Synthetic client sees only the claim view and the granted material."""
    m = b.meta()

    def call(name, **args):
        return mcp.call(
            lambda n, a: b.handle(n, a, m["host"], m["thread"]), name, {"event": m["event"], **args}
        )

    grant = call("claim")
    v = grant["view"]
    receipt = v["receipts"][-1]
    ack = {
        "instance": v["instance"],
        "revision": v["revision"],
        "previous_executor": v["previous_executor"],
        "last_batch": receipt["batch_id"],
        "stop_reason": v["last_stop"]["reason"],
        "next_batch": v["batches"][-1]["id"],
        "last_effect": receipt["effect_id"],
    }

    def confirm():
        return call("confirm", token=grant["token"], ack=ack)

    return grant["token"], confirm


def count(reply):
    material = json.loads(reply["work"].splitlines()[-1])
    return {
        "attempt": material["attempt"],
        "batch": material["batch"],
        "rows": [{"sku": r["sku"], "delta": r["counted"] - r["book"]} for r in material["items"]],
    }


def demo():
    from pull05.dispatch import issue

    with tempfile.TemporaryDirectory(prefix="count05-") as tmp:
        home = Path(tmp).resolve()
        shutil.copyfile(SAMPLES / "inventory.json", home / "inventory.json")
        d = plan.read_definition(SAMPLES / "count-plan.json")
        plan.install(home, d)
        for host, target in (("codex", FIRST), ("antigravity", SECOND)):
            plan.bind(home, host, target, home)
        event = relay.schedule(home, "count-01", d["name"], "codex", FIRST, "external")
        report = {
            "mode": "离线协议实测，模拟执行者和人工决定",
            "offline": run_once(home)[0]["status"],
        }
        with Scheduler(home) as q:
            q.presence(FIRST, "online")
        run_once(home)
        report["delivery"] = relay.deliver(home, event, 80)["delivery"]["status"]
        with closing(Broker(home, event)) as b:
            _, confirm = receive(b)
            confirm()
            b.control("correct", text="保留负号与零差额")
            report["corrected"] = confirm()["instruction"]
            b.control("pause")
        with closing(Broker(home, event)) as b:
            report["after_restart"] = b.status()["phase"]
            require(
                issue(home, event, local_outbox=True, remaining=80)["delivery"] == "suppressed",
                "暂停被绕过",
            )
            b.control("resume", host="antigravity", thread=SECOND)
            issue(home, event, local_outbox=True, remaining=80)
            token, confirm = receive(b)
            reply = confirm()
            require(reply["instruction"] == report["corrected"], "纠正丢失")
            answer = count(reply)
            req = {"event": event, "token": reply.get("submit_token", token), "answer": answer}

            def submit():
                return mcp.call(lambda n, a: b.handle(n, a, "antigravity", SECOND), "submit", req)

            candidate = submit()["candidate"]
            report["lost_reply_replay"] = submit()["status"]
            report["rows"] = answer["rows"]
        with closing(Broker(home, event)) as b:
            b.verify(SECOND, "offline-count-receipt")
            report["decision"] = b.decide(b.rt.state()["entry"], "approve")["stage"]
            report["merge"] = ownership.merge(b, candidate)["status"]
        with closing(Broker(home, event)) as b:
            report["merge_replay"] = ownership.merge(b, candidate)["status"]
            report["receipt"] = ownership.result(b)["receipt"][:12]
        child = relay.finish(home, event, "copy-audit")
        with Scheduler(home) as q:
            require(q.get(child)["parent"] == event, "后继未关联")
            q.presence("copy-audit", "online")
        run_once(home)
        with Scheduler(home) as q:
            ticket = q.mail("copy-audit")[0]
            q.reconcile(child, ticket["attempt"], "delivered", "offline local check")
            q.finish(child, ticket["attempt"], "wait", "await operator inspection")
            report["successor"] = q.get(child)["hold"]
        return report
