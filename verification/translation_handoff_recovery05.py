"""Hard exits during an explicit handoff. Only the isolated synthetic worker can run them."""

from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from kernel03.graph import digest, encode, load, require
from pull05 import bridge, ownership, plan, relay
from pull05.broker import Broker
from pull05.events import Inbox
from pull05.exercise import receive
from pull05.scheduler import Scheduler
from verification import test_native_proof05 as sim
from verification import translation_crash05 as crash
from verification import translation_handoff05 as handoff
from verification import translation_lab05 as lab
from verification import translation_recovery05 as recovery
from verification import translation_series05 as series


def _close(home, event, point):
    check = TestCase()
    with closing(Broker(home, event)) as b:
        m = b.meta()
        check.assertEqual(m["phase"], "closed")
        check.assertEqual(ownership.result(b)["receipt"], m["merged"])
    if point == "enqueuing":
        put = Inbox.put

        def insert(box, key, *args, **kwargs):
            put(box, key, *args, **kwargs)
            check.assertEqual(key, "result/" + event)
            check.assertTrue(box.db.in_transaction)
            crash._exit()

        with patch.object(Inbox, "put", insert):
            bridge.close_batch(home, event, m["candidate"])
        raise AssertionError("没有在结案事务内写入后继")
    result = bridge.close_batch(home, event, m["candidate"])
    check.assertEqual(result["status"], "duplicate")
    check.assertEqual(result["receipt"], m["merged"])
    check.assertIsInstance(result["next"], str)
    if point == "enqueued":
        crash._exit()
    return result["next"]


def _mailbox(home, event, first):
    """No release of the local slot after the order's mailbox write has committed."""
    check = TestCase()
    with Scheduler(home) as q, closing(Broker(home, event)) as b:
        before = q.get(event)
        m = b.meta()
        attempt = before["attempt"]
        check.assertEqual((before["state"], before["parent"]), ("uncertain", first))
        check.assertEqual((m["schedule_attempt"], m["notify"]), (attempt, "mailbox"))
        check.assertNotIn("native_link", m)
        with check.assertRaisesRegex(ValueError, "不能退回待派"):
            q.reconcile(event, attempt, "not_sent", "错误的未投递结论")
        with check.assertRaisesRegex(ValueError, "通知|尝试"):
            q.reconcile(event, "0" * 32, "delivered", "过期尝试")
        check.assertEqual(q.local_event(sim.TARGET), event)
        check.assertEqual(q.get(event), before)
        check.assertEqual(b.meta(), m)
        check.assertEqual(b.status()["events"].count("notification"), 1)
        # Simulate a stale slot while the actual order and the envelope still agree.
        update = "UPDATE slots SET target=? WHERE event=?"
        with q.box.atomic():
            q.db.execute(update, (sim.SOURCE, event))
        try:
            with check.assertRaisesRegex(ValueError, "占用"):
                q.reconcile(event, attempt, "delivered", "错误占用")
        finally:
            with q.box.atomic():
                q.db.execute(update, (sim.TARGET, event))
        check.assertEqual(q.get(event), before)
    return attempt


def _store(home, host, event, transcript, generation):
    """Persist an independent synthetic tool reply before the receiving process disappears."""
    check = TestCase()
    series._notify(home, event, host, transcript, generation=generation)
    with closing(Broker(home, event)) as b:
        m = b.meta()
        check.assertEqual(m["generation"], generation)
        check.assertIsNone(m["lease"])
        parent = b.seed["predecessor"]
        with check.assertRaisesRegex(ValueError, "非绑定会话"):
            b.handle("claim", dict(event=event), parent["host"], handoff.TARGETS[parent["host"]])
        token, confirm = receive(b)
        reply = confirm()
        expected = crash.BASIS if generation == 2 else ""
        handoff.check_transfer(b, token, reply, instruction=expected)
        check.assertEqual(reply["predecessor"], parent)
        check.assertEqual(b.meta()["ack"]["last_effect"], parent["receipt"])
        source = recovery._source(reply)
        check.assertEqual(
            source["prefix"], digest(["前一段。", *series.candidate(0)["paragraphs"]])
        )
        if "skill" in reply:
            check.assertEqual(reply["skill"]["generation"], generation)
            check.assertEqual(reply["skill"]["event"], event)
        answer = recovery._draft(b, home, source, series.candidate(1))
        permit = token
        if generation == 2:
            check.assertEqual(reply["resume"]["generation"], 2)
            with check.assertRaisesRegex(ValueError, "令牌失效"):
                recovery._submit(b, token, answer)
            permit = reply["submit_token"]
        saved = recovery._submit(b, permit, answer)
        check.assertEqual(saved["status"], "stored")
        lab.exclusive(home / "fixture-reply.json", encode(saved).encode())
        crash._exit()


def _interrupt(home, event, first, host, transcript, evidence):
    """No synthesized proof from the ledger. Only the test host may return its saved reply."""
    check = TestCase()
    with closing(Broker(home, event)) as b:
        b.ensure_package()
        m = b.meta()
        check.assertEqual(m["phase"], "submitted")
        old = m.get("submit_token", m["lease"])
        for _ in range(2):
            check.assertEqual(crash._pump(home, host, event)["status"], "pending_or_unmatched")
        pending = bridge.supervise(home, first, seconds=0.05)
        check.assertEqual((pending["status"], pending["redeliver"]), ("unresolved", False))
        with check.assertRaisesRegex(ValueError, "尚无合入"):
            relay.finish(home, event)
        echo = load(lab.ordinary(home / "fixture-reply.json"))
        check.assertEqual(echo["candidate"], m["candidate"])
        if evidence == "missing":
            echo = None
        elif evidence == "wrong":
            echo["candidate"] = "0" * 64
        recovery._interrupt(b, home, transcript, echo)
        check.assertTrue(b.blocked())
        parent = b.seed["predecessor"]["host"]
        with check.assertRaisesRegex(ValueError, "不能改派"):
            b.control("resume", host=parent, thread=handoff.TARGETS[parent])
        b.control("resume")
        current = b.meta()
        check.assertTrue(b.interrupted_submission(current, m["native_link"]["turn"]))
        for field in ("candidate", "generation", "thread", "host", "schedule_attempt", "answer"):
            check.assertEqual(current[field], m[field])
        with check.assertRaisesRegex(ValueError, "令牌失效"):
            recovery._submit(b, old, m["answer"])
        if evidence != "matched":
            for _ in range(2):
                result = bridge.supervise(home, first, seconds=0.05)
                check.assertEqual(
                    (result["status"], result["redeliver"]), ("retained_unverified", False)
                )
            check.assertEqual(b.meta()["phase"], "submitted")
            check.assertEqual(b.status()["events"].count("stored"), 1)
            check.assertEqual(b.status()["events"].count("verified"), 0)
            with check.assertRaisesRegex(ValueError, "尚无合入"):
                relay.finish(home, event)
        return m["candidate"]


def checkpoint(home, packet, host, transcript):
    """Entered exclusively through the guarded worker and its fixed mock transports."""
    point, event, first = packet["point"], packet["event"], packet["first"]
    d = packet["plan"]
    check = TestCase()
    check.assertEqual(sim.TARGET, handoff.TARGETS[host])
    if point == "merged":
        check.assertEqual((packet["stage"], event), ("approve", first))
        # Keep the existing synthetic candidate and manual-review fixture checks.
        with patch.object(ownership, "merge", crash._after(ownership.merge)):
            series._decide(home, first, "approve", d)
        raise AssertionError("合入后未退出")
    if point in ("enqueuing", "enqueued", "repeat"):
        check.assertEqual(event, first)
        return _close(home, event, point)
    if point == "replace":
        changed = [dict(step) for step in d["sequence"]]
        changed[1]["thread"] = sim.SOURCE
        replacement = dict(d, sequence=changed, version=d["version"] + 1)
        return plan.install(home, replacement, expected=digest(d))["version"]
    if point == "mail":
        return _mailbox(home, event, first)
    if point == "ack":
        return relay.deliver(home, event, None)["delivery"]["status"]
    if point == "empty":
        with Scheduler(home) as q:
            before = q.get(event)
            check.assertEqual(before["state"], "uncertain")
            with check.assertRaisesRegex(ValueError, "缺少换端收件箱回执"):
                q.reconcile(event, before["attempt"], "delivered", "只有口头说明")
            check.assertEqual(q.get(event), before)
            return q.local_event(sim.TARGET)
    if point == "store":
        _store(home, host, event, transcript, packet["generation"])
    if point == "interrupt":
        return _interrupt(home, event, first, host, transcript, packet["evidence"])
    if point == "counts":
        with Scheduler(home) as q, closing(Broker(home, event)) as b:
            history = b.rt.history()
            actions = [r["detail"]["action"] for r in history if r["kind"] == "issued"]
            return dict(
                events=q.db.execute("SELECT COUNT(*) FROM wake_events").fetchone()[0],
                attempts=q.db.execute("SELECT COUNT(*) FROM wake_attempts").fetchone()[0],
                slots=q.db.execute("SELECT COUNT(*) FROM slots").fetchone()[0],
                results=b.sql.execute("SELECT COUNT(*) FROM stops.results").fetchone()[0],
                models=sum(b.seed["grants"][a] == "model" for a in actions),
            )
    raise ValueError("未知换端断点")


def exercise(root, hosts, case="issued", *, skill=False, evidence="matched"):
    """Crash the sender and receiver independently. Reopen one queue for the whole chain."""
    require(case in ("notice", "issued", "reserved", "stored"), "未知接收端断点")
    require(evidence in ("matched", "wrong", "missing"), "未知合成回执")
    check = TestCase()
    run = handoff.Handoff(root, hosts, skill=skill)
    first = run.run("queue")
    check.assertIsInstance(first, str)
    exits = []

    def call(point, event=first, **args):
        return run.run("boundary", first=first, event=event, point=point, **args)

    def lose(point, event=first, stage="boundary", **args):
        data = dict(
            stage=stage, plan=run.plan, first=first, event=event, point=point, case=case, **args
        )
        run._process(
            "from verification.translation_series05 import worker;worker()",
            [],
            data,
            expected_exit=crash.EXIT,
        )
        exits.append(case if point == "attempt" else point)

    if skill:
        check.assertEqual(run.run("permit", event=first), "event_only")
    original = run.run("submit", event=first)
    check.assertIn("candidate", original)
    lose("merged", stage="approve")
    run.rollback()
    before = run.run("trace", event=first)[0]
    check.assertEqual(before["candidate"], original["candidate"][:12])
    check.assertEqual(before["decision"], "approve")
    check.assertIsNone(run.run("row", event=first)["decision"])
    lose("enqueuing")
    check.assertEqual(call("counts"), dict(events=1, attempts=1, slots=1, results=1, models=1))
    lose("enqueued")
    sender = run.run("row", event=first)
    event = sender["child"]
    check.assertIsInstance(event, str)
    check.assertEqual(sender["decision"]["evidence"][:12], before["receipt"])
    check.assertEqual(run.run("retry", event=first, key="switch"), first)
    check.assertEqual(call("replace"), 2)
    check.assertEqual(call("repeat"), event)
    check.assertEqual(run.run("offline", event=event), "offline")
    check.assertIsNone(run.run("row", event=event)["attempt"])
    if skill:
        check.assertEqual(run.run("permit", event=event), "event_only")
    if case == "notice":
        run.run("tamper", event=event, changes=dict(receipt="0" * 64))
        check.assertIn("后继", call("repeat")["rejected"])
        run.run("tamper", event=event, changes=dict(receipt=sender["decision"]["evidence"]))
        check.assertEqual(call("repeat"), event)
    lose("mailbox", event, "fault")
    attempt = call("mail", event)
    check.assertIsInstance(attempt, str)
    if case == "notice":
        run.run("tamper", event=first, changes=dict(thread=sim.SOURCE))
        check.assertIn("rejected", call("ack", event))
        check.assertEqual(run.run("row", event=event)["state"], "uncertain")
        run.run("tamper", event=first, changes=dict(thread=handoff.TARGETS[hosts[0]]))
    generation = 1
    if case != "stored":
        lose("attempt", event, "fault")
        # An unresolved notification or lease must not cause another notification.
        recovered = run.run("fault", first=first, event=event, case=case, point="recover")
        check.assertEqual(recovered, "checked")
        generation = 2
    lose("store", event, generation=generation)
    candidate = call("interrupt", event, evidence=evidence)
    check.assertIsInstance(candidate, str)
    row = run.run("row", event=event)
    check.assertEqual((row["attempt"], row["state"], row["child"]), (attempt, "delivered", None))
    check.assertEqual(call("repeat"), event)
    trace = run.run("trace", event=first)
    check.assertEqual(len(trace), 2)
    check.assertEqual(trace[1]["candidate"], candidate[:12])
    check.assertEqual(trace[1]["generation"], generation)
    check.assertEqual(trace[1]["phase"], "submitted")
    check.assertEqual(trace[0]["receipt"], before["receipt"])
    check.assertEqual(
        call("counts", event), dict(events=2, attempts=2, slots=1, results=1, models=1)
    )
    if evidence != "matched":
        check.assertNotIn("receipt", trace[1])
        check.assertIsNone(row["decision"])
        return dict(simulated=True, status="retained_unverified", evidence=evidence, hosts=hosts)
    receipt = run.run("approve", event=event)
    check.assertIsInstance(receipt, str)
    last = run.run("finish", event=event)
    check.assertIsInstance(last, str)
    if skill:
        check.assertEqual(run.run("permit", event=last), "event_only")
    final = run.run("submit", event=last)
    check.assertEqual(final["prefix"][:12], "e4beea65411f")
    check.assertIsInstance(run.run("approve", event=last), str)
    check.assertIsNone(run.run("finish", event=last))
    check.assertEqual(run.run("supervise", event=first), dict(status="complete", event=last))
    check.assertEqual(
        call("counts", event), dict(events=3, attempts=3, slots=0, results=3, models=1)
    )
    trace = run.run("trace", event=first)
    check.assertEqual(len({t["receipt"] for t in trace}), 3)
    check.assertEqual(trace[1]["receipt"], receipt[:12])
    check.assertEqual(trace[1]["candidate"], candidate[:12])
    notifications = []
    for item, host, n in zip(trace, hosts, (1, generation, 1), strict=True):
        check.assertEqual((item["host"], item["thread"]), (host, handoff.TARGETS[host][:12]))
        check.assertEqual((item["version"], item["package05"]["digest"]), (1, run.pin))
        kinds = [e["kind"] for e in item["events"]]
        check.assertEqual(item["generation"], n)
        check.assertEqual(kinds.count("notification"), n)
        check.assertEqual(kinds.count("native_outbox"), n)
        notifications.append(kinds.count("native_outbox"))
        for kind in ("stored", "native_receipt_verified", "verified", "decision", "merged"):
            check.assertEqual(kinds.count(kind), 1, kind)
        check.assertEqual(kinds.count("skill_loaded"), int(skill))
    return dict(
        simulated=True,
        status="complete",
        hosts=hosts,
        exits=exits,
        skill=skill,
        notifications=notifications,
        claims=[t["claims"] for t in trace],
        receipts=[t["receipt"] for t in trace],
        prefix=final["prefix"][:12],
    )


if __name__ == "__main__":
    for route in (handoff.FORWARD, handoff.BACK):
        with TemporaryDirectory(prefix="project05-") as tmp:
            print(encode(exercise(Path(tmp), route, skill=route == handoff.BACK)), flush=True)
