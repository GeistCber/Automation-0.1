"""Hard exits at durable boundaries of one synthetic, same-session three-batch chain."""

from contextlib import closing
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from kernel03.graph import encode, require
from kernel03.runtime import Runtime
from pull05 import bridge, ownership, relay
from pull05.broker import Broker
from pull05.exercise import receive
from pull05.scheduler import Scheduler
from verification import test_native_proof05 as sim
from verification import translation_recovery05 as recovery
from verification import translation_series05 as series
from verification.edition_chain05 import append

EXIT = 73
BASIS = "合成副本已核对本轮未交付成果，恢复原事件。"


def _exit(*_args, **_kwargs):
    # Only called in a disposable Lab child. Skip Python cleanup and caller acknowledgement.
    os._exit(EXIT)


def _after(fn):
    def committed(*args, **kwargs):
        fn(*args, **kwargs)
        _exit()

    return committed


def _pump(home, host, event):
    args = dict(source=sim.SOURCE) if host == "codex" else {}
    return bridge.pump(home, host, sim.TARGET, expected=event, **args)


def _lose_claim(home, host, event, transcript, case):
    check = TestCase()
    with Scheduler(home) as q:
        check.assertEqual(q.get(event)["state"], "uncertain")
        check.assertEqual(q.local_event(sim.TARGET), event)
    if case == "notice":
        _pump(home, host, event)
        if host == "antigravity":
            bridge.consume(home, sim.TARGET, f"native/{event}/1")
        _exit()
    index = series._notify(home, event, host, transcript)
    with closing(Broker(home, event)) as b:
        if case == "reserved":
            with patch.object(b, "_finish_claim", _exit):
                receive(b)
        if case == "issued":
            with patch.object(b.rt, "claim", _after(b.rt.claim)):
                receive(b)
        check.assertIn(case, ("ended", "paused_first"))
        receive(b)[1]()
        if host == "codex":
            append(transcript, sim.event("task_complete"))
        else:
            echo = sim.step(index + 2, "GENERIC", content="仅确认材料，未交稿", exit_code=0)
            append(transcript, echo, sim.ag_final(index + 3))
        _exit()


def _recover_claim(b, home, first, case):
    check = TestCase()
    m = b.meta()
    event, host = m["event"], m["host"]
    phase = {"notice": "ready", "reserved": "claiming", "issued": "claiming"}.get(case, "confirmed")
    check.assertEqual((m["phase"], m["generation"]), (phase, 1))
    expected = "ready" if case in ("notice", "reserved") else "issued"
    check.assertEqual(b.rt.state()["pending"]["status"], expected)
    check.assertNotIn("candidate", m)
    if case != "paused_first":
        status = "ended_without_receipt" if case == "ended" else "pending_or_unmatched"
        for _ in range(2):
            check.assertEqual(_pump(home, host, event)["status"], status)
        report = bridge.supervise(home, first, seconds=0.05)
        check.assertFalse(report["redeliver"])
        check.assertEqual(report["status"], status if case == "ended" else "unresolved")
        check.assertEqual(b.status()["events"].count("native_result_unknown"), int(case == "ended"))
        if case == "ended":
            check.assertTrue(b.meta()["native_link"]["unknown"])
        if case == "notice" and host == "antigravity":
            with check.assertRaisesRegex(ValueError, "已发送"):
                bridge.consume(home, sim.TARGET, f"native/{event}/1")
        with check.assertRaises(ValueError):
            receive(b)
    check.assertEqual(b.status()["events"].count("native_outbox"), 1)
    check.assertEqual(b.meta()["claims"], m["claims"])
    b.control("pause")
    with check.assertRaisesRegex(ValueError, "对账"):
        b.control("resume")
    check.assertTrue(b.blocked())
    check.assertIsNone(b.meta()["lease"])
    check.assertEqual(bridge.reconcile(home, event)["status"], "paused")
    b.control("resume", text=BASIS)
    resumed = b.meta()
    check.assertEqual((resumed["phase"], resumed["generation"]), ("ready", 2))
    check.assertNotIn("native_link", resumed)
    check.assertEqual(resumed["schedule_attempt"], m["schedule_attempt"])
    check.assertEqual(b.status()["events"].count("native_outbox"), 1)
    b.audit()


def _submit(home, host, event, transcript):
    check = TestCase()
    index = series._notify(home, event, host, transcript, generation=2)
    with closing(Broker(home, event)) as b:
        token, confirm = receive(b)
        reply = confirm()
        check.assertEqual(reply["instruction"], BASIS)
        check.assertEqual(reply["predecessor"], b.seed["predecessor"])
        check.assertEqual(reply["resume"]["generation"], 2)
        source = recovery._source(reply)
        check.assertEqual(source["batch"]["id"], recovery.BATCH)
        answer = recovery._draft(b, home, source, series.candidate(1))
        with check.assertRaisesRegex(ValueError, "令牌失效"):
            recovery._submit(b, token, answer)
        saved = recovery._submit(b, reply["submit_token"], answer)
        check.assertEqual(saved["status"], "stored")
    if host == "codex":
        append(transcript, sim.execution(encode(saved)), sim.event("task_complete"))
    else:
        echo = sim.step(index + 2, "GENERIC", content=encode(saved), exit_code=0)
        append(transcript, echo, sim.ag_final(index + 3))
    return saved["candidate"]


def _verify(home, event, point):
    check = TestCase()
    if point == "model_received":
        with patch.object(Runtime, "observe", _after(Runtime.observe)):
            bridge.reconcile(home, event)
    if point == "proof_issued":
        with patch.object(Runtime, "claim", _after(Runtime.claim)):
            bridge.reconcile(home, event)
    if point == "verified":
        check.assertEqual(bridge.reconcile(home, event)["status"], "review")
        _exit()
    raise AssertionError("未到达指定核验断点")


def _merge(b, point):
    check = TestCase()
    m = b.meta()
    check.assertEqual(m["phase"], "closed")
    check.assertNotIn("merged", m)
    check.assertEqual(b.status()["events"].count("merged"), 0)
    check.assertIsNone(
        b.sql.execute("SELECT 1 FROM stops.results WHERE scope=?", (b.scope,)).fetchone()
    )
    if point == "uncommitted":
        log = b.log

        def crash(kind, **details):
            log(kind, **details)
            if kind == "merged":
                check.assertTrue(b.sql.in_transaction)
                _exit()

        with patch.object(b, "log", crash):
            ownership.merge(b, m["candidate"])
        raise AssertionError("未在事务内退出")
    saved = ownership.merge(b, m["candidate"])
    check.assertEqual(saved["status"], "merged")
    _exit()


def checkpoint(home, event, host, transcript, packet):
    """Execute a fixed checkpoint inside the restricted worker, never decide on its behalf."""
    d, point, case = packet["plan"], packet["point"], packet["case"]
    check = TestCase()
    if point == "mailbox":
        row, _, _ = series._prepare(home, d, event)
        check.assertEqual(row["payload"]["stage"], 1)
        with patch.object(Scheduler, "reconcile", _exit):
            _pump(home, host, event)
        raise AssertionError("未到达收件箱断点")
    with closing(Broker(home, event)) as b:
        b.ensure_package()
        check.assertEqual(b.seed["definition05"], d)
        check.assertEqual(b.seed["base"]["batch"]["id"], recovery.BATCH)
        check.assertEqual((b.meta()["host"], b.meta()["thread"]), (host, sim.TARGET))
        if point == "attempt":
            _lose_claim(home, host, event, transcript, case)
        elif point == "recover":
            _recover_claim(b, home, packet["first"], case)
        elif point == "submit":
            return _submit(home, host, event, transcript)
        elif point in ("model_received", "proof_issued", "verified"):
            _verify(home, event, point)
        elif point == "changed":
            with check.assertRaisesRegex(ValueError, "前序决定"):
                bridge.reconcile(home, event)
            check.assertEqual(b.meta()["phase"], "checking")
        elif point == "review":
            report = bridge.supervise(home, packet["first"], seconds=5)
            check.assertEqual(report["status"], "review")
            check.assertEqual(b.status()["events"].count("decision"), 0)
            with check.assertRaisesRegex(ValueError, "明确批准"):
                ownership.merge(b, b.meta()["candidate"])
            with check.assertRaisesRegex(ValueError, "尚无合入"):
                relay.finish(home, event)
        elif point in ("uncommitted", "merged"):
            _merge(b, point)
        elif point == "conflict":
            # Only the synthetic middle row is altered. The approval and body remain intact.
            original = b.meta()["candidate"]
            change = "UPDATE stops.results SET candidate=? WHERE scope=? AND event=?"
            with b.sql:
                b.sql.execute(change, ("0" * 64, b.scope, event))
            try:
                with check.assertRaisesRegex(ValueError, "回执"):
                    ownership.merge(b, original)
                with check.assertRaisesRegex(ValueError, "回执"):
                    relay.finish(home, event)
            finally:
                with b.sql:
                    b.sql.execute(change, (original, b.scope, event))
        elif point == "finish":
            check.assertIsInstance(relay.finish(home, event), str)
            _exit()
        elif point == "retry":
            m = b.meta()
            check.assertEqual(m["candidate"], packet["candidate"])
            for _ in range(2):
                saved = bridge.close_batch(home, event, m["candidate"])
                check.assertEqual(saved["status"], "duplicate")
                check.assertEqual(saved["receipt"], m["merged"])
                check.assertEqual(saved["next"], packet["child"])
            with Scheduler(home) as q:
                check.assertIsNone(q.local_event(sim.TARGET))
                check.assertEqual(q.db.execute("SELECT COUNT(*) FROM wake_events").fetchone()[0], 3)
                check.assertEqual(q.get(packet["child"])["state"], "pending")
            check.assertEqual(b.sql.execute("SELECT COUNT(*) FROM stops.results").fetchone(), (2,))
            issued = [e["detail"]["action"] for e in b.rt.history() if e["kind"] == "issued"]
            check.assertEqual(sum(b.seed["grants"][a] == "model" for a in issued), 1)
            for kind in ("notification", "native_outbox"):
                rows = b.sql.execute(
                    "SELECT detail FROM delivery WHERE kind=? ORDER BY seq", (kind,)
                )
                check.assertEqual([json.loads(r[0])["generation"] for r in rows], [1, 2])
            b.audit()
        else:
            raise ValueError("未知退出断点")
    return "checked"


def exercise(root: Path, host: str, case: str = "issued") -> dict:
    """Lose the middle batch's responses and resume from its own journals, never a new root."""
    run = series.Series(root, host)
    check = TestCase()
    first = run.run("queue")
    check.assertIn("candidate", run.run("submit", event=first))
    check.assertIsInstance(run.run("approve", event=first), str)
    middle = run.run("finish", event=first)
    data = dict(event=middle, first=first, case=case)
    exits = []

    def lose(point):
        run._process(
            "from verification.translation_series05 import worker;worker()",
            [],
            dict(stage="fault", plan=run.plan, point=point, **data),
            expected_exit=EXIT,
        )
        exits.append(case if point == "attempt" else point)

    def reopen(point, **args):
        result = run.run("fault", point=point, **data, **args)
        check.assertEqual(result, "checked")

    lose("mailbox")
    original = run.run("row", event=middle)
    check.assertEqual(original["state"], "uncertain")
    run.rollback()
    lose("attempt")
    reopen("recover")
    candidate = run.run("fault", point="submit", **data)
    require(isinstance(candidate, str) and len(candidate) == 64, "未恢复到原事件收件")
    lose("model_received")
    run.run("tamper", event=middle, changes={"instruction": "伪造的恢复要求"})
    reopen("changed")
    run.run("tamper", event=middle, changes={"instruction": original["payload"]["instruction"]})
    lose("proof_issued")
    lose("verified")
    reopen("review")
    check.assertEqual(run.run("approve", event=middle, decision_only=True), "closed")
    lose("uncommitted")
    lose("merged")
    reopen("conflict")
    before = run.run("row", event=middle)
    check.assertEqual(before["attempt"], original["attempt"])
    check.assertIsNone(before["decision"])
    check.assertIsNone(before["child"])
    lose("finish")
    closed = run.run("row", event=middle)
    last = closed["child"]
    check.assertIsInstance(last, str)
    reopen("retry", candidate=candidate, child=last)
    final = run.run("submit", event=last)
    check.assertIn("candidate", final)
    check.assertIsInstance(run.run("approve", event=last), str)
    check.assertIsNone(run.run("finish", event=last))
    check.assertEqual(run.run("supervise", event=first), dict(status="complete", event=last))
    trace = run.run("trace", event=first)
    check.assertEqual(len(trace), 3)
    check.assertEqual(trace[1]["candidate"], candidate[:12])
    check.assertEqual(trace[1]["receipt"], closed["decision"]["evidence"][:12])
    notifications = []
    for item, n in zip(trace, (1, 2, 1), strict=True):
        check.assertEqual((item["host"], item["thread"]), (host, sim.TARGET[:12]))
        check.assertEqual(item["package05"]["digest"], run.pin)
        check.assertEqual(item["generation"], n)
        kinds = [e["kind"] for e in item["events"]]
        notifications.append(kinds.count("native_outbox"))
        check.assertEqual(kinds.count("native_outbox"), n)
        check.assertEqual(kinds.count("notification"), n)
        for name in ("stored", "native_receipt_verified", "verified", "decision", "merged"):
            check.assertEqual(kinds.count(name), 1, name)
    return dict(
        simulated=True,
        host=host,
        case=case,
        exits=exits,
        prefix=final["prefix"],
        notifications=notifications,
        status="complete",
    )


if __name__ == "__main__":
    for target in ("codex", "antigravity"):
        with TemporaryDirectory(prefix="project05-") as tmp:
            print(encode(exercise(Path(tmp), target)), flush=True)
