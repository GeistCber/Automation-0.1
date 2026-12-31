"""Run a single synthetic formal batch in a private installation, with serial restarts."""

from contextlib import closing
from hashlib import sha256
from importlib import import_module
import io
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

from kernel03.graph import digest, encode, load, require
from verification import test_native_proof05 as sim
from verification import translation_lab05 as lab
from verification.edition_chain05 import append
from verification.preview_project05 import fixture
from verification.test_project_translation05 import material
from verification.translation_series05 import _notify

NAME = "project-translation-formal"
PLAN = "formal-copy"
ACTORS = dict(
    reviewer="copy-editor", approver="copy-owner", writer="copy-writer", compiler="copy-typesetter"
)
LINES = [
    "The room was quiet.",
    "A map shows the river, but not the current.",
    'The current changes after rain.<fn n="1">The spring is upstream.</fn>',
    "We opened the window.",
]
DRAFT = ["地图标出了河流。", '雨后，水流会变化。<fn n="1">泉眼在上游。</fn>']
FIXED = ["地图标出了河流，却没有标出水流。", DRAFT[1]]


def _material(home):
    task = material(home)

    def replace(role, value):
        entry = task["files"][role]
        raw = encode(value).encode() if isinstance(value, dict) else value
        (home / "input" / entry["path"]).write_bytes(raw)
        entry["sha256"] = sha256(raw).hexdigest()

    book = load(home / "input/book.json")
    book["outline"][0]["paragraphs"] = ["屋里很安静。"]
    book["cursor"].update(last=LINES[0], next=LINES[1])
    book["glossary"] = {"map": "地图", "current": "水流"}
    replace("book", book)
    replace("source", dict(pages=[dict(pdf=7, printed="iv", wikitext="\n".join(LINES))]))
    replace("aux", "地图只标出河流。\n雨后水流改变，注号待核。".encode())
    task.update(pages=[7, 7], terms=["map", "current"])
    return task


class FormalLab(lab.Lab):
    """Use only invented text, simulated session evidence and fixture operator decisions."""

    def __init__(self, root, *, compiled=1, budget=24576):
        super().__init__(root)
        build = import_module("packages.project-translation.formal_draft")
        folder = root / build.VERSION
        self.pin = build.create(folder)
        self.rules("install", "--source", str(folder), "--expected", self.pin)
        self.rules("select", "--business", NAME, "--version", build.VERSION, "--expected", self.pin)
        task = _material(self.home)
        self.plan = self.definition(task)
        base = fixture(self.home / "base", self.home / "input", compiled=compiled)
        self.plan.update(business=NAME, name=PLAN, native=True, version=2)
        self.plan["limits"]["max_request_bytes"] = budget
        self.plan["scope"][0].update(
            release=self.pin, thread=sim.TARGET, roles=ACTORS, checkpoint=digest(base)
        )

    def run(self, stage, *, exit_code=0, **kwargs):
        return self._process(
            "from verification.formal_batch05 import worker;worker()",
            [],
            dict(stage=stage, definition=self.plan, **kwargs),
            expected_exit=exit_code,
        )


def _command(home, event, op, packet=None):
    from automation.cli import main

    with patch.object(sys, "stdin", io.TextIOWrapper(io.BytesIO(encode(packet or {}).encode()))):
        return main(["formal", "--home", str(home), op, "--event", event])


def _issue(home, d, previous):
    from automation.cli import main
    from jobs.registry import adapter_for
    from pull05 import plan, scheduler

    if not previous and not (home / "batch-started").exists():
        for name, raw in adapter_for(NAME).reading(home, d["scope"]).items():
            lab.exclusive(home / "reading" / (name + ".txt"), raw)
        plan.install(home, d)
        plan.bind(home, "codex", sim.TARGET, home)
        append(home / "synthetic.jsonl", dict(type="session_meta", payload=dict(id=sim.TARGET)))
        lab.exclusive(home / "batch-started", b"synthetic")
    with scheduler.Scheduler(home) as queue:
        queue.presence(sim.TARGET, "online", ttl=300)
    args = ["formal", "--home", str(home), "enqueue", "--plan", PLAN]
    if previous:
        args.extend(["--previous", previous])
    return main(args)["event"]


def _submit(home, event, paragraphs):
    from pull05 import bridge
    from pull05.broker import Broker
    from pull05.exercise import receive

    transcript = home / "synthetic.jsonl"
    _notify(home, event, "codex", transcript)
    with closing(Broker(home, event)) as b:
        token, confirm = receive(b)
        reply = confirm()
        source = json.loads(reply["work"].rsplit("\n", 1)[1])
        require(source == b.seed["fixed"]["source"], "实际确认与冻结输入不同")
        for entry in source["attachments"]:
            raw = lab.ordinary(home / entry["file"]).read_bytes()
            require(
                len(raw) == entry["bytes"] and sha256(raw).hexdigest() == entry["sha256"],
                "附件不完整",
            )
        doc = dict(
            paragraphs=paragraphs, notes=["本页注一归第三段。"], issues=["aux 第2行编号待核"]
        )
        lab.exclusive(home / source["candidate"], encode(doc).encode())
        file = b.adapter.receipt(home, source)
        answer = dict(attempt=source["attempt"], batch=source["batch"]["id"], rows=[file])
        packet = dict(event=event, token=token, answer=answer)
        result = b.handle("submit", packet, "codex", sim.TARGET)
        require(result["status"] == "stored", "未收存")
        again = b.handle("submit", packet, "codex", sim.TARGET)
        require(again == dict(status="duplicate", candidate=result["candidate"]), "重收候选")
        view = b.seed["fixed"]["handoff"]["view"]
        sizes = dict(
            input=source["input_bytes"],
            reading=source["reading_bytes"],
            request=len(encode([view, reply]).encode()),
            answer=len(encode(answer).encode()),
        )
    append(transcript, sim.execution(encode(result)), sim.event("task_complete"))
    require(bridge.reconcile(home, event)["status"] == "review", "未进入审校")
    return dict(_command(home, event, "compare"), sizes=sizes)


def opinion(view, verdict):
    passed = verdict == "pass"
    return dict(
        target=view["target"],
        reviewer=ACTORS["reviewer"],
        verdict=verdict,
        semantic="河流与水流形成转折，雨后变化和泉眼位置准确。"
        if passed
        else "首句省去转折，语义不全。",
        terms="map 译地图，current 统一为水流。" if passed else "第二段漏掉 current 对应的水流。",
        omissions="两句与注一均已对齐。" if passed else "第二段漏译 but not the current。",
        blockers=[] if passed else ["补回转折和水流，保留第三段注一。"],
    )


def intent(view, review, role):
    row = view["preview"]
    return dict(
        actor=ACTORS[role],
        target=view["target"],
        review=review["review"],
        candidate=row["candidate"],
        base=row["base"],
    )


def _apply(home, p):
    from pull05 import ownership, relay, scheduler
    from pull05.broker import Broker

    action = p["stage"]
    if action == "queue":
        return _issue(home, p["definition"], p.get("previous"))
    event = p["event"]
    if action == "submit":
        return _submit(home, event, p["paragraphs"])
    if action == "finish":
        return relay.finish(home, event)
    if action in ("pause", "resume"):
        with scheduler.Scheduler(home) as q:
            if action == "pause":
                return q.hold(PLAN, "wait", "synthetic pause")
            return q.resume(PLAN, "explicit fixture authorization")
    packet = p.get("packet", {})
    with closing(Broker(home, event)) as b:
        m = b.meta()
        if action == "counts":
            b.audit()
            with scheduler.Scheduler(home) as q:
                names = b.status()["events"]
                return dict(
                    claims=m["claims"],
                    stored=names.count("stored"),
                    merged=names.count("merged"),
                    delivered=names.count("formal_delivery"),
                    candidate=m.get("candidate"),
                    phase=m["phase"],
                    decision=q.get(event)["decision"],
                    child=q.get(event)["child"],
                    events=q.db.execute("SELECT count(*) FROM wake_events").fetchone()[0],
                    results=b.sql.execute("SELECT count(*) FROM stops.results").fetchone()[0],
                )
        if action == "direct":
            return b.decide(b.rt.state()["entry"], "approve")
        if action == "legacy_merge":
            return ownership.merge(b, m["candidate"])
        if action == "decide":
            packet.setdefault("token", b.rt.state()["entry"])
        if action == "after_commit":
            b.ensure_package()

            def interrupt(*args):
                os._exit(74)

            with patch.object(b.adapter.artifacts, "materialize", interrupt):
                return b.output.operate(b, "merge", packet)
        if action == "interrupt":
            b.ensure_package()
            original = b.adapter.template.render

            def render(role, book):
                if role == "pdf":
                    os._exit(73)
                return original(role, book)

            with patch.object(b.adapter.template, "render", render):
                return b.output.operate(b, "deliver", packet)
    return _command(home, event, action, packet)


def worker():
    """Offline worker in the synthetic installation, never attached to a desktop."""
    from automation.plugins import registered
    from pull05 import bridge

    home = lab.ordinary(Path.cwd(), directory=True)
    p = json.load(sys.stdin)
    require(
        home.name == "work"
        and home.parent.name.startswith("project05-")
        and lab.ROOT == home.parent / "code"
        and p["definition"]["business"] == NAME
        and p["definition"]["name"] == PLAN
        and p["definition"]["scope"][0]["thread"] == sim.TARGET
        and load(home / "input/pages.json")["pages"][0]["wikitext"] == "\n".join(LINES),
        "仅接受本组虚构文本和临时安装",
    )
    with (
        lab._guard(home, synthetic_review=p["stage"] in ("direct", "decide")),
        registered(),
        patch.object(bridge, "_codex", return_value=home / "synthetic.jsonl"),
        patch.object(bridge.hook, "registered_stop", return_value=True),
        patch.object(bridge, "signal", return_value="pending"),
        patch.object(sim, "TURN", str(uuid4())),
    ):
        try:
            result = _apply(home, p)
        except (ValueError, OSError) as exc:
            if not p.get("denied"):
                raise
            result = dict(denied=str(exc))
        print(encode(result))


def cycle(test):
    """Interrupt compilation after the DOCX receipt, then resume in a clean process."""
    from jobs.edition.preview import preview

    first = test.run("queue")
    draft = test.run("submit", event=first, paragraphs=DRAFT)
    review = test.run("review", event=first, packet=opinion(draft, "return"))
    test.run(
        "decide", event=first, packet=dict(intent(draft, review, "approver"), decision="return")
    )
    test.run("resume", event=first)
    last = test.run("queue", previous=first)
    fixed = test.run("submit", event=last, paragraphs=FIXED)
    approved = test.run("review", event=last, packet=opinion(fixed, "pass"))
    test.run(
        "decide", event=last, packet=dict(intent(fixed, approved, "approver"), decision="approve")
    )
    merged = test.run("merge", event=last, packet=intent(fixed, approved, "writer"))
    request = dict(event=last, packet=dict(actor=ACTORS["compiler"], receipt=merged["receipt"]))
    test.run("interrupt", exit_code=73, **request)
    before = test.run("status", event=last)
    result = test.run("deliver", **request)
    after = test.run("counts", event=last)
    report = preview(test.home)
    require(
        before["missing"] == result["completed_now"]
        and "docx" not in before["missing"]
        and after["merged"] == after["results"] == after["delivered"] == 1
        and after["events"] == 2
        and not after["child"]
        and result["batch_complete"]
        and report["tracks"]["formal"]["delivery_gap"] == [],
        "交付回读失败",
    )
    return dict(
        pin=test.pin,
        first=draft["sizes"],
        revision=fixed["sizes"],
        interrupted=before,
        delivery=result,
        counts=after,
        readback=report["tracks"]["formal"],
    )


if __name__ == "__main__":
    with TemporaryDirectory(prefix="project05-") as folder:
        print(json.dumps(cycle(FormalLab(Path(folder))), ensure_ascii=False, indent=2))
