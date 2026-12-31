"""Serial synthetic volume exercise. Uses a fresh installation, never any existing host."""

import argparse
from contextlib import closing
from hashlib import sha256
from importlib import import_module
import io
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory, mkdtemp
from unittest.mock import patch
from uuid import uuid4

from kernel03.graph import digest, encode, load, require
from verification import translation_lab05 as lab
from verification import test_native_proof05 as sim
from verification.edition_chain05 import append
from verification.formal_batch05 import ACTORS, intent
from verification.translation_series05 import _notify

NAME = "project-translation-volume"
TEXTS = [
    "潮汐把种子带到岸边。",
    '芦苇在风里弯下腰。<fn n="1">旧图把这里称作北岸。</fn>',
    "夜里，潮汐又退了。",
    "潮汐从东边回来。",
    '一只小船靠了岸。<fn n="1">船名刻在木板上。</fn>',
]


def sample(release):
    def part(section, number, text, end=True):
        return dict(section=section, number=number, text=text, end=end)

    def page(n, *pieces):
        return dict(pdf=n, printed=str(n - 3), parts=list(pieces))

    pages = [
        page(4, part("bank", 1, "The tide carries ", False)),
        page(
            5,
            part("bank", 1, "seeds to shore."),
            part("bank", 2, 'Reeds bend in the wind.<fn n="1">An old chart ', False),
        ),
        page(
            6,
            part("bank", 2, "calls this North Bank.</fn>"),
            part("bank", 3, "At night the tide ebbs again."),
        ),
        page(
            7,
            part("east", 1, "The tide returns from the east."),
            part("east", 2, 'A boat lands.<fn n="1">Its name is carved into a board.</fn>'),
        ),
    ]
    return dict(
        instance="estuary",
        title="河口札记",
        author="林沙",
        chapters=[dict(id="bank", title="第一章 北岸"), dict(id="east", title="第二章 东流")],
        source=dict(pages=pages),
        glossary={"tide": "潮汐"},
        through=5,
        limits=dict(units=2, pages=3, bytes=512),
        release=release,
        host="codex",
        thread=sim.TARGET,
        roles=ACTORS,
    )


class VolumeLab(lab.Lab):
    def __init__(self, root, *, sample_factory=sample):
        super().__init__(root)
        build = import_module("packages.project-translation.volume_draft")
        folder = root / build.VERSION
        self.pin = build.create(folder)
        self.rules("install", "--source", str(folder), "--expected", self.pin)
        self.rules("select", "--business", NAME, "--version", build.VERSION, "--expected", self.pin)
        self.project = sample_factory(self.pin)
        self.project_pin = digest(self.project)
        lab.exclusive(root / "project.json", encode(self.project).encode())

    def step(self, stage, n=1, *, denied=False, exit_code=0, **packet):
        return self._process(
            "from verification.volume05 import worker;worker()",
            [],
            dict(stage=stage, sequence=n, pin=self.project_pin, packet=packet, denied=denied),
            expected_exit=exit_code,
        )


def _submit(home, event, packet):
    from pull05 import bridge
    from pull05.broker import Broker
    from pull05.exercise import receive

    transcript = home / "synthetic.jsonl"
    _notify(home, event, "codex", transcript)
    with closing(Broker(home, event)) as b:
        token, confirm = receive(b)
        reply = confirm()
        src = json.loads(reply["work"].rsplit("\n", 1)[1])
        require(src == b.seed["fixed"]["source"], "确认并非原输入")
        for entry in src["attachments"]:
            raw = lab.ordinary(home / entry["file"]).read_bytes()
            require(
                len(raw) == entry["bytes"] and sha256(raw).hexdigest() == entry["sha256"],
                "附件内容与冻结输入不同",
            )
        doc = dict(
            paragraphs=packet["paragraphs"],
            notes=["人工样例对齐段落和注号"],
            issues=packet.get("issues", []),
        )
        lab.exclusive(home / src["candidate"], encode(doc).encode())
        answer = dict(
            attempt=src["attempt"], batch=src["batch"]["id"], rows=[b.adapter.receipt(home, src)]
        )
        data = dict(event=event, token=token, answer=answer)
        result = b.handle("submit", data, "codex", sim.TARGET)
        require(result["status"] == "stored", "未收存")
        replay = b.handle("submit", data, "codex", sim.TARGET)
        require(replay == dict(status="duplicate", candidate=result["candidate"]), "重复收存")
        view = b.seed["fixed"]["handoff"]["view"]
        sizes = dict(
            input=src["input_bytes"],
            reading=src["reading_bytes"],
            request=len(encode([view, reply]).encode()),
            answer=len(encode(answer).encode()),
        )
    append(transcript, sim.execution(encode(result)), sim.event("task_complete"))
    require(bridge.reconcile(home, event)["status"] == "review", "未进入审校")
    return sizes


def _call(root, home, p):
    from automation.cli import main
    from pull05.broker import Broker
    from pull05.scheduler import Scheduler

    action, packet = p["stage"], p["packet"]

    def command(op, data):
        raw = io.TextIOWrapper(io.BytesIO(encode(data).encode()))
        with patch.object(sys, "stdin", raw):
            return main(["volume", "--root", str(root), "--pin", p["pin"], op])

    if action == "next":
        return command(action, {})
    if action == "prepare":
        result = command(action, packet)
        transcript = home / "synthetic.jsonl"
        if not transcript.exists():
            append(transcript, dict(type="session_meta", payload=dict(id=sim.TARGET)))
        return result
    if action == "enqueue":
        return command(action, packet)
    if action in ("pause", "resume"):
        with Scheduler(home) as q:
            name = load(root / "project.json")["instance"]
            if action == "pause":
                return q.hold(name, "wait", "synthetic pause")
            return q.resume(name, "explicit fixture authorization")
    if action in ("seal", "boundary"):
        return command(action, packet)
    event = packet["event"]
    if action == "submit":
        with Scheduler(home) as queue:
            queue.presence(sim.TARGET, "online", ttl=300)
        return _submit(home, event, packet)
    if action == "counts":
        with closing(Broker(home, event)) as b, Scheduler(home) as q:
            b.audit()
            events = b.status()["events"]
            return dict(
                claims=b.meta()["claims"],
                stored=events.count("stored"),
                merged=events.count("merged"),
                delivered=events.count("formal_delivery"),
                events=q.db.execute("SELECT count(*) FROM wake_events").fetchone()[0],
                child=q.get(event)["child"],
            )
    if action == "decide":
        with closing(Broker(home, event)) as b:
            packet["data"]["token"] = b.rt.state()["entry"]
    if action == "interrupt":
        with closing(Broker(home, event)) as b:
            b.ensure_package()
            target = b.adapter.artifacts.base
            write = target._put

            def stop(folder, name, raw):
                if folder == home and name == "book.pdf":
                    os._exit(73)
                return write(folder, name, raw)

            with patch.object(target, "_put", stop):
                return b.output.operate(b, "deliver", packet["data"])
    return command(action, dict(packet, sequence=p["sequence"]))


def worker():
    from automation.plugins import registered
    from pull05 import bridge

    cwd = lab.ordinary(Path.cwd(), directory=True)
    root = cwd.parent
    p = json.load(sys.stdin)
    project = load(lab.ordinary(root / "project.json"))
    require(
        cwd.name == "work"
        and root.name.startswith("project05-")
        and lab.ROOT == root / "code"
        and project["thread"] == sim.TARGET
        and project["host"] == "codex"
        and project["roles"] == ACTORS
        and digest(project) == p["pin"]
        and project["instance"] == "estuary"
        and project["source"] == sample(project["release"])["source"],
        "须为临时安装中的虚构原卷",
    )
    home = root / f"batch-{p['sequence']:04d}"
    with (
        lab._guard(home, synthetic_review=p["stage"] == "decide"),
        registered(),
        patch.object(bridge, "_codex", return_value=home / "synthetic.jsonl"),
        patch.object(bridge.hook, "registered_stop", return_value=True),
        patch.object(bridge, "signal", return_value="pending"),
        patch.object(sim, "TURN", str(uuid4())),
    ):
        try:
            result = _call(root, home, p)
        except (ValueError, OSError) as exc:
            if not p["denied"]:
                raise
            result = dict(denied=str(exc))
        require(not p["denied"] or (isinstance(result, dict) and "denied" in result), "阻断未生效")
        print(encode(result))


def offer(test, n):
    view = test.step("next", n)
    require(view["action"] == "batch", "须指出唯一后继")
    target = view["target"]
    test.step("prepare", n, target=target)
    row = test.step("enqueue", n, target=target)
    require(row == test.step("enqueue", n, target=target), "重开重复排队")
    return view, row["event"]


def approve(test, n, event, texts, issues, *, before_vote=None):
    sizes = test.step("submit", n, event=event, paragraphs=texts, issues=issues)
    view = test.step("compare", n, event=event)
    require(not view["preview"]["blockers"], "结构阻断")
    opinion = dict(
        reviewer=ACTORS["reviewer"],
        target=view["target"],
        verdict="pass",
        semantic=[
            "潮水携籽和芦苇弯曲的主谓关系一致。",
            "核准夜间退潮方向。",
            "东来与靠岸次序一致。",
        ][n - 1],
        terms="三处 tide 对应潮汐，复核本批与前文。",
        omissions=[
            "第一段跨页句和第二段跨页注均取齐。",
            "第三段无注，时间无遗漏。",
            "第二段船名注一保留。",
        ][n - 1],
        blockers=[],
    )
    review = test.step("review", n, event=event, data=opinion)
    vote = dict(intent(view, review, "approver"), decision="approve")
    if before_vote:
        before_vote(event, vote)
    test.step("decide", n, event=event, data=vote)
    merged = test.step("merge", n, event=event, data=intent(view, review, "writer"))
    return sizes, dict(actor=ACTORS["compiler"], receipt=merged["receipt"])


def _stamp(path):
    info = lab.ordinary(path).stat()
    return [sha256(path.read_bytes()).hexdigest(), info.st_ino, info.st_mtime_ns]


def cycle(test):
    trace = []
    for n, (start, stop) in enumerate([(0, 2), (2, 3), (3, 5)], 1):
        view, event = offer(test, n)
        issues = ["章末核对北岸与下章东来方位。"] if n == 2 else []
        sizes, delivery = approve(test, n, event, TEXTS[start:stop], issues)
        home = test.root / f"batch-{n:04d}"
        if n == 2:
            first = test.root / "batch-0001"
            sealed = [
                *sorted((first / "edition").iterdir()),
                first / "checkpoint.json",
                first / "stops05.sqlite3",
                first / "scheduler05.sqlite3",
                first / ("native05-" + trace[0]["seal"]["event"] + ".sqlite3"),
                test.root / "batch-0001.accepted.json",
            ]
            intact = [_stamp(path) for path in sealed]
            test.step("interrupt", n, event=event, data=delivery, exit_code=73)
            docx = home / "edition/book.docx"
            original = _stamp(docx)
            require(not (home / "edition/book.pdf").exists(), "未在本批 PDF 落盘前中断")
            stopped = test.step("seal", n, event=event, actor=ACTORS["compiler"], denied=True)
            require("须按原事件补缺" in stopped["denied"], "中断阻断原因错误")
            open_batch = test.step("next", n)
            require(
                open_batch["action"] == "reconcile"
                and open_batch["event"] == event
                and open_batch["target"] == view["target"]
                and open_batch["through"] == start,
                "中断后越过本批",
            )
            before = test.step("status", n, event=event)
            require(not before["batch_complete"] and "docx" not in before["missing"], "中断点不符")
        after = test.step("deliver", n, event=event, data=delivery)
        require(after["batch_complete"] and not after["project_complete"], "完成层次不符")
        if n == 2:
            require(after["completed_now"] == before["missing"], "重复编译")
            require(original == _stamp(docx), "重写了已回读 DOCX")
            require(intact == [_stamp(path) for path in sealed], "改写了首批文件或回执")
        seal = test.step("seal", n, event=event, actor=ACTORS["compiler"])
        require(
            seal == test.step("seal", n, event=event, actor=ACTORS["compiler"]),
            "重复登记改变交付证据",
        )
        counts = test.step("counts", n, event=event)
        require(
            counts == dict(claims=1, stored=1, merged=1, delivered=1, events=1, child=None),
            "重复领取、合入或调度",
        )
        actual = load(home / "edition/book.json")
        require(
            [t for c in actual["outline"] for t in c["paragraphs"]] == TEXTS[:stop],
            "增量正文或注释与批准稿不符",
        )
        context = load(home / "context.json")
        require(
            [x["translation"] for x in context["prior"]] == TEXTS[max(0, start - 3) : start]
            and context["glossary"] == test.project["glossary"],
            "跨章前文或术语不符",
        )
        trace.append(
            dict(
                proposal=view["proposal"],
                sizes=sizes,
                counts=counts,
                seal=seal,
                completed_now=after["completed_now"],
            )
        )
        if n == 2:
            trace[-1]["restart"] = dict(
                preserved_docx=original[0],
                preserved_first=len(sealed),
                missing=before["missing"],
                original_event=open_batch["event"],
            )
        if n > 1:
            seam = test.step("next", n)
            require(seam["action"] == "boundary" and seam["check"]["issues"] == issues, "漏查章界")
            test.step("prepare", n, target=view["target"], denied=True)
            packet = dict(
                target=seam["target"],
                actor=ACTORS["reviewer"],
                evidence="核对本章原文、译稿及下一原文锚点。",
                resolutions=["北岸为地名，东来为方向，前后不冲突。"] if issues else [],
            )
            if issues:
                test.step("boundary", n, denied=True, **dict(packet, resolutions=[]))
            boundary = test.step("boundary", n, **packet)
            require(test.step("boundary", n, **packet) == boundary, "章界决定重复生效")
            require(
                test.step("seal", n, event=event, actor=ACTORS["compiler"]) == seal,
                "章界核验改变了原交付回执",
            )
    end = test.step("next")
    require(
        end["action"] == "end" and end["through"] == 5 and not end["cursor"]["next"], "末批错位"
    )
    test.step("enqueue", n, target=view["target"], denied=True)
    return dict(project=test.project_pin, release=test.pin, batches=trace, end=end)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--keep", action="store_true", help="保留自动创建的隔离安装和合成证据")
    if parser.parse_args().keep:
        root = Path(mkdtemp(prefix="project05-"))
        print(root, flush=True)
        result = cycle(VolumeLab(root))
        lab.exclusive(root / "trace.json", encode(result).encode())
        print(encode(result["end"]))
    else:
        with TemporaryDirectory(prefix="project05-") as folder:
            print(json.dumps(cycle(VolumeLab(Path(folder))), ensure_ascii=False, indent=2))
