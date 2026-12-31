"""Four isolated, synthetic routes. Never connects to a host or accepts a project path."""

import argparse
from contextlib import closing
from hashlib import sha256
from importlib import import_module
import io
import json
import os
from pathlib import Path
import sys
import tempfile
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

from kernel03.graph import digest, encode, load, require
from verification import host_control05, host_triggers05, reuse05, volume05
from verification import test_native_proof05 as sim
from verification import translation_lab05 as lab
from verification import translation_skills05 as fixture
from verification.edition_chain05 import append
from verification.reuse_samples05 import TEXTS, sample
from verification.translation_handoff05 import TARGETS, check_recipient
from verification.translation_series05 import _notify


NAME = "project-translation-route"
ROUTES = {
    "codex": ("codex",) * 3,
    "antigravity": ("antigravity",) * 3,
    "forward": ("codex", "antigravity", "antigravity"),
    "reverse": ("antigravity", "codex", "codex"),
}
BATCHES = ("bank.P1-2", "square.P1-1", "east.P1-1")


def inputs(label, release):
    project, charter = sample("city")
    first = ROUTES[label][0]
    project.update(host=first, thread=TARGETS[first], release=release)
    charter.update(project=digest(project))
    steps = [
        dict(batch=batch, host=host, thread=TARGETS[host])
        for batch, host in zip(BATCHES, ROUTES[label], strict=True)
    ]
    route = dict(version=1, owner=charter["roles"]["owner"], charter=digest(charter), steps=steps)
    return project, charter, route


def prior(home, n):
    from jobs.edition.preview_files import Evidence
    from kernel03.runtime import Runtime
    from pull05 import publication

    if n == 1:
        return None
    folder = home.parent / f"batch-{n - 1:04d}"
    seal = load(lab.ordinary(home.parent / (folder.name + ".accepted.json")))
    event = seal["event"]
    e = Evidence(folder)
    name = f"native05-{event}.sqlite3"
    with e.database(name), closing(Runtime(e.path(name), readonly=True)) as rt:
        m, _, _ = publication.inspect_order(rt, event)
        require(m["phase"] == "closed" and m["merged"] == seal["receipt"], "前批未交付")
        return m


def permit(home, row, old, business=NAME):
    from automation import rules
    from pull05 import plan, skills

    event = row["event"]
    preview = rules.main(
        ["skill-permit", "--home", str(home), "--event", event, "--business", business]
    )
    grant = preview["grant"]
    path = lab.ROOT / "extensions" / ".local05" / f"skill-{event}.json"
    d = plan.active(home, "city")
    payload = row["payload"]
    binding = dict(event=event, host=payload["host"], thread=row["target"])
    seed = dict(definition05=d, package05=payload["package05"])
    require(
        Path(preview["path"]) == path
        and not grant["enabled"]
        and grant["sha256"] == fixture.SHA
        and grant["plan"] == digest(d)
        and all(grant[k] == v for k, v in binding.items()),
        "许可预览不符",
    )
    check = TestCase()
    with check.assertRaises(skills.SkillUnavailable):
        skills.authorize(seed, binding, grant)
    if old:
        src = lab.ordinary(path.with_name("skill-" + old["event"] + ".json"))
        lab.exclusive(path, src.read_bytes())
        with check.assertRaises(skills.SkillUnavailable):
            skills.authorize(seed, binding, grant)
        lab.ordinary(path).unlink()
    lab.exclusive(path, encode(dict(grant, enabled=True)).encode())
    skills.authorize(seed, binding, grant)
    return digest(grant)


def observe(b, n, filename="simulated-load.json"):
    from pull05 import bridge, skills

    m = b.meta()
    turn = bridge.check_answer(b, m)
    check = TestCase()
    with check.assertRaisesRegex(ValueError, "未验证加载"):
        b.verify(m["thread"], turn)
    if n > 1:
        stale = load(lab.ordinary(b.home.parent / f"batch-{n - 1:04d}" / "simulated-load.json"))
        with check.assertRaisesRegex(ValueError, "未验证加载"):
            b.verify(
                m["thread"],
                turn,
                skill_observer=lambda *_: skills.HostLoad(stale, encode(stale).encode()),
            )
    require(b.meta()["phase"] == "submitted", "无凭据不得进入复核")
    path = b.home / filename
    reuse05.save(path, dict(m["skill"], turn=turn, load="loaded"))

    def read(host, thread, actual):
        require((host, thread, actual) == (m["host"], m["thread"], turn), "模拟加载目标不符")
        raw = lab.ordinary(path).read_bytes()
        return skills.HostLoad(json.loads(raw), raw)

    b.verify(m["thread"], turn, skill_observer=read)
    return b.meta()["skill_receipt"]


def submit(home, n, host, transcript, packet):
    from pull05 import bridge
    from pull05.broker import Broker
    from pull05.exercise import receive
    from pull05.scheduler import Scheduler

    event = packet["event"]
    old = prior(home, n)
    with Scheduler(home) as queue:
        queue.presence(sim.TARGET, "online", ttl=300)
        row = queue.get(event)
    grant = permit(home, row, old)
    if n == 1:
        # Neither a missing connection nor missing Stop support can consume a notification.
        with patch.object(
            bridge, "_codex" if host == "codex" else "_sidecar", return_value=home / "absent.jsonl"
        ):
            with TestCase().assertRaisesRegex(ValueError, "无法固定"):
                bridge.pump(home, host, sim.TARGET, expected=event)
        if host == "antigravity":
            with patch.object(bridge.hook, "registered_stop", return_value=False):
                require(
                    bridge.pump(home, host, sim.TARGET, expected=event)["status"]
                    == "stop_hook_needed",
                    "缺少停止连接仍尝试通知",
                )
        with closing(Broker(home, event)) as b:
            require("native_link" not in b.meta() and not b.meta()["claims"], "缺连接却投递")
    step = _notify(home, event, host, transcript)
    check = TestCase()
    with closing(Broker(home, event)) as b:
        check_recipient(b, row, None)
        token, confirm = receive(b)
        reply = confirm()
        m = b.meta()
        src = json.loads(reply["work"].rsplit("\n", 1)[1])
        require(
            src == b.seed["fixed"]["source"]
            and reply["skill"]["text"].encode() == fixture.CONTENT
            and m["ack"]["next_batch"] == BATCHES[n - 1]
            and m["host"] == host,
            "非本批指定任务",
        )
        for entry in src["attachments"]:
            raw = lab.ordinary(home / entry["file"]).read_bytes()
            require(
                len(raw) == entry["bytes"] and sha256(raw).hexdigest() == entry["sha256"],
                "附件不符",
            )
        if old:
            transfer = src["transfer"]
            require(
                old["lease"]
                and old["lease"] not in encode(reply)
                and old["turn"] not in encode(reply)
                and old["event"] == transfer["event"]
                and old["merged"] == transfer["receipt"] == m["ack"]["last_effect"]
                and old["host"] == m["ack"]["previous_executor"]
                and old["schedule_attempt"] != m["schedule_attempt"],
                "交接断链或沿用旧执行凭据",
            )
            with check.assertRaisesRegex(ValueError, "令牌失效"):
                b.handle(
                    "confirm", dict(event=event, token=old["lease"], ack=m["ack"]), host, sim.TARGET
                )
            with check.assertRaisesRegex(ValueError, "交接不符"):
                b.handle(
                    "confirm",
                    dict(event=event, token=token, ack=dict(m["ack"], last_effect="stale")),
                    host,
                    sim.TARGET,
                )
        doc = dict(paragraphs=packet["paragraphs"], notes=["人工样例对齐段落和注号"], issues=[])
        lab.exclusive(home / src["candidate"], encode(doc).encode())
        answer = dict(
            attempt=src["attempt"], batch=src["batch"]["id"], rows=[b.adapter.receipt(home, src)]
        )
        data = dict(event=event, token=token, answer=answer)
        result = b.handle("submit", data, host, sim.TARGET)
        require(
            result["status"] == "stored"
            and b.handle("submit", data, host, sim.TARGET)
            == dict(status="duplicate", candidate=result["candidate"]),
            "重复收存",
        )
        with check.assertRaisesRegex(ValueError, "冲突结果"):
            b.handle("submit", dict(data, answer=dict(answer, batch="late")), host, sim.TARGET)
    if host == "codex":
        append(transcript, sim.execution(encode(result)), sim.event("task_complete"))
    else:
        append(
            transcript,
            sim.step(step + 2, "GENERIC", content=encode(result), exit_code=0),
            sim.ag_final(step + 3),
        )
    preview = dict(
        host=host,
        thread=sim.TARGET,
        attempt=m["schedule_attempt"],
        ack=m["ack"],
        transfer=src["transfer"],
        permit=grant,
        lease_sha256=digest(token),
        candidate=result["candidate"],
        submission=digest(doc),
        rejected=[
            "wrong-host",
            "wrong-thread",
            "cross-bound",
            "missing-permit",
            "missing-load",
            "late-conflict",
        ]
        + (["missing-link"] if n == 1 else [])
        + (["missing-stop"] if n == 1 and host == "antigravity" else [])
        + (["old-permit", "old-lease", "wrong-ack", "old-load"] if old else []),
    )
    if old and old["host"] != host:
        reuse05.save(home / "interrupted.json", dict(preview, event=event, exit_code=78))
        os._exit(78)
    return recover(home, n, event, preview)


def recover(home, n, event, preview):
    from pull05 import bridge
    from pull05.broker import Broker

    with closing(Broker(home, event)) as b:
        m = b.meta()
        require(
            m["candidate"] == preview["candidate"]
            and m["claims"] == 1
            and m["phase"] == "submitted"
            and m["schedule_attempt"] == preview["attempt"]
            and m["ack"] == preview["ack"]
            and digest(m["lease"]) == preview["lease_sha256"]
            and m["thread"] == sim.TARGET
            and m["answer"]["rows"][0]["sha256"] == preview["submission"],
            "重开非原事件、原领取或原稿",
        )
        record = observe(b, n)
    require(bridge.reconcile(home, event)["status"] == "review", "未进入审校")
    return dict(preview, load=record)


def action(root, home, p, host, transcript, *, receive=False):
    from jobs.edition import volume
    from pull05.broker import Broker

    op = import_module("packages.project-translation.route_operator")
    stage, packet, n = p["stage"], p["packet"], p["sequence"]
    if stage == "submit":
        return submit(home, n, host, transcript, packet)
    if stage == "recover":
        prior_attempt = load(lab.ordinary(home / "interrupted.json"))
        require(prior_attempt["event"] == packet["event"], "重开事件不符")
        return recover(home, n, packet["event"], prior_attempt)
    if stage in ("pause", "resume", "counts"):
        return volume05._call(root, home, p)
    if stage == "decide":
        with closing(Broker(home, packet["event"])) as b:
            packet["data"]["token"] = b.rt.state()["entry"]
    if stage not in ("next", "prepare", "enqueue", "seal", "boundary", *volume.FINAL):
        packet = dict(packet, sequence=n)
    raw = io.TextIOWrapper(io.BytesIO(encode(packet).encode()))
    with patch.object(sys, "stdin", raw):
        result = op.main(
            ["--root", str(root), "--pin", p["pin"], stage] + (["--receive"] if receive else [])
        )
    if stage == "prepare" and not transcript.exists():
        transcript.parent.mkdir(parents=True, exist_ok=True)
        append(
            transcript,
            dict(type="session_meta", payload=dict(id=sim.TARGET))
            if host == "codex"
            else sim.ag_final(9 + n * 10, "已有合成会话"),
        )
    return result


def worker(execute=action):
    from automation.plugins import registered
    from pull05 import bridge

    p = json.load(sys.stdin)
    name, n = p["name"], p["sequence"]
    project, charter, route = inputs(name, p["release"])
    cwd = lab.ordinary(Path.cwd(), directory=True)
    root = cwd.parent
    require(
        cwd.name == "work"
        and root.name == "project05-" + name
        and lab.ROOT == root / "code"
        and type(n) is int
        and 1 <= n <= 3,
        "仅限合成副本",
    )
    for file, data in (("project", project), ("charter", charter), ("route", route)):
        require(load(lab.ordinary(root / (file + ".json"))) == data, "合成范围已改变")
    home = root / f"batch-{n:04d}"
    host = ROUTES[name][n - 1]
    codex = home / "synthetic.jsonl"
    ag = home / TARGETS["antigravity"] / ".system_generated" / "logs" / "transcript.jsonl"
    with (
        lab._guard(home, synthetic_review=p["stage"] == "decide"),
        registered(),
        patch.object(bridge, "_codex", return_value=codex),
        patch.object(bridge, "_sidecar", return_value=ag),
        patch.object(bridge.hook, "registered_stop", return_value=True),
        patch.object(bridge, "signal", return_value="pending"),
        patch.object(sim, "TARGET", TARGETS[host]),
        patch.object(sim, "TURN", str(uuid4())),
    ):
        try:
            result = execute(root, home, p, host, codex if host == "codex" else ag)
        except ValueError as exc:
            if not p["denial"] or p["denial"] not in str(exc):
                raise
            result = dict(denied=str(exc))
        require(not p["denial"] or "denied" in result, "错误请求未被阻断")
        print(encode(result))


class Trial(reuse05.Project):
    draft = "route_draft"
    worker_code = "from verification.host_matrix05 import worker;worker()"

    def __init__(self, parent, label):
        self.label = label
        self.root = parent / ("project05-" + label)
        self.root.mkdir()
        self.site = lab.Lab(self.root)
        build = import_module("packages.project-translation." + self.draft)
        operator = "route_operator.py"
        lab.exclusive(
            self.site.code / "packages" / lab.NAME / operator,
            lab.ordinary(lab.SOURCE / operator).read_bytes(),
        )
        source = self.root / "fixture" / "SKILL.md"
        lab.exclusive(source, fixture.CONTENT)
        folder = self.root / build.VERSION
        pin = build.create(
            folder, source=source, skill_id="fixture", skill_version="2.3.4", expected=fixture.SHA
        )
        entry = self.site.rules("install", "--source", str(folder), "--expected", pin)
        require(entry["default"] is None, "不得自动激活新包")
        chosen = self.site.rules(
            "select", "--business", build.NAME, "--version", build.VERSION, "--expected", pin
        )
        require(chosen["default"] == build.VERSION and chosen["digest"] == pin, "选择不符")
        self.project, self.charter, self.route = inputs(label, pin)
        self.name = "city"
        self.texts = TEXTS[self.name]
        self.roles = self.project["roles"] | self.charter["roles"]
        self.scheme = dict(
            mode="synthetic", real_verified=False, route=digest(self.route), release=pin
        )
        self.rejections, self.batches = [], []
        for key in ("project", "charter", "route"):
            reuse05.save(self.root / (key + ".json"), getattr(self, key))
        self.initial = self.step("next")

    def step(self, stage, n=1, *, denial="", pin=None, exit_code=0, **packet):
        return self.site._process(
            self.worker_code,
            [],
            dict(
                name=self.label,
                sequence=n,
                stage=stage,
                packet=packet,
                release=self.scheme["release"],
                pin=pin or self.scheme["route"],
                denial=denial,
            ),
            expected_exit=exit_code,
        )

    def begin(self, n):
        proposal, event = volume05.offer(self, n)
        start = proposal["through"]
        target = proposal["proposal"]
        texts = self.texts[start : start + len(target["selection"])]
        if n == 2 and self.label in ("forward", "reverse"):
            self.step("submit", n, event=event, paragraphs=texts, exit_code=78)
            wait = self.step("next", n)
            require(
                wait["action"] == "reconcile"
                and wait["event"] == event
                and wait["through"] == start
                and wait["target"] == proposal["target"],
                "收存后错误推进",
            )
            receipt = self.step("recover", n, event=event)
        else:
            receipt = self.step("submit", n, event=event, paragraphs=texts)
        view = self.step("compare", n, event=event)
        require(
            not view["preview"]["blockers"]
            and [r["after"] for r in view["preview"]["rows"]] == texts,
            "译文与本批不符",
        )
        return dict(event=event, sequence=n, proposal=target, mail=receipt, history=[], view=view)


def compare(root):
    """Project raw seals/scheduler rows independently and compare only business invariants."""
    from verification.host_evidence05 import route_facts

    reports, baseline = {}, None
    unique = {k: set() for k in ("event", "attempt", "lease", "permit", "load", "receipt")}
    for label, hosts in ROUTES.items():
        folder = root / ("project05-" + label)
        result = load(lab.ordinary(folder / "trace.json"))
        pin = result["scheme"]["route"]
        project, charter, route = inputs(label, result["scheme"]["release"])
        require(
            pin == digest(route)
            and result["project"] == digest(project)
            and result["charter"] == digest(charter)
            and result["scheme"]["real_verified"] is False,
            "样本、版本或路线不符",
        )
        facts = route_facts(folder, pin)
        stops = []
        for n, (host, step, record) in enumerate(
            zip(hosts, result["batches"], facts["batches"], strict=True), 1
        ):
            home = folder / f"batch-{n:04d}"
            proposal = load(lab.ordinary(home / "batch.json"))
            context = load(lab.ordinary(home / "context.json"))
            book = load(lab.ordinary(home / "edition/book.json"))
            submitted = load(lab.ordinary(home / "candidate-1.json"))
            mark = volume05._stamp(home / "simulated-load.json")[0]
            m = step["mail"]
            require(
                m["host"] == host
                and m["thread"] == TARGETS[host]
                and step["event"] == step["seal"]["event"]
                and digest(step["seal"]) == record["seal"]
                and digest(step["event"]) == record["notify"]["event"]
                and digest(m["attempt"]) == record["notify"]["attempt"]
                and proposal == step["proposal"]
                and m["ack"]["next_batch"] == proposal["batch"] == BATCHES[n - 1]
                and context["transfer"] == proposal["transfer"] == m["transfer"]
                and m["candidate"] == step["seal"]["candidate"]
                and m["load"]["record_sha256"] == mark
                and m["submission"] == digest(submitted)
                and digest(book) == step["seal"]["book"]
                and book["cursor"]["next"] == proposal["next_anchor"]
                and step["vote"]["decision"] == "approve"
                and step["vote"]["actor"] == project["roles"]["approver"]
                and (m.get("exit_code") == 78) == (n == 2 and hosts[0] != host),
                "收件、译稿、恢复或成品不符",
            )
            for kind, v in dict(
                event=step["event"],
                attempt=m["attempt"],
                lease=m["lease_sha256"],
                permit=m["permit"],
                load=mark,
                receipt=step["seal"]["receipt"],
            ).items():
                require(v and v not in unique[kind], "跨项目或跨批次复用了 " + kind)
                unique[kind].add(v)
            stops.append(
                dict(
                    first=proposal["selection"][0]["anchor"],
                    task=m["ack"]["next_batch"],
                    selection=digest(proposal["selection"]),
                    prior=context["prior"],
                    cursor=book["cursor"],
                    submitted=digest(submitted),
                    book=digest(book),
                    incremental={
                        file: volume05._stamp(home / "edition" / file)[0]
                        for file in ("book.docx", "book.pdf", "chapters.tsv")
                    },
                )
            )
        final = {
            name: volume05._stamp(folder / "final" / name)[0]
            for name in ("book.docx", "book.pdf", "book.epub", "book.json", "chapters.tsv")
        }
        comparison = dict(
            release=project["release"], stops=stops, final=final, readback=result["readback"]
        )
        if baseline is None:
            baseline = comparison
        require(comparison == baseline, "单端与换端的批首、停点、有效稿或成品不一致")
        reports[label] = dict(
            facts=facts,
            trace=digest(result),
            hosts=hosts,
            rejected=sum(len(row["mail"]["rejected"]) for row in result["batches"])
            + len(result["rejected"]),
        )
    return dict(
        mode="synthetic-only",
        real_verified=False,
        authorized=False,
        matched=baseline,
        routes=reports,
    )


def run(root):
    require(
        root.name.startswith("project05-")
        and root.parent == Path(tempfile.gettempdir())
        and not any(lab.ordinary(root, directory=True).iterdir()),
        "仅允许全新临时目录",
    )
    for name in ROUTES:
        trial = Trial(root, name)
        trial.reject("wrong-route", "route.json 字节摘要不符", "next", pin="0" * 64)
        trial.reject("out-of-plan", "非本批指定目标", "prepare", target="f" * 64)
        for n in range(1, 4):
            pending = trial.begin(n)
            if n == 2:
                trial.reject(
                    "wrong-compiler",
                    "无验收登记权",
                    "seal",
                    n,
                    event=pending["event"],
                    actor=trial.roles["reviewer"],
                )
            trial.accept(pending)
        trial.finish()
        require(trial.step("next")["project_complete"], "重开未读回原结案")
        print(name, "closed", flush=True)
    report = compare(root)
    for name, exercise in (("triggers", host_triggers05), ("controls", host_control05)):
        folder = root / name
        folder.mkdir()
        report[name] = digest(exercise.run(folder))
    reuse05.save(root / "trace.json", report)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--keep", action="store_true")
    args = parser.parse_args()
    if args.keep:
        folder = Path(tempfile.mkdtemp(prefix="project05-"))
        print(folder, flush=True)
        report = run(folder)
    else:
        with tempfile.TemporaryDirectory(prefix="project05-") as tmp:
            report = run(Path(tmp))
    print(
        encode(
            dict(
                mode=report["mode"],
                real_verified=False,
                routes=list(report["routes"]),
                trace=digest(report),
            )
        )
    )


if __name__ == "__main__":
    main()
