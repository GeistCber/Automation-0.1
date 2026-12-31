"""P6 synthetic stop and operator-control boundaries. No native window or account access."""

from collections import Counter
from contextlib import closing
import json
from pathlib import Path
import sys
from unittest import TestCase
from unittest.mock import patch

from jobs.edition.preview_files import Evidence, private_root
from kernel03.graph import digest, encode, require
from verification import test_native_proof05 as sim
from verification import translation_lab05 as lab
from verification import translation_recovery05 as recovery
from verification.translation_series05 import Series

HOSTS = ("codex", "antigravity")
POLICY = {"confirmed": "resume_original_only", "submitted": "verify_retained_only"}


def _snapshot(b, host, held):
    """The operator can reconcile a stopped order, never claim it as another executor."""
    b.audit()
    m = b.meta()
    event = m["event"]
    generation = 1 if held == "confirmed" else 2
    require(
        (m["phase"], m["held"]) == ("paused", held)
        and m["generation"] == m["claims"] == generation
        and (m["host"], m["thread"]) == (host, sim.TARGET)
        and b.status()["batch"] == recovery.BATCH
        and b.blocked()
        and m["lease"] is None
        and "submit_token" not in m
        and m["stop"]["reason"] == "native_interrupt",
        "接管前须核实原会话、批次、停因和旧权限撤销",
    )
    signals = b.stop_evidence()["signals"]
    expected = (
        [("codex.turn_aborted", True), ("codex.Interrupt", False)]
        if host == "codex"
        else [("antigravity.Stop", True)]
    )
    turn = m["native_link"]["turn"]
    require(
        [(s["source"], s["applied"]) for s in signals] == expected
        and all(s["turn"] == turn for s in signals),
        "停止信号来源、轮次或去重依据不符",
    )
    owners = b.sql.execute(
        "SELECT event,generation FROM stops.owners WHERE scope=?", (b.scope,)
    ).fetchall()
    require(
        owners == ([(event, generation)] if held == "submitted" else [])
        and (held == "submitted") == bool(m.get("candidate")),
        "未收存时应释放占用，已收存时仅保留原候选占用",
    )
    return dict(
        simulated=True,
        actor="fixture-operator",
        permitted="hold_and_reconcile_only",
        host=host,
        event=event,
        scope=b.scope,
        attempt=m["schedule_attempt"],
        batch=recovery.BATCH,
        generation=generation,
        turn=turn,
        held=held,
        proof=digest(m["stop"]),
        sources=[s["source"] for s in signals],
        reason=m["stop"]["proof"]["reason"],
        candidate=m.get("candidate"),
        decision=POLICY[held],
    )


def _control(b, queue, p):
    """Test fixture authorization is checked here. It is not a production access mechanism."""
    name = b.seed["definition05"]["name"]
    host, event, held = p["host"], p["event"], p["held"]
    record = _snapshot(b, host, held)
    before = b.meta()
    test = TestCase()
    args = {"event": event}
    other = next(target for target in HOSTS if target != host)
    with test.assertRaisesRegex(ValueError, "非绑定会话"):
        b.handle("claim", args, other, sim.TARGET)
    if p["action"] == "take":
        with test.assertRaisesRegex(ValueError, "已停止"):
            b.handle("claim", args, host, sim.TARGET)
        queue.hold(name, "stop", "fixture operator " + digest(record))
    else:
        require(p["action"] == "release", "未知控制动作")
        saved = Evidence(b.home.parent).document(held + ".json", digest(record))
        require(saved == record, "重开时接管范围已变")
    require(queue.get(event)["hold"] == "stop", "接管期间调度未冻结")
    with test.assertRaisesRegex(ValueError, "调度已暂停"):
        b.control("resume")
    if p["action"] == "release":
        queue.resume(name, "fixture operator " + digest(record))
        with test.assertRaisesRegex(ValueError, "不能改派"):
            b.control("resume", host=other, thread=sim.TARGET)
        if held == "submitted":
            with test.assertRaisesRegex(ValueError, "已有结果"):
                b.control("resume", host=host, thread=sim.TARGET)
    require(b.meta() == before and b.blocked(), "调度恢复不得解除业务暂停")
    b.audit()
    return record


def worker():
    """Reopen only an already interrupted synthetic order in its disposable installation."""
    from automation.plugins import registered
    from pull05 import bridge
    from pull05.broker import Broker
    from pull05.scheduler import Scheduler

    p = json.load(sys.stdin)
    home = private_root(Path.cwd())
    require(
        p["host"] in HOSTS
        and p["held"] in POLICY
        and home.name == "work"
        and home.parent.name == "project05-" + p["host"]
        and home.parent.parent.name == "controls"
        and lab.ROOT == home.parent / "code",
        "仅允许接管合成样本",
    )
    with (
        lab._guard(home),
        registered(),
        patch.object(bridge, "signal", side_effect=AssertionError("禁止通知")),
        patch.object(bridge, "_codex", side_effect=AssertionError("禁止探测")),
        patch.object(bridge, "_sidecar", side_effect=AssertionError("禁止探测")),
        Scheduler(home) as q,
        closing(Broker(home, p["event"])) as b,
    ):
        output = _control(b, q, p)
    print(encode(output))


def _host(folder, host):
    folder.mkdir()
    series = Series(folder, host)
    first = series.run("queue")
    require("candidate" in series.run("submit", event=first), "首批未收存")
    # Only the fixed synthetic first batch receives a fixture vote, so batch two can start.
    receipt = series.run("approve", event=first)
    event = series.run("finish", event=first)
    row = series.run("row", event=event)
    require(row["payload"]["receipt"] == receipt and row["parent"] == first, "接续回执错位")

    def act(op, state=None):
        result = series.run(
            "recovery", event=event, first=first, op=op, state=state, evidence="missing"
        )
        if op in ("start", "store"):
            require("stop" in result, "缺少合成停止")
            return result
        require(result == "checked", "未核实 " + op)

    def operator(held, action):
        return series._process(
            "from verification.host_control05 import worker;worker()",
            [],
            dict(event=event, host=host, held=held, action=action),
        )

    def intervene(held, state):
        record = operator(held, "take")
        require(record["proof"] == digest(state["stop"]), "重开后停止凭据改变")
        lab.exclusive(folder / (held + ".json"), encode(record).encode())
        require(operator(held, "release") == record, "重开后接管记录改变")
        act(held, state)
        return record

    # Keep all synthetic leases and reply envelopes transient. Only allowlisted facts are saved.
    corrected = act("start")
    first_stop = intervene("confirmed", corrected)
    stored = act("store", corrected)
    second_stop = intervene("submitted", stored)
    require(first_stop["turn"] != second_stop["turn"], "两次领取不能复用旧轮次")
    act("repause", stored)
    act("unverified", stored)
    trace = series.run("trace", event=first)
    act("unverified", stored)
    require(series.run("trace", event=first) == trace, "重开后重复派发或候选变化")
    current = series.run("row", event=event)
    require(
        len(trace) == 2
        and current["state"] == "delivered"
        and current["attempt"] == first_stop["attempt"] == second_stop["attempt"]
        and current["payload"] == row["payload"]
        and not current["decision"]
        and not current["child"],
        "同一尝试被替换、结案或生成后继",
    )
    middle = trace[1]
    counts = Counter(row["kind"] for row in middle["events"])
    forbidden = {"native_receipt_verified", "verified", "decision", "merged"}
    require(
        middle["phase"] == "submitted"
        and middle["candidate"] == second_stop["candidate"][:12] == stored["candidate"][:12]
        and middle["host"] == host
        and middle["package05"]["digest"] == series.pin
        and middle["claims"] == middle["generation"] == 2
        and counts["native_outbox"] == counts["native_stop"] == 2
        and counts["stored"] == counts["correct"] == counts["pause"] == 1
        and counts["resume"] == 3
        and not forbidden.intersection(counts),
        "纠正、暂停、恢复或唯一收存证据不符",
    )
    lab.exclusive(folder / "trace.json", encode(trace).encode())
    return dict(
        simulated=True,
        release=series.pin,
        host=host,
        batch=middle["batch"],
        signals=first_stop["sources"],
        reason=first_stop["reason"],
        status="retained_unverified",
        claims=middle["claims"],
        corrections=counts["correct"],
        stops=counts["native_stop"],
        pauses=counts["pause"],
        resumes=counts["resume"],
        control=[first_stop["decision"], second_stop["decision"]],
        stored=counts["stored"],
        candidate=middle["candidate"],
        merged=counts["merged"],
        child=current["child"],
    )


def run(root: Path) -> dict:
    """Use two isolated installations sequentially. An existing run cannot be resumed implicitly."""
    require(root.name == "controls" and root.parent.name.startswith("project05-"), "需控制实验副本")
    require(not any(private_root(root).iterdir()), "须使用空白控制实验副本")
    results = {}
    for host in HOSTS:
        results[host] = _host(root / ("project05-" + host), host)
    report = dict(
        simulated=True,
        real_window_verified=False,
        takeover="fixture_operator_control_only",
        hosts=results,
    )
    lab.exclusive(root / "trace.json", encode(report).encode())
    return report
