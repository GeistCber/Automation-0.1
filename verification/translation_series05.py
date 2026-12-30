"""Three synthetic batches in one disposable installation, with separate worker processes."""

from contextlib import closing
from hashlib import sha256
from importlib import import_module
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

from kernel03.graph import digest, encode, load, require
from verification import test_native_proof05 as sim
from verification import translation_lab05 as lab
from verification.edition_chain05 import append
from verification.test_project_translation05 import material, proposal


VERSION = "1.2.0"


def candidate(index):
    doc = proposal()
    doc["paragraphs"][0] += f"第{index + 1}批。"
    return doc


class Series(lab.Lab):
    def __init__(self, root, host="codex", *, version=VERSION, **options):
        super().__init__(root)
        build = import_module("packages.project-translation.skill_draft")
        folder = root / version
        self.pin = build.create(version, folder, **(options or {"same_session": True}))
        self.rules("install", "--source", str(folder), "--expected", self.pin)
        self.rules("select", "--business", lab.NAME, "--version", version, "--expected", self.pin)
        steps = []
        for start in (2, 4, 6):
            name = f"essay.P{start}-{start + 1}"
            batch = self.home / "batches" / name
            task = dict(material(batch), first=start, last=start + 1)
            lab.exclusive(batch / "batch.json", encode(task).encode())
            steps.append(dict(host=host, scope=[dict(batch=name, sha256=digest(task))]))
        self.plan = dict(
            load(lab.SOURCE / "definition.json"),
            same_session=self.pin,
            native=True,
            events=["manual", "result"],
            allowed_hosts=[host],
            scope=steps[0]["scope"],
            sequence=steps,
        )

    def run(self, stage, **args):
        return self._process(
            "from verification.translation_series05 import worker;worker()",
            [],
            dict(stage=stage, plan=self.plan, **args),
        )

    def rollback(self):
        self.rules(
            "rollback", "--business", lab.NAME, "--version", lab.VERSION, "--expected", lab.EXPECTED
        )


def _queue(home, d, host, transcript):
    from pull05 import plan, relay, scheduler

    plan.install(home, d)
    plan.bind(home, host, sim.TARGET, home)
    if host == "codex":
        append(transcript, dict(type="session_meta", payload=dict(id=sim.TARGET)))
    else:
        transcript.parent.mkdir(parents=True)
        append(transcript, sim.ag_final(9, "合成历史"))
    event = relay.schedule(home, "series", d["name"], host, sim.TARGET, "manual")
    with scheduler.Scheduler(home) as q:
        p = q.get(event)["payload"]
        require(p["routes"] == [sim.TARGET] * len(d["sequence"]), "路由不符")
        require(p["package05"]["digest"] == d["same_session"], "新单未冻结选版")
    return event


def _prepare(home, d, event):
    from pull05 import relay, scheduler

    check = TestCase()
    adapter, frozen, parent = relay.sequence_inputs(home, event)
    check.assertEqual(frozen, d)
    with scheduler.Scheduler(home) as q:
        row = q.get(event)
        i = row["payload"]["stage"]
        q.presence(sim.TARGET, "offline")
        check.assertEqual(scheduler.run_once(home, event=event)[0]["status"], "offline")
        q.presence(sim.TARGET, "busy")
        check.assertEqual(scheduler.run_once(home, event=event)[0]["status"], "busy")
        q.presence(sim.TARGET, "online", ttl=300)
    batch = d["sequence"][i]["scope"][0]["batch"]
    folder = home / "batches" / batch
    parts = adapter.reading_for(home, d, parent)
    for name, raw in parts.items():
        lab.exclusive(folder / "reading" / (name + ".txt"), raw)
    prior = ["前一段。"]
    for n in range(i):
        prior.extend(candidate(n)["paragraphs"])
    context = parts["context"].decode().split("{", 1)[1]
    check.assertEqual(json.loads("{" + context)["previous"], prior[-3:])
    return row, parent, prior


def _notify(home, event, host, transcript, generation=1):
    from pull05 import bridge

    args = dict(source=sim.SOURCE) if host == "codex" else {}
    packet = bridge.pump(home, host, sim.TARGET, expected=event, **args)
    require(packet["event"] == event, "投递目标事件不符")
    if host == "codex":
        append(transcript, sim.event("task_started"), sim.message(packet["message"]))
        return None
    # A resumed generation consumes additional steps in the same transcript.
    step = json.loads(transcript.read_bytes().splitlines()[-1])["step_index"] + 1
    prompt = bridge.consume(home, sim.TARGET, f"native/{event}/{generation}")
    append(transcript, sim.ag_message(step, prompt), sim.ag_call(step + 1))
    return step


def _submit(home, d, event, host, transcript):
    from pull05 import relay
    from pull05.broker import Broker
    from pull05.exercise import receive

    check = TestCase()
    row, parent, prior = _prepare(home, d, event)
    i = row["payload"]["stage"]
    batch = d["sequence"][i]["scope"][0]["batch"]
    folder = home / "batches" / batch
    step = _notify(home, event, host, transcript)
    with closing(Broker(home, event)) as b:
        if "host_handoff" in d:
            from verification.translation_handoff05 import check_recipient

            check_recipient(b, row, parent)
        token, confirm = receive(b)
        reply = confirm()
        check.assertEqual(reply["predecessor"], parent)
        check.assertEqual(b.seed["package05"], row["payload"]["package05"])
        source = json.loads(reply["work"].rsplit("\n", 1)[1])
        check.assertEqual(source["prefix"], digest(prior))
        check.assertEqual(source["batch"]["id"], batch)
        if "host_handoff" in d:
            from verification.translation_handoff05 import check_transfer

            check_transfer(b, token, reply)
        else:
            check.assertNotIn("skill", reply)
        check.assertEqual(home / source["candidate"], folder / "candidate.json")
        if i:
            ack = b.meta()["ack"]
            check.assertEqual(ack["last_effect"], parent["receipt"])
            check.assertEqual(ack["last_batch"], d["sequence"][i - 1]["scope"][0]["batch"])
            check.assertEqual(ack["previous_executor"], d["sequence"][i - 1]["host"])
            check.assertEqual(parent["stage"], i - 1)
            check.assertEqual(parent["event"], row["parent"])
            with check.assertRaisesRegex(ValueError, "交接不符"):
                b.handle(
                    "confirm",
                    dict(event=event, token=token, ack=dict(ack, last_effect="0" * 64)),
                    host,
                    sim.TARGET,
                )
        lab.exclusive(folder / "candidate.json", encode(candidate(i)).encode())
        receipt = b.adapter.receipt(home, source)
        check.assertEqual(receipt["file"], source["candidate"])
        answer = dict(attempt=source["attempt"], batch=batch, rows=[receipt])
        payload = dict(event=event, token=token, answer=answer)
        result = b.handle("submit", payload, host, sim.TARGET)
        check.assertEqual(result["status"], "stored")
        replay = b.handle("submit", payload, host, sim.TARGET)
        check.assertEqual(replay, dict(status="duplicate", candidate=result["candidate"]))
        with check.assertRaisesRegex(ValueError, "尚无合入"):
            relay.finish(home, event)
    if host == "codex":
        append(transcript, sim.execution(encode(result)), sim.event("task_complete"))
    else:
        echo = sim.step(step + 2, "GENERIC", content=encode(result), exit_code=0)
        append(transcript, echo, sim.ag_final(step + 3))
    return dict(batch=batch, prefix=source["prefix"], candidate=result["candidate"])


def _decide(home, event, choice, definition, *, decision_only=False):
    """Simulate an operator only on the fixed, synthetic fixture in this test module."""
    from pull05 import bridge, ownership, relay
    from pull05.broker import Broker

    check = TestCase()
    with closing(Broker(home, event)) as b:
        m = b.meta()
        check.assertEqual(b.seed["definition05"], definition)
        check.assertEqual(m["thread"], sim.TARGET)
        check.assertEqual(m["phase"], "review" if decision_only else "submitted")
        batches = [s["scope"][0]["batch"] for s in definition["sequence"]]
        check.assertEqual(batches, ["essay.P2-3", "essay.P4-5", "essay.P6-7"])
        index = batches.index(m["answer"]["batch"])
        check.assertEqual(m["answer"]["rows"][0]["sha256"], digest(candidate(index)))
        if "host_handoff" in definition and "skill" in m:
            from verification.translation_handoff05 import observe

            observe(b, m)
    check.assertEqual(bridge.reconcile(home, event)["status"], "review")
    with closing(Broker(home, event)) as b:
        m = b.meta()
        with check.assertRaisesRegex(ValueError, "明确批准"):
            ownership.merge(b, m["candidate"])
        with check.assertRaisesRegex(ValueError, "尚无合入"):
            relay.finish(home, event)
        b.decide(b.rt.state()["pending"]["token"], choice)
        if choice == "reject":
            check.assertIsNone(relay.finish(home, event))
            return b.status()["phase"]
        with check.assertRaisesRegex(ValueError, "尚无合入"):
            relay.finish(home, event)
        if decision_only:
            return b.status()["phase"]
        record = ownership.merge(b, m["candidate"])
        check.assertEqual(record["status"], "merged")
        check.assertEqual(ownership.merge(b, m["candidate"])["status"], "duplicate")
        return record["receipt"]


def _action(home, packet, transcript, host=None):
    from pull05 import bridge, plan, relay, scheduler

    d = packet["plan"]
    host = host or d["allowed_hosts"][0]
    op = packet["stage"]
    if op == "queue":
        return _queue(home, d, host, transcript)
    if op == "check":
        return plan.check(d)
    event = packet["event"]
    if op == "submit":
        return _submit(home, d, event, host, transcript)
    if op == "recovery":
        from verification.translation_recovery05 import step

        return step(home, event, host, transcript, packet)
    if op == "fault":
        from verification.translation_crash05 import checkpoint

        return checkpoint(home, event, host, transcript, packet)
    if op in ("approve", "reject"):
        return _decide(home, event, op, d, decision_only=packet.get("decision_only", False))
    if op == "finish":
        with TestCase().assertRaisesRegex(ValueError, "只能按定义"):
            relay.finish(home, event, "copy-audit")
        child = relay.finish(home, event)
        require(relay.finish(home, event) == child, "重开生成重复后继")
        return child
    if op == "trace":
        return bridge.trace(home, event)["chain"]
    if op == "supervise":
        return bridge.supervise(home, event, seconds=5)
    if op == "retry":
        return relay.schedule(home, packet["key"], d["name"], host, sim.TARGET, "manual")
    if op == "migrate":
        from automation.migration import migrate

        return migrate(
            home, event, lab.NAME, lab.VERSION, lab.EXPECTED, plan.sequence_pin(d), "测试"
        )
    if op == "prepare":
        adapter, frozen, parent = relay.sequence_inputs(home, event)
        parts = adapter.reading_for(home, frozen, parent)
        return digest([(name, sha256(raw).hexdigest()) for name, raw in parts.items()])
    with scheduler.Scheduler(home) as q:
        if op == "hold":
            q.hold(d["name"], "wait", "合成暂停")
            return scheduler.run_once(home, event=event)[0]["status"]
        if op == "resume":
            return q.resume(d["name"], "合成恢复")
        if op == "row":
            return q.get(event)
        if op == "ambiguous":
            return plan.bind(home, host, sim.SOURCE, home)
        require(op == "tamper", "未知验证操作")
        envelope = q.box.get(event)["payload"]
        envelope["data"].update(packet["changes"])
        with q.box.atomic():
            q.db.execute(
                "UPDATE wake_events SET payload=? WHERE event=?",
                (scheduler._body(envelope), event),
            )
        return None


def worker():
    from automation.plugins import registered
    from pull05 import bridge

    home = lab.ordinary(Path.cwd(), directory=True)
    packet = json.load(sys.stdin)
    d = packet["plan"]
    require(
        home.name == "work"
        and home.parent.name.startswith("project05-")
        and lab.ROOT == home.parent / "code"
        and (
            (d["business"] == lab.NAME and d["name"] == "project-translation-intake")
            or (packet["stage"] == "check" and d["business"] == "edition")
        ),
        "仅接受合成测试副本",
    )
    transcript = home / "synthetic.jsonl"
    ag = home / sim.TARGET / ".system_generated" / "logs" / "transcript.jsonl"
    with (
        lab._guard(home, synthetic_review=packet["stage"] in ("approve", "reject")),
        registered(),
        patch.object(bridge, "_codex", return_value=transcript),
        patch.object(bridge, "_sidecar", return_value=ag),
        patch.object(bridge.hook, "registered_stop", return_value=True),
        patch.object(bridge, "signal", return_value="pending"),
        patch.object(sim, "TURN", str(uuid4())),
    ):
        try:
            if "host_handoff" in d and packet["stage"] != "check":
                from verification.translation_handoff05 import action

                output = action(home, packet, transcript)
            else:
                output = _action(
                    home, packet, transcript if d["allowed_hosts"][0] == "codex" else ag
                )
        except ValueError as exc:
            output = dict(rejected=str(exc))
    print(encode(output))


def exercise(root, host):
    run = Series(root, host)
    first = event = run.run("queue")
    require(isinstance(event, str), str(event))
    run.rollback()
    check = TestCase()
    check.assertEqual(run.run("retry", event=first, key="series"), first)
    check.assertIn("选版不符", run.run("retry", event=first, key="other")["rejected"])
    batches = []
    for index in range(3):
        if index:
            check.assertEqual(run.run("hold", event=event), "held")
            check.assertIn("暂停", run.run("prepare", event=event)["rejected"])
            check.assertIsNone(run.run("resume", event=event)["hold"])
        saved = run.run("submit", event=event)
        check.assertIn("candidate", saved)
        receipt = run.run("approve", event=event)
        check.assertIsInstance(receipt, str)
        check.assertIsNone(run.run("row", event=event)["child"])
        child = run.run("finish", event=event)
        if index < 2:
            check.assertIsInstance(child, str)
            row = run.run("row", event=child)
            check.assertEqual(
                (row["parent"], row["trigger"], row["state"]), (event, "result", "pending")
            )
            check.assertEqual(row["payload"]["receipt"], receipt)
            check.assertEqual(run.run("trace", event=first)[-1]["phase"], "not_materialized")
        else:
            check.assertIsNone(child)
        batches.append(dict(saved, receipt=receipt, event=event))
        event = child
    trace = run.run("trace", event=first)
    check.assertEqual(len(trace), 3)
    check.assertEqual(len({s["turn"] for s in trace}), 3)
    for item, batch in zip(trace, batches):
        check.assertEqual(item["host"], host)
        check.assertEqual(item["thread"], sim.TARGET[:12])
        check.assertEqual(item["package05"]["digest"], run.pin)
        check.assertEqual(item["claims"], 1)
        check.assertEqual(item["receipt"], batch["receipt"][:12])
        check.assertEqual(item["candidate"], batch["candidate"][:12])
        kinds = [e["kind"] for e in item["events"]]
        for name in ("native_outbox", "stored", "verified", "decision", "merged"):
            check.assertEqual(kinds.count(name), 1)
    check.assertEqual(
        run.run("supervise", event=first), dict(status="complete", event=batches[-1]["event"])
    )
    return dict(simulated=True, host=host, version=run.pin, batches=batches)


if __name__ == "__main__":
    for target in ("codex", "antigravity"):
        with TemporaryDirectory(prefix="project05-") as tmp:
            print(encode(exercise(Path(tmp), target)))
