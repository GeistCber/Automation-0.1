"""Build a new three-batch synthetic book under a pre-approved offline fixture contract."""

import argparse
from contextlib import closing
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
from verification import volume05 as v
from verification import translation_lab05 as lab
from verification import test_native_proof05 as sim
from verification.edition_chain05 import append
from verification.formal_batch05 import ACTORS, intent

NAME = "project-translation-book"
ROLES = dict(
    auxiliary="fixture-assistant",
    collation="fixture-scholar",
    archivist="fixture-archivist",
    owner="fixture-owner",
)


def charter(project):
    return dict(
        project=digest(project),
        version=1,
        template="annotated-zh/1",
        bibliography=[
            dict(id="chart", title="港湾测绘小组《北岸旧图》", section="bank", number=2),
            dict(id="boat", title="河口社《小船登记册》", section="east", number=2),
        ],
        terms={"tide": "本卷讨论海水涨落，区别于单指海水，统一采用潮汐。"},
        tracks=dict(
            auxiliary=dict(first=1, last=4, rules="aux-1"),
            collation=dict(first=2, last=5, rules="audit-1"),
        ),
        roles=ROLES,
    )


class BookLab(lab.Lab):
    def __init__(self, root):
        super().__init__(root)
        build = import_module("packages.project-translation.final_draft")
        folder = root / build.VERSION
        self.pin = build.create(folder)
        self.rules("install", "--source", str(folder), "--expected", self.pin)
        self.rules("select", "--business", NAME, "--version", build.VERSION, "--expected", self.pin)
        self.project = v.sample(self.pin)
        self.charter = charter(self.project)
        lab.exclusive(root / "project.json", encode(self.project).encode())
        lab.exclusive(root / "charter.json", encode(self.charter).encode())

    def step(self, stage, n=1, *, denied=False, exit_code=0, **packet):
        return self._process(
            "from verification.book05 import worker;worker()",
            [],
            dict(stage=stage, sequence=n, pin=digest(self.charter), packet=packet, denied=denied),
            expected_exit=exit_code,
        )


def _run(root, home, p):
    from automation.cli import main
    from jobs.edition import volume
    from pull05.broker import Broker

    action, packet = p["stage"], p["packet"]

    def command(op, data):
        raw = io.TextIOWrapper(io.BytesIO(encode(data).encode()))
        with patch.object(sys, "stdin", raw):
            return main(["book", "--root", str(root), "--pin", p["pin"], op])

    if action == "prepare":
        result = command(action, packet)
        transcript = home / "synthetic.jsonl"
        if not transcript.exists():
            append(transcript, dict(type="session_meta", payload=dict(id=sim.TARGET)))
        return result
    if action in ("resume_compile", "resume_close"):
        job = volume.open_volume(root, load(root / "charter.json")["project"], book=True)

        def repeated(*_):
            raise AssertionError("已记录的文件不可重新编译或打包")

        with (
            patch.object(job.formats["docx"], "render", repeated),
            patch.object(job.formats["pdf"], "render", repeated),
            patch.object(job.archive, "_pack", repeated),
            patch.object(volume, "open_volume", return_value=job),
        ):
            return command(action.removeprefix("resume_"), packet)
    if action in ("interrupt", "before_receipt"):
        job = volume.open_volume(root, load(root / "charter.json")["project"], book=True)
        module = job.archive
        write = module._put

        def stop(folder, name, raw):
            if action == "interrupt" and name == "book.epub":
                os._exit(76)
            write(folder, name, raw)
            if action == "before_receipt" and name == "archive.zip":
                os._exit(77)

        with (
            patch.object(module, "_put", stop),
            patch.object(volume, "open_volume", return_value=job),
        ):
            return command("compile" if action == "interrupt" else "close", packet)
    if action in ("next", "enqueue", "boundary", "seal", *volume.FINAL):
        return command(action, packet)
    if action in ("pause", "resume", "counts", "submit"):
        return v._call(root, home, p)
    if action == "decide":
        with closing(Broker(home, packet["event"])) as b:
            packet["data"]["token"] = b.rt.state()["entry"]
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
        and project == v.sample(project["release"])
        and digest(charter(project)) == p["pin"],
        "仅允许本组临时材料",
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
            result = _run(root, home, p)
        except (ValueError, OSError) as exc:
            if not p["denied"]:
                raise
            result = dict(denied=str(exc))
        require(not p["denied"] or (isinstance(result, dict) and "denied" in result), "阻断未生效")
        print(encode(result))


def revision(test, first, draft):
    test.step("submit", event=draft, paragraphs=["海水把种子带到岸边。", v.TEXTS[1]])
    view = test.step("compare", event=draft)
    require(view["preview"]["blockers"], "术语错误未发现")
    opinion = dict(
        reviewer=ACTORS["reviewer"],
        target=view["target"],
        verdict="return",
        semantic="潮水涨落的作用没有体现。",
        terms="海水未体现 tide 的周期性。",
        omissions="第二段旧图注完整。",
        blockers=["第一段将海水改为潮汐。"],
    )
    review = test.step("review", event=draft, data=opinion)
    test.step("decide", event=draft, data=dict(intent(view, review, "approver"), decision="return"))
    test.step("inspect", denied=True)
    test.step("resume")
    return test.step("enqueue", target=first["target"], previous=draft)["event"]


def formal_chain(test):
    trace = []
    for n, (start, stop) in enumerate(((0, 2), (2, 3), (3, 5)), 1):
        view, event = v.offer(test, n)
        if n == 1:
            event = revision(test, view, event)
        issues = ["北岸为地名还是方向？"] if n == 2 else []
        sizes, data = v.approve(test, n, event, v.TEXTS[start:stop], issues)
        test.step("deliver", n, event=event, data=data)
        sealed = test.step("seal", n, event=event, actor=ACTORS["compiler"])
        counts = test.step("counts", n, event=event)
        require(
            counts
            == dict(
                claims=1, stored=1, merged=1, delivered=1, events=2 if n == 1 else 1, child=None
            ),
            "重复派发或合入",
        )
        home = test.root / f"batch-{n:04d}"
        book = load(home / "edition/book.json")
        require(
            [t for c in book["outline"] for t in c["paragraphs"]] == v.TEXTS[:stop],
            "累计书稿与批准稿不符",
        )
        if n > 1:
            context = load(home / "context.json")
            memory = context["approved_memory"]
            require(
                memory["corrections"][0]["approved"] == v.TEXTS[0]
                and memory["corrections"][0]["receipt"] == trace[0]["seal"]["receipt"]
                and memory["glossary"] == {"tide": "潮汐"}
                and memory["rationale"] == test.charter["terms"],
                "修订或术语记忆丢失",
            )
            seam = test.step("next", n)
            require(seam["action"] == "boundary" and seam["check"]["issues"] == issues, "漏查章界")
            test.step("inspect", n, denied=True)
            test.step(
                "boundary",
                n,
                actor=ACTORS["reviewer"],
                target=seam["target"],
                evidence="逐项核过本章原文、目标稿和章界。",
                resolutions=["旧图注中为地名。"] if issues else [],
            )
        trace.append(dict(selection=view["proposal"], seal=sealed, counts=counts, sizes=sizes))
    end = test.step("next")
    require(
        end["action"] == "end"
        and not end["project_complete"]
        and end["through"] == 5
        and not (test.root / "batch-0004").exists(),
        "末批错误或提前结案",
    )
    return trace


def line_input(test, line):
    view = test.step("track", line=line)
    rows = []
    for unit in view["basis"]["evidence"]:
        i = len(rows) + view["basis"]["first"] - 1
        row = dict(anchor=unit["anchor"], questions=[])
        if line == "auxiliary":
            row["translation"] = [
                "潮汐把种子送上岸。",
                '风吹芦苇弯腰。<fn n="1">这里在旧地图上叫北岸。</fn>',
                "夜间潮汐再次退去。",
                "潮汐由东方复来。",
            ][i]
            if i == 1:
                row["questions"] = [dict(question="旧图的绘制年份未知。", blocking=False)]
        else:
            row.update(
                translation_sha256=unit["translation"],
                source_quote=["Reeds bend", "the tide ebbs", "tide returns", "A boat lands"][i - 1],
                translation_quote=["芦苇", "潮汐又退", "潮汐从东边", "小船靠了岸"][i - 1],
                variant=["旧图地名见注一。", "时间限定在夜里。", "东边为方向。", "船名只见木板。"][
                    i - 1
                ],
                citation="核对本章注一与书目。" if i in (1, 4) else "本段不含引文。",
                concept="潮汐为涨落过程。" if i in (2, 3) else "具体名称与段意一致。",
            )
            if i == 4:
                row["questions"] = [dict(question="木板材质未详。", blocking=False)]
        rows.append(row)
    return dict(line=line, actor=ROLES[line], target=view["target"], rows=rows)


def protected(root):
    return {
        str(f.relative_to(root)): v._stamp(f)
        for folder in sorted(root.glob("batch-*"))
        if folder.is_dir()
        for f in sorted(folder.rglob("*"))
        if f.is_file()
    }


def finish(test):
    root = test.root
    before = protected(root)
    lines = {}
    for line in ("auxiliary", "collation"):
        test.step("inspect", denied=True)
        data = line_input(test, line)
        result = test.step("submit-line", **data)
        require(
            result == test.step("check-line", line=line)
            and result["line_complete"]
            and not result["advances_formal"]
            and protected(root) == before,
            "分线结束条件或正式游标变化",
        )
        lines[line] = result
    start = test.step("inspect")
    request = dict(actor=ACTORS["compiler"], target=start["evidence"])
    test.step("interrupt", exit_code=76, **request)
    partial = test.step("inspect")
    folder = root / "final"
    intact = {p.name: v._stamp(p) for p in folder.iterdir()}
    require(
        partial["missing"] == ["book.epub", "compile.json", "handover.json"]
        and not partial["project_complete"],
        "整卷编译中断位置错误",
    )
    ready = test.step("resume_compile", **request)
    require(
        ready["completed_now"] == partial["missing"]
        and all(v._stamp(folder / k) == s for k, s in intact.items())
        and not ready["approved"],
        "整卷编译恢复覆盖已有成果",
    )
    test.step("close", denied=True)
    vote = dict(
        actor=ROLES["owner"],
        target=ready["target"],
        decision="approve",
        evidence="合成核验已查书稿、修订、分线索引、书目及全部成品。",
    )
    test.step("approve", denied=True, **dict(vote, target="0" * 64))
    decision = test.step("approve", **vote)
    archive = dict(actor=ROLES["archivist"], target=ready["target"], approval=decision["approval"])
    test.step("before_receipt", exit_code=77, **archive)
    saved = v._stamp(folder / "archive.zip")
    require(not test.step("inspect")["project_complete"], "归档未核对却已结案")
    closed = test.step("resume_close", **archive)
    require(
        closed["project_complete"]
        and closed["completed_now"] == ["close.json"]
        and v._stamp(folder / "archive.zip") == saved
        and not test.step("close", **archive)["completed_now"]
        and not test.step("compile", **request)["completed_now"]
        and test.step("next")["project_complete"]
        and not (root / "batch-0004").exists()
        and before == protected(root),
        "结案幂等、末批或正式记录不符",
    )
    return dict(
        tracks=lines,
        protected_files=len(before),
        recovered=ready["completed_now"],
        archive_recovered=closed["completed_now"],
        close=closed["close"],
        outputs=ready["plan"]["outputs"],
    )


def cycle(test):
    formal = formal_chain(test)
    return dict(
        project=digest(test.project),
        release=test.pin,
        charter=digest(test.charter),
        batches=formal,
        **finish(test),
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--keep", action="store_true", help="保留新建的隔离整卷证据")
    if parser.parse_args().keep:
        root = Path(mkdtemp(prefix="project05-"))
        print(root, flush=True)
        result = cycle(BookLab(root))
        lab.exclusive(root / "trace.json", encode(result).encode())
        print(encode(result["close"]))
    else:
        with TemporaryDirectory(prefix="project05-") as folder:
            print(encode(cycle(BookLab(Path(folder)))))
