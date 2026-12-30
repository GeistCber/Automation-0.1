"""Interrupt the middle batch twice. All host activity is synthetic and process-local."""

from contextlib import closing
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from kernel03.graph import digest, encode, require
from pull05 import bridge, hook, relay
from pull05.broker import Broker
from pull05.exercise import receive
from verification import test_native_proof05 as sim
from verification import translation_lab05 as lab
from verification import translation_series05 as series
from verification.edition_chain05 import append

BATCH = "essay.P4-5"
CHANGE = "合成纠正，按本次材料重新核对第二批。"


def _source(reply):
    return json.loads(reply["work"].rsplit("\n", 1)[1])


def _submit(b, token, answer):
    m = b.meta()
    args = dict(event=m["event"], token=token, answer=answer)
    return b.handle("submit", args, m["host"], sim.TARGET)


def _draft(b, home, source, doc):
    path = home / "batches" / BATCH / "candidate.json"
    require(home / source["candidate"] == path, "只写合成第二批")
    lab.exclusive(path, encode(doc).encode())
    row = b.adapter.receipt(home, source)
    require(row["sha256"] == digest(doc), "合成附件不符")
    return dict(attempt=source["attempt"], batch=BATCH, rows=[row])


def _interrupt(b, home, transcript, echo=None, *, manual=False):
    check = TestCase()
    m = b.meta()
    event, host = m["event"], m["host"]
    turn = m["native_link"]["turn"]
    if host == "codex":
        with patch.object(sim, "TURN", turn):
            if echo:
                append(transcript, sim.execution(encode(echo)))
            if not manual:
                append(transcript, sim.event("turn_aborted", reason="interrupted"))
        if not manual:
            check.assertEqual(bridge.reconcile(home, event)["status"], "paused")
        data = dict(session_id=sim.TARGET, hook_event_name="Interrupt", turn_id=turn)
    else:
        if echo:
            index = int(turn.removeprefix("step-")) + 2
            append(transcript, sim.step(index, "GENERIC", content=encode(echo), exit_code=0))
        data = dict(
            hookEventName="Stop",
            conversationId=sim.TARGET,
            rootConversationId=sim.TARGET,
            fullyIdle=True,
            transcriptPath=str(transcript),
            terminationReason="USER_CANCELED",
        )
    if manual:
        b.control("pause")
        check.assertEqual(b.stop_evidence()["signals"], [])
        return b.meta()["stop"]
    for _ in range(2):
        hook.process(home, host, sim.TARGET, event, m["generation"], data, 11.0)
    signals = b.stop_evidence()["signals"]
    check.assertEqual([s["applied"] for s in signals], [True, False] if host == "codex" else [True])
    check.assertEqual({s["turn"] for s in signals}, {turn})
    return b.meta()["stop"]


def _correct(b, home, transcript, parent, prior):
    check = TestCase()
    token, confirm = receive(b)
    original = confirm()
    source = _source(original)
    check.assertEqual(source["prefix"], digest(prior))
    check.assertEqual(original["predecessor"], parent)
    check.assertEqual(b.meta()["ack"]["last_effect"], parent["receipt"])
    stale = _draft(b, home, source, series.proposal())
    b.control("correct", text=CHANGE)
    check.assertEqual(b.meta()["phase"], "claimed")
    check.assertNotIn("ack", b.meta())
    with check.assertRaisesRegex(ValueError, "令牌失效"):
        _submit(b, token, stale)
    reply = confirm()
    check.assertEqual(confirm(), reply)
    check.assertEqual(reply["instruction"], CHANGE)
    check.assertNotEqual(reply["submit_token"], token)
    change = reply["correction"]
    check.assertEqual(change["revision"], 1)
    check.assertEqual(change["work_hash"], digest(reply["work"]))
    check.assertEqual(change["instruction_hash"], digest(CHANGE))
    check.assertNotEqual(change["attempt"], stale["attempt"])
    check.assertEqual(_source(reply), dict(source, attempt=change["attempt"]))
    renamed = dict(stale, attempt=change["attempt"])
    with check.assertRaisesRegex(ValueError, "旧稿"):
        _submit(b, reply["submit_token"], renamed)
    stop = _interrupt(b, home, transcript)
    return dict(token=token, reply=reply, answer=stale, stop=stop)


def _paused(b, home, prior, state, held):
    check = TestCase()
    m = b.meta()
    check.assertEqual((m["phase"], m["held"]), ("paused", held))
    check.assertEqual(m["stop"], state["stop"])
    check.assertIsNone(m["lease"])
    check.assertNotIn("submit_token", m)
    check.assertTrue(b.blocked())
    check.assertEqual(b.status()["runtime_mode"], "paused")
    check.assertEqual(b.rt.state()["pending"]["status"], "held")
    with check.assertRaisesRegex(ValueError, "令牌失效"):
        _submit(b, state["reply"]["submit_token"], state["answer"])
    with check.assertRaisesRegex(ValueError, "纠正不可用"):
        b.control("correct", text=CHANGE)
    with check.assertRaisesRegex(ValueError, "不能改派"):
        b.control("resume", host=m["host"], thread=sim.SOURCE)
    with check.assertRaisesRegex(ValueError, "尚无合入|冻结|暂停"):
        relay.finish(home, m["event"])
    expected = dict(status="paused", event=m["event"])
    check.assertEqual(bridge.pump(home, m["host"], sim.TARGET, expected=m["event"]), expected)
    check.assertEqual(bridge.supervise(home, prior, seconds=5), expected)
    check.assertEqual(m, b.meta())
    b.audit()


def _store(b, home, transcript, state, evidence):
    check = TestCase()
    token, confirm = receive(b)
    reply = confirm()
    old = state["reply"]
    check.assertEqual(len({state["token"], old["submit_token"], token, reply["submit_token"]}), 4)
    resume = reply["resume"]
    check.assertEqual(resume["generation"], 2)
    check.assertEqual(resume["last_stop"], "native_interrupt")
    check.assertEqual(resume["source"], state["stop"]["proof"]["source"])
    check.assertEqual(resume["progress"], dict(batch=BATCH))
    for key in ("work", "instruction", "correction", "predecessor"):
        check.assertEqual(reply[key], old[key])
    with check.assertRaisesRegex(ValueError, "过期会话或代次"):
        b.native_stop(sim.TARGET, 1, state["stop"]["proof"])
    source = _source(reply)
    permit = reply["submit_token"]
    stale = state["answer"]
    renamed = dict(stale, attempt=source["attempt"])
    for retired in (state["token"], old["submit_token"], token):
        with check.assertRaisesRegex(ValueError, "令牌失效"):
            _submit(b, retired, renamed)
    with check.assertRaisesRegex(ValueError, "旧稿"):
        _submit(b, permit, renamed)
    with check.assertRaisesRegex(ValueError, "令牌失效|纠正前"):
        _submit(b, permit, stale)
    path = home / "batches" / BATCH / "candidate.json"
    check.assertEqual(path.read_bytes(), encode(series.proposal()).encode())
    path.rename(path.with_name("superseded.json"))
    answer = _draft(b, home, source, series.candidate(1))
    saved = _submit(b, permit, answer)
    check.assertEqual(saved["status"], "stored")
    replay = _submit(b, permit, answer)
    check.assertEqual(replay, dict(status="duplicate", candidate=saved["candidate"]))
    with check.assertRaisesRegex(ValueError, "纠正不可用"):
        b.control("correct", text=CHANGE)
    echo = {
        "valid": saved,
        "missing": None,
        "wrong": dict(saved, candidate="0" * 64),
        "open": saved,
    }[evidence]
    turn = b.meta()["native_link"]["turn"]
    stop = _interrupt(b, home, transcript, echo, manual=evidence == "open")
    return dict(reply=reply, answer=answer, stop=stop, candidate=saved["candidate"], turn=turn)


def _retained(b, state):
    check = TestCase()
    m = b.meta()
    check.assertEqual((m["phase"], m["generation"], m["claims"]), ("submitted", 2, 2))
    check.assertIsNone(m["lease"])
    check.assertNotIn("submit_token", m)
    check.assertEqual(m["candidate"], state["candidate"])
    check.assertEqual(m["answer"], state["answer"])
    check.assertEqual(m["native_link"]["turn"], state["turn"])
    if state["stop"]["reason"] == "native_interrupt":
        check.assertFalse(b.native_stop(sim.TARGET, 2, state["stop"]["proof"]))
    else:
        check.assertFalse(b.interrupted_submission(m, state["turn"]))
    with check.assertRaisesRegex(ValueError, "令牌失效"):
        _submit(b, state["reply"]["submit_token"], state["answer"])
    b.audit()


def step(home, event, host, transcript, packet):
    """Run only inside the guarded series worker, without the review capability."""
    check = TestCase()
    d, op = packet["plan"], packet["op"]
    state = packet.get("state")
    if op == "start":
        row, parent, prior = series._prepare(home, d, event)
        check.assertEqual(row["payload"]["stage"], 1)
        series._notify(home, event, host, transcript)
    if op == "store":
        series._notify(home, event, host, transcript, generation=2)
    with closing(Broker(home, event)) as b:
        b.ensure_package()
        check.assertEqual(b.seed["definition05"], d)
        check.assertEqual(b.seed["base"]["batch"]["id"], BATCH)
        check.assertEqual(b.meta()["thread"], sim.TARGET)
        if op == "start":
            return _correct(b, home, transcript, parent, prior)
        if op in ("confirmed", "submitted"):
            _paused(b, home, packet["first"], state, op)
            b.control("resume")
            check.assertFalse(b.blocked())
            if op == "confirmed":
                m = b.meta()
                check.assertEqual(
                    (m["phase"], m["generation"], m["notify"]), ("ready", 2, "pending")
                )
                check.assertNotIn("native_link", m)
            else:
                _retained(b, state)
        elif op == "store":
            return _store(b, home, transcript, state, packet["evidence"])
        elif op == "repause":
            _retained(b, state)
            b.control("pause")
            check.assertEqual(b.meta()["stop"]["reason"], "manual_hold")
            b.control("resume")
            _retained(b, state)
        elif op == "open":
            check.assertEqual(bridge.reconcile(home, event)["status"], "pending_or_unmatched")
            _retained(b, state)
        elif op == "unverified":
            expected = dict(status="retained_unverified", redeliver=False, event=event)
            check.assertEqual(bridge.reconcile(home, event), expected)
            check.assertEqual(bridge.pump(home, host, sim.TARGET, expected=event), expected)
            check.assertEqual(bridge.supervise(home, packet["first"], seconds=5), expected)
            _retained(b, state)
        elif op == "blocked":
            before = b.meta()
            with check.assertRaisesRegex(ValueError, "前序决定"):
                b.control("resume")
            check.assertEqual(b.meta(), before)
            check.assertTrue(b.blocked())
        else:
            raise ValueError("未知接续验证操作")
    return "checked"


def exercise(root: Path, host: str, evidence: str = "valid", *, repause: bool = True) -> dict:
    """Use a fresh private installation, reopening each boundary in a separate worker."""
    run = series.Series(root, host)
    check = TestCase()
    first = run.run("queue")
    check.assertIn("candidate", run.run("submit", event=first))
    receipt = run.run("approve", event=first)
    middle = run.run("finish", event=first)
    row = run.run("row", event=middle)
    check.assertEqual(row["payload"]["receipt"], receipt)

    def act(op, state=None):
        result = run.run(
            "recovery", event=middle, first=first, op=op, state=state, evidence=evidence
        )
        if op in ("start", "store"):
            check.assertIn("stop", result)
            return result
        check.assertEqual(result, "checked")

    confirmed = act("start")
    delivered = run.run("row", event=middle)
    run.rollback()
    if evidence == "valid":
        run.run("tamper", event=middle, changes={"instruction": "未授权的后继指令"})
        act("blocked")
        run.run("tamper", event=middle, changes={"instruction": row["payload"]["instruction"]})
    act("confirmed", confirmed)
    submitted = act("store", confirmed)
    act("submitted", submitted)
    if repause:
        act("repause", submitted)
    if evidence != "valid":
        act("open" if evidence == "open" else "unverified", submitted)
    current = run.run("row", event=middle)
    check.assertEqual(current["payload"], row["payload"])
    check.assertEqual(current["attempt"], delivered["attempt"])
    check.assertEqual(current["state"], "delivered")
    check.assertIsNone(current["decision"])
    check.assertIsNone(current["child"])
    trace = run.run("trace", event=first)
    check.assertEqual(len(trace), 2)
    second = trace[1]
    check.assertEqual(second["phase"], "submitted")
    check.assertEqual(second["candidate"], submitted["candidate"][:12])
    kinds = [e["kind"] for e in second["events"]]
    counts = dict(native_outbox=2, native_stop=1 if evidence == "open" else 2, correct=1, stored=1)
    counts.update(native_receipt_verified=0, verified=0, decision=0, merged=0)
    for name, n in counts.items():
        check.assertEqual(kinds.count(name), n, name)
    outcome = dict(simulated=True, host=host, version=run.pin, evidence=evidence, repause=repause)
    if evidence != "valid":
        status = "pending_or_unmatched" if evidence == "open" else "retained_unverified"
        return dict(outcome, status=status, child=None)
    receipt = run.run("approve", event=middle)
    check.assertIsInstance(receipt, str)
    last = run.run("finish", event=middle)
    child = run.run("row", event=last)
    check.assertEqual((child["parent"], child["payload"]["receipt"]), (middle, receipt))
    saved = run.run("submit", event=last)
    check.assertIn("candidate", saved)
    check.assertIsInstance(run.run("approve", event=last), str)
    check.assertIsNone(run.run("finish", event=last))
    check.assertEqual(run.run("supervise", event=first), dict(status="complete", event=last))
    trace = run.run("trace", event=first)
    for key in ("generation", "claims"):
        check.assertEqual([item[key] for item in trace], [1, 2, 1])
    for item in trace:
        check.assertEqual((item["host"], item["thread"]), (host, sim.TARGET[:12]))
        check.assertEqual(item["package05"]["digest"], run.pin)
        kinds = [e["kind"] for e in item["events"]]
        for name in ("stored", "native_receipt_verified", "verified", "decision", "merged"):
            check.assertEqual(kinds.count(name), 1, name)
    return dict(
        outcome, status="complete", claims=[s["claims"] for s in trace], prefix=saved["prefix"]
    )


if __name__ == "__main__":
    for target in ("codex", "antigravity"):
        with TemporaryDirectory(prefix="project05-") as tmp:
            print(encode(exercise(Path(tmp), target)))
