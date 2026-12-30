"""Explicit host switches in disposable copies. All receipts and identities are synthetic."""

from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from kernel03.graph import digest, encode
from verification import test_native_proof05 as sim
from verification import translation_lab05 as lab
from verification import translation_series05 as series
from verification import translation_skills05 as fixture
from verification.edition_chain05 import append


VERSION = "1.3.0"
TARGETS = {"codex": sim.TARGET, "antigravity": "44444444-4444-4444-8444-444444444444"}
FORWARD = ("codex", "antigravity", "codex")
BACK = ("antigravity", "codex", "antigravity")
NOTE = "仅供首批的合成说明"


class Handoff(series.Series):
    def __init__(self, root, hosts=FORWARD, *, skill=False):
        options = {}
        if skill:
            source = lab.ordinary(root, directory=True) / "fixture" / "SKILL.md"
            lab.exclusive(source, fixture.CONTENT)
            options = dict(
                source=source, skill_id="fixture", skill_version="2.3.4", expected=fixture.SHA
            )
        super().__init__(root, hosts[0], version=VERSION, host_handoff=True, **options)
        self.plan["host_handoff"] = self.plan.pop("same_session")
        self.plan["allowed_hosts"] = list(dict.fromkeys(hosts))
        for step, host in zip(self.plan["sequence"], hosts, strict=True):
            step.update(host=host, thread=TARGETS[host])


def _queue(home, d, codex, sidecar):
    from pull05 import plan, relay

    plan.install(home, d)
    first, second = d["allowed_hosts"]
    plan.bind(home, first, TARGETS[first], home)
    # Even a different, registered thread on the intended host cannot fill a blank.
    plan.bind(home, second, sim.SOURCE, home)
    args = (home, "switch", d["name"], first, TARGETS[first], "manual")
    check = TestCase()
    with check.assertRaisesRegex(ValueError, "会话或工作区"):
        relay.schedule(*args)
    plan.bind(home, second, TARGETS[second], home)
    with check.assertRaisesRegex(ValueError, "跳过前序"):
        relay.schedule(home, "skip", d["name"], second, TARGETS[second], "manual")
    append(codex, dict(type="session_meta", payload=dict(id=TARGETS["codex"])))
    sidecar.parent.mkdir(parents=True)
    append(sidecar, sim.ag_final(9, "合成历史"))
    return relay.schedule(*args, instruction=NOTE)


def check_recipient(b, row, parent):
    """Reject both a different host and another thread before the first real claim."""
    check = TestCase()
    m = b.meta()
    check.assertEqual((m["claims"], m["lease"], m["generation"]), (0, None, 1))
    check.assertNotIn("skill_receipt", m)
    check.assertNotIn("submit_token", m)
    check.assertEqual(m["thread"], row["target"])
    other = next(h for h in TARGETS if h != m["host"])
    for host, thread in ((other, TARGETS[other]), (m["host"], sim.SOURCE), (other, m["thread"])):
        with check.assertRaisesRegex(ValueError, "非绑定会话"):
            b.handle("claim", {"event": m["event"]}, host, thread)
    check.assertEqual(b.meta()["claims"], 0)
    if parent:
        check.assertEqual(
            set(parent),
            {
                "event",
                "host",
                "receipt",
                "candidate",
                "stage",
                "batch",
                "source",
                "prefix",
                "attachment",
                "segments",
            },
        )


def check_transfer(b, token, reply, *, instruction=None):
    from pull05.broker import Broker

    check = TestCase()
    m = b.meta()
    parent = b.seed.get("predecessor")
    if instruction is None:
        instruction = "" if parent else NOTE
    check.assertEqual(reply["instruction"], instruction)
    if "skill" in b.rt.state()["facts"]["request"]:
        check.assertEqual(reply["skill"]["text"].encode(), fixture.CONTENT)
    else:
        check.assertNotIn("skill", reply)
    if not parent:
        return
    with closing(Broker(b.home, parent["event"])) as old:
        previous = old.meta()
        check.assertEqual(previous["phase"], "closed")
        check.assertEqual(previous["merged"], parent["receipt"])
        check.assertEqual(previous["candidate"], parent["candidate"])
        check.assertNotEqual(previous["schedule_attempt"], m["schedule_attempt"])
        check.assertNotEqual(previous["lease"], token)
        if previous["lease"] is None:
            check.assertIn("revoked", old.status()["events"])
        else:
            check.assertNotIn(previous["lease"], encode(reply))
        check.assertNotIn(previous["turn"], encode(reply))
        check.assertNotIn(NOTE, encode(reply))
        confirm = dict(event=m["event"], token=previous["lease"], ack=m["ack"])
        if previous["lease"] is not None:
            with check.assertRaisesRegex(ValueError, "令牌失效"):
                b.handle("confirm", confirm, m["host"], m["thread"])
        confirm.update(token=token, ack=dict(m["ack"], previous_executor="snapshot"))
        with check.assertRaisesRegex(ValueError, "交接不符"):
            b.handle("confirm", confirm, m["host"], m["thread"])


def _permit(home, row, d):
    """Exercise the disabled preview and a copied previous grant only in the guarded fixture."""
    from automation import rules
    from pull05 import skills

    event = row["event"]
    preview = rules.main(
        ["skill-permit", "--home", str(home), "--event", event, "--business", lab.NAME]
    )
    grant = preview["grant"]
    path = lab.ROOT / "extensions" / ".local05" / f"skill-{event}.json"
    check = TestCase()
    check.assertEqual(Path(preview["path"]), path)
    check.assertFalse(grant["enabled"])
    check.assertEqual(grant["sha256"], fixture.SHA)
    check.assertEqual(grant["plan"], digest(d))
    p = row["payload"]
    check.assertEqual((grant["host"], grant["thread"]), (p["host"], row["target"]))
    binding = dict(event=event, host=p["host"], thread=row["target"])
    seed = dict(definition05=d, package05=p["package05"])
    with check.assertRaises(skills.SkillUnavailable):
        skills.authorize(seed, binding, grant)
    if row["parent"]:
        previous = lab.ordinary(path.with_name("skill-" + row["parent"] + ".json"))
        lab.exclusive(path, previous.read_bytes())
        with check.assertRaises(skills.SkillUnavailable):
            skills.authorize(seed, binding, grant)
        lab.ordinary(path).unlink()
    lab.exclusive(path, encode(dict(grant, enabled=True)).encode())
    skills.authorize(seed, binding, grant)
    return "event_only"


def observe(b, m):
    """Only the local synthetic reader can attest this event's own host, turn and input."""
    from pull05 import bridge, skills
    from pull05.broker import Broker

    check = TestCase()
    turn = bridge.check_answer(b, m)
    with check.assertRaisesRegex(ValueError, "未验证加载"):
        b.verify(m["thread"], turn)
    parent = b.seed.get("predecessor")
    if parent:
        with closing(Broker(b.home, parent["event"])) as old:
            stale = old.meta()["skill_receipt"]
            stale.pop("record_sha256")
        with check.assertRaisesRegex(ValueError, "未验证加载"):
            b.verify(
                m["thread"],
                turn,
                skill_observer=lambda *_: skills.HostLoad(stale, encode(stale).encode()),
            )
    check.assertEqual(b.meta()["phase"], "submitted")
    record = dict(m["skill"], turn=turn, load="loaded")

    def read(host, thread, actual):
        check.assertEqual((host, thread, actual), (m["host"], m["thread"], turn))
        return skills.HostLoad(record, encode(record).encode())

    b.verify(m["thread"], turn, skill_observer=read)


def action(home, packet, codex):
    from pull05 import bridge, plan, relay, scheduler

    sidecar = home / TARGETS["antigravity"] / ".system_generated" / "logs" / "transcript.jsonl"
    d, op = packet["plan"], packet["stage"]
    if op == "queue":
        return _queue(home, d, codex, sidecar)
    event = packet["event"]
    with scheduler.Scheduler(home) as q:
        row = q.get(event)
        p = row["payload"]
        if op == "permit":
            return _permit(home, row, d)
        if op == "retry":
            first = d["sequence"][0]
            return relay.schedule(
                home,
                packet["key"],
                d["name"],
                first["host"],
                first["thread"],
                "manual",
                instruction=NOTE,
            )
        if op == "rebind":
            from pull05.broker import Broker

            with closing(Broker(home, event)) as b:
                other = next(h for h in TARGETS if h != p["host"])
                b.control("pause")
                with TestCase().assertRaisesRegex(ValueError, "不能改派"):
                    b.control("resume", host=other, thread=TARGETS[other], text="试图换端")
                return b.control("resume")["phase"]
        if op == "conflict":
            other = next(h for h in TARGETS if h != p["host"])
            plan.bind(home, other, p["thread"], home)
            q.presence(p["thread"], "online")
        if op == "lost":
            with closing(plan._db(home)) as db, db:
                db.execute("DELETE FROM routes WHERE thread=?", (p["thread"],))
            q.presence(p["thread"], "online")
            return scheduler.run_once(home, event=event)[0]["status"]
        if op == "restore":
            return plan.bind(home, p["host"], p["thread"], home)
        if op == "external":
            q.presence(p["thread"], "online")
            return scheduler.run_once(home, event=event, deliver=TestCase().fail)[0]["status"]
        if op in ("conflict", "reserve"):
            if op == "reserve":
                q.presence(p["thread"], "online")
            return scheduler.run_once(home, event=event)[0]["status"]
        if op == "offline":
            q.presence(p["thread"], "offline")
            return scheduler.run_once(home, event=event)[0]["status"]
    host = p["host"]
    transcript = codex if host == "codex" else sidecar
    with (
        patch.object(bridge, "_sidecar", return_value=sidecar),
        patch.object(sim, "TARGET", TARGETS[host]),
    ):
        if op == "boundary" or (op == "approve" and packet.get("point") == "merged"):
            from verification.translation_handoff_recovery05 import checkpoint

            return checkpoint(home, packet, host, transcript)
        return series._action(home, packet, transcript, host)


def exercise(root, hosts, *, skill=False):
    run = Handoff(root, hosts, skill=skill)
    first = event = run.run("queue")
    check = TestCase()
    check.assertIsInstance(event, str)
    run.rollback()
    check.assertEqual(run.run("retry", event=first, key="switch"), first)
    check.assertIn("选版不符", run.run("retry", event=first, key="other")["rejected"])
    check.assertIn("锁定扩展", run.run("migrate", event=event)["rejected"])
    batches = []
    routes = [TARGETS[h] for h in hosts]
    for i, host in enumerate(hosts):
        row = run.run("row", event=event)
        p = row["payload"]
        check.assertEqual((row["target"], p["host"], p["thread"]), (routes[i], host, routes[i]))
        check.assertEqual((p["routes"], p["stage"], p["package05"]["digest"]), (routes, i, run.pin))
        check.assertEqual(row["state"], "pending")
        check.assertIsNone(row["attempt"])
        if i:
            check.assertEqual(row["parent"], batches[-1]["event"])
            check.assertEqual(p["receipt"], batches[-1]["receipt"])
            check.assertEqual(row["trigger"], "result")
            check.assertEqual(run.run("offline", event=event), "offline")
            check.assertIsNone(run.run("row", event=event)["attempt"])
            check.assertEqual(run.run("trace", event=first)[-1]["phase"], "not_materialized")
        if skill:
            check.assertEqual(run.run("permit", event=event), "event_only")
        saved = run.run("submit", event=event)
        check.assertIn("candidate", saved)
        check.assertIsNone(run.run("row", event=event)["child"])
        receipt = run.run("approve", event=event)
        check.assertIsInstance(receipt, str)
        check.assertIsNone(run.run("row", event=event)["child"])
        child = run.run("finish", event=event)
        check.assertEqual(run.run("finish", event=event), child)
        batches.append(dict(saved, event=event, receipt=receipt))
        event = child
    check.assertIsNone(event)
    trace = run.run("trace", event=first)
    check.assertEqual(len(trace), 3)
    for key in ("event", "turn", "receipt", "attempt"):
        check.assertEqual(len({s[key] for s in trace}), 3)
    for host, batch, item in zip(hosts, batches, trace, strict=True):
        check.assertEqual((item["host"], item["thread"]), (host, TARGETS[host][:12]))
        check.assertEqual(item["receipt"], batch["receipt"][:12])
        check.assertEqual(item["candidate"], batch["candidate"][:12])
        check.assertEqual(item["claims"], 1)
        kinds = [entry["kind"] for entry in item["events"]]
        for kind in ("native_outbox", "stored", "verified", "decision", "merged"):
            check.assertEqual(kinds.count(kind), 1)
        check.assertEqual(kinds.count("skill_loaded"), int(skill))
    check.assertEqual(
        run.run("supervise", event=first), dict(status="complete", event=batches[-1]["event"])
    )
    return dict(
        simulated=True,
        hosts=hosts,
        skill=skill,
        package=run.pin,
        prefixes=[b["prefix"][:12] for b in batches],
        receipts=[b["receipt"][:12] for b in batches],
        claims=[s["claims"] for s in trace],
    )


if __name__ == "__main__":
    for route in (FORWARD, BACK):
        with TemporaryDirectory(prefix="project05-") as tmp:
            print(encode(exercise(Path(tmp), route, skill=route == BACK)))
