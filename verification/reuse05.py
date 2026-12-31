"""Serial reuse of one offline installation. Only the three fixed P5 samples are accepted."""

import argparse
from hashlib import sha256
from importlib import import_module
import json
from pathlib import Path
import stat
import sys
import tempfile
from unittest.mock import patch
from uuid import uuid4

from kernel03.graph import digest, encode, load, require
from verification import book05, reuse_readback05, translation_lab05 as lab, volume05
from verification import test_native_proof05 as sim
from verification.reuse_samples05 import (
    AUXILIARY,
    BASELINE,
    CASES,
    PROGRAM,
    PROOFS,
    RELEASE,
    REVIEWS,
    TEXTS,
    sample,
)


def save(path, value):
    lab.exclusive(path, encode(value).encode())


def stamps(root):
    """Check a directory before descending. Report bytes, identity and last write."""
    result = {}

    def visit(folder):
        for path in lab.ordinary(folder, directory=True).iterdir():
            if stat.S_ISDIR(path.lstat().st_mode):
                visit(path)
            else:
                result[path.relative_to(root).as_posix()] = volume05._stamp(path)

    visit(root)
    return result


def install(root, *, compatibility=None):
    site = lab.Lab(root)
    build = import_module("packages.project-translation.final_draft")
    package = root / build.VERSION
    require(build.create(package) == RELEASE, "P4 包已变化，须先单列适配成本")
    entry = site.rules("install", "--source", str(package), "--expected", RELEASE)
    require(entry["default"] is None, "安装不得自动选版")
    opt = site.rules(
        "select", "--business", book05.NAME, "--version", build.VERSION, "--expected", RELEASE
    )
    require(opt["default"] == "1.6.0" and opt["digest"] == RELEASE, "未选中 P4 原版")
    # Bind once before freezing the installation. The normal first-use cache lives
    # in the private catalog. From this point all project workers get read-only access.
    site._process(
        "from automation.catalog import retain;retain(*sys.argv[1:]);print('true')",
        [book05.NAME, build.VERSION, RELEASE],
        None,
    )
    files = stamps(site.code)
    base = f"extensions/{book05.NAME}/1.6.0/"
    manifest = load(site.code / base / "manifest.json")
    require(digest(manifest) == RELEASE, "安装与原包摘要不同")
    for filename, expected in manifest["code"].items():
        require(filename.startswith(base) and filename in files, "包内文件错误")
        original = lab.ordinary(package / Path(filename).name).read_bytes()
        require(
            files[filename][0] == sha256(original).hexdigest()
            and sha256(original.replace(b"\r\n", b"\n")).hexdigest() == expected,
            "包内文件与登记不符",
        )
    for name, stamp in files.items():
        if not name.startswith(("extensions/.local05/", "extensions/project-translation")):
            require(
                sha256(lab.ordinary(lab.ROOT / name).read_bytes()).hexdigest() == stamp[0],
                "工作进程代码与隔离安装不符",
            )
    core = {
        k: sha256((site.code / k).read_bytes().replace(b"\r\n", b"\n")).hexdigest()
        for k in files
        if not k.startswith(("verification/", "extensions/.local05/"))
    }
    if compatibility is None:
        require(digest(core) == PROGRAM, "与 b96e195 冻结程序不符，不能计为纯配置复用")
    else:
        require(compatibility == "controlled-submit", "未知兼容演练")
        original = {
            "pull05/broker.py": "4c98a9f8b19038eb31c3dff92cfd9027719eec4cf471be77776cc079e4472899",
            "pull05/runtime_compat.py": (
                "b4aea8757cec9ebf645fa0fa38e0ece3dc24e8d7c7f4532cf8e759006121b808"
            ),
        }
        require(
            [core[k] for k in original]
            == [
                "e077a7f6980d48e631bfd2b40ec6e211b6dec81651a6800f0b58a29da2973c1f",
                "9645e79869b1dd0d66d8303e366bd9e54d3e11ebb0c6012f32cf831cf7728e41",
            ]
            and digest(core | original) == PROGRAM,
            "兼容演练仅允许已固定的收件实现与兼容表两处变化",
        )
    scheme = dict(
        baseline=BASELINE,
        business=book05.NAME,
        version="1.6.0",
        release=RELEASE,
        template="annotated-zh/1",
        workflow=manifest["code"][base + "workflow.json"],
        prompt=digest(manifest["prompt"]),
        program=digest(core),
    )
    if compatibility:
        scheme.update(compatibility=compatibility, original_program=PROGRAM)
    save(root / "installation.json", dict(scheme=scheme, program_files=core, stamps=files))
    return site, scheme, files


def worker():
    """Run exactly one operator action, with a new process and a single project's databases."""
    from automation.plugins import registered
    from pull05 import bridge

    p = json.load(sys.stdin)
    name, n = p["name"], p["sequence"]
    project, charter = sample(name)
    cwd = lab.ordinary(Path.cwd(), directory=True)
    site = cwd.parent
    require(
        cwd.name == "work"
        and site.name.startswith("project05-")
        and lab.ROOT == site / "code"
        and type(n) is int
        and 1 <= n <= 3,
        "仅限一次性安装",
    )
    root = lab.ordinary(site / name, directory=True)
    require(
        load(lab.ordinary(root / "project.json")) == project
        and load(lab.ordinary(root / "charter.json")) == charter
        and (p["pin"] == digest(charter) or p["stage"] == "next" and p["denial"]),
        "非本次合成方案或材料",
    )
    home = root / f"batch-{n:04d}"
    with (
        lab._guard(home, synthetic_review=p["stage"] == "decide", shared_install=True),
        patch.object(tempfile, "tempdir", str(root)),
        registered(),
        patch.object(bridge, "_codex", return_value=home / "synthetic.jsonl"),
        patch.object(bridge.hook, "registered_stop", return_value=True),
        patch.object(bridge, "signal", return_value="pending"),
        patch.object(sim, "TARGET", project["thread"]),
        patch.object(sim, "TURN", str(uuid4())),
    ):
        try:
            result = book05._run(root, home, p)
        except ValueError as exc:
            if not p["denial"] or p["denial"] not in str(exc):
                raise
            result = dict(denied=str(exc))
        require(not p["denial"] or "denied" in result, "错误请求未被阻断")
        print(encode(result))


class Project:
    def __init__(self, site, name, scheme):
        self.site, self.name = site, name
        self.project, self.charter = sample(name)
        self.root = site.root / name
        self.root.mkdir()
        self.roles = self.project["roles"] | self.charter["roles"]
        self.texts = TEXTS[name]
        self.rejections, self.batches = [], []
        self.scheme = scheme
        save(self.root / "project.json", self.project)
        save(self.root / "charter.json", self.charter)
        require(
            self.project["release"] == scheme["release"]
            and self.charter["template"] == scheme["template"],
            "方案改变",
        )
        self.initial = self.step("next")
        require(
            self.initial["action"] == "batch"
            and self.initial["through"] == 0
            and not self.initial["last"]
            and self.initial["batches"] == 0
            and set(stamps(self.root)) == {"project.json", "charter.json"},
            "新项目继承了状态或自动派发",
        )

    def step(self, stage, n=1, *, denial="", pin=None, **packet):
        return self.site._process(
            "from verification.reuse05 import worker;worker()",
            [],
            dict(
                name=self.name,
                sequence=n,
                stage=stage,
                packet=packet,
                pin=pin or digest(self.charter),
                denial=denial,
            ),
        )

    def reject(self, label, reason, stage, n=1, **packet):
        result = self.step(stage, n, denial=reason, **packet)
        self.rejections.append(
            dict(case=label, action=stage, sequence=n, request=packet, reason=result["denied"])
        )

    def begin(self, n):
        proposal, event = volume05.offer(self, n)
        start = proposal["through"]
        selection = proposal["proposal"]["selection"]
        texts = self.texts[start : start + len(selection)]
        history = []
        if n == 1 and self.name != "letter":
            term = self.project["glossary"]["tide"]
            wrong = "海水" if self.name == "estuary" else "潮汐"
            draft = [texts[0].replace(term, wrong), *texts[1:]]
            self.step("submit", n, event=event, paragraphs=draft)
            comparison = self.step("compare", n, event=event)
            require(
                comparison["preview"]["blockers"] == ["§1 缺指定术语 tide"], "术语未按本书规则检查"
            )
            report = dict(
                reviewer=self.roles["reviewer"],
                target=comparison["target"],
                verdict="return",
                semantic="首段未体现本书语境。",
                terms=self.charter["terms"]["tide"],
                omissions="第二段注一已保留。",
                blockers=[f"首段将{wrong}改为{term}。"],
            )
            review = self.step("review", n, event=event, data=report)
            vote = dict(
                book05.intent(comparison, review, "approver"),
                actor=self.roles["approver"],
                decision="return",
            )
            self.step("decide", n, event=event, data=vote)
            history.append(dict(event=event, vote=vote, blockers=comparison["preview"]["blockers"]))
            self.step("resume", n)
            event = self.step("enqueue", n, target=proposal["target"], previous=event)["event"]
        sizes = self.step("submit", n, event=event, paragraphs=texts)
        view = self.step("compare", n, event=event)
        require(
            not view["preview"]["blockers"]
            and [r["after"] for r in view["preview"]["rows"]] == texts,
            "非本书候选",
        )
        return dict(
            event=event,
            sequence=n,
            proposal=proposal["proposal"],
            sizes=sizes,
            history=history,
            view=view,
        )

    def accept(self, pending, other=None):
        n, event, view = pending["sequence"], pending["event"], pending["view"]
        semantic, omissions = REVIEWS[self.name][n - 1]
        report = dict(
            reviewer=self.roles["reviewer"],
            target=view["target"],
            verdict="pass",
            semantic=semantic,
            omissions=omissions,
            blockers=[],
            terms=self.charter["terms"].get("tide", "家信无指定术语，核对日期。"),
        )
        review = self.step("review", n, event=event, data=report)
        vote = dict(
            book05.intent(view, review, "approver"),
            actor=self.roles["approver"],
            decision="approve",
        )
        if other:
            old = other.batches[0]
            for field in ("actor", "candidate", "target", "base", "review"):
                self.reject(
                    "foreign-" + field,
                    "目标底稿版本不符",
                    "decide",
                    n,
                    event=event,
                    data={**vote, field: old["vote"][field]},
                )
            self.reject(
                "foreign-vote", "目标底稿版本不符", "decide", n, event=event, data=old["vote"]
            )
            require(self.step("compare", n, event=event) == view, "拒绝后候选发生变化")
        self.step("decide", n, event=event, data=vote)
        write = dict(book05.intent(view, review, "writer"), actor=self.roles["writer"])
        if other:
            self.reject(
                "foreign-write",
                "目标底稿版本不符",
                "merge",
                n,
                event=event,
                data=dict(write, candidate=old["vote"]["candidate"]),
            )
        receipt = self.step("merge", n, event=event, data=write)["receipt"]
        if other:
            self.reject(
                "foreign-receipt",
                "合入回执不符",
                "deliver",
                n,
                event=event,
                data=dict(actor=self.roles["compiler"], receipt=old["seal"]["receipt"]),
            )
        self.step(
            "deliver", n, event=event, data=dict(actor=self.roles["compiler"], receipt=receipt)
        )
        seal = self.step("seal", n, event=event, actor=self.roles["compiler"])
        counts = self.step("counts", n, event=event)
        require(
            counts
            == dict(
                events=1 + len(pending["history"]),
                claims=1,
                stored=1,
                merged=1,
                delivered=1,
                child=None,
            )
            and seal["receipt"] == receipt,
            "事件、合入或交付重复",
        )
        self.batches.append(dict(**pending, vote=vote, seal=seal, counts=counts))
        seam = self.step("next", n)
        if seam["action"] == "boundary":
            self.step(
                "boundary",
                n,
                actor=self.roles["reviewer"],
                target=seam["target"],
                evidence="已对照本章段序、原文及章界。",
                resolutions=[],
            )

    def line(self, name):
        if self.name == "estuary":
            return book05.line_input(self, name)
        view = self.step("track", line=name)
        rows = []
        for i, item in enumerate(view["basis"]["evidence"]):
            row = dict(anchor=item["anchor"], questions=[])
            if name == "auxiliary":
                row["translation"] = AUXILIARY[self.name][i]
            else:
                source, translation, variant, citation, concept = PROOFS[self.name][i]
                row.update(
                    translation_sha256=item["translation"],
                    source_quote=source,
                    translation_quote=translation,
                    variant=variant,
                    citation=citation,
                    concept=concept,
                )
            rows.append(row)
        return dict(actor=self.roles[name], line=name, target=view["target"], rows=rows)

    def finish(self, foreign=None):
        end = self.step("next")
        require(
            end["action"] == "end"
            and not end["project_complete"]
            and end["through"] == len(self.texts),
            "未至卷末或提前结案",
        )
        before = book05.protected(self.root)
        lines = {}
        for name in ("auxiliary", "collation"):
            data = self.line(name)
            if foreign:
                prior = load(foreign.root / name / "submission.json")
                self.reject(
                    "foreign-" + name,
                    "范围或版本不符",
                    "submit-line",
                    **dict(data, target=prior["target"]),
                )
                require(not (self.root / name).exists(), "误写分线")
            lines[name] = self.step("submit-line", **data)
            require(
                lines[name] == self.step("check-line", line=name)
                and lines[name]["line_complete"]
                and not lines[name]["advances_formal"],
                "分线回执不符",
            )
        evidence = self.step("inspect")["evidence"]
        ready = self.step("compile", actor=self.roles["compiler"], target=evidence)
        actual = reuse_readback05.check(
            self.root, self.project, self.texts, self.charter["bibliography"]
        )
        vote = dict(
            actor=self.roles["owner"],
            target=ready["target"],
            decision="approve",
            evidence=self.project["title"] + "三线及成品模拟核验通过。",
        )
        if foreign:
            self.reject(
                "foreign-approval",
                "负责人明确批准",
                "approve",
                **dict(vote, target=foreign.result["close"]["target"]),
            )
            require(not (self.root / "final/approval.json").exists(), "误用整卷批准")
        approved = self.step("approve", **vote)
        request = dict(
            actor=self.roles["archivist"], target=ready["target"], approval=approved["approval"]
        )
        if foreign:
            self.reject(
                "foreign-archive",
                "整卷审批或目标不符",
                "close",
                **dict(request, approval=foreign.result["close"]["approval"]),
            )
            require(not (self.root / "final/archive.zip").exists(), "误用归档依据")
        close = self.step("close", **request)["close"]
        require(
            close["project_complete"]
            and close["next"] is None
            and self.step("inspect")["close"] == close
            and book05.protected(self.root) == before,
            "正式链变化或结案不可复验",
        )
        self.result = dict(
            scheme=self.scheme,
            project=digest(self.project),
            charter=digest(self.charter),
            initial=self.initial,
            batches=self.batches,
            formal_end=end,
            tracks=lines,
            rejected=self.rejections,
            files=ready["plan"]["outputs"],
            readback=actual,
            close=close,
        )
        save(self.root / "trace.json", self.result)


def switch(project, other):
    """Both checks use the receiving root. No stale request may even reserve its first batch."""
    project.reject(
        "foreign-contract", "charter.json 字节摘要不符", "next", pin=digest(other.charter)
    )
    project.reject(
        "foreign-progress", "无后继、已推进或选段变化", "prepare", target=other.initial["target"]
    )
    require(
        project.step("next") == project.initial
        and set(stamps(project.root)) == {"charter.json", "project.json"},
        "外书指令改变新书",
    )


def cycle(root, *, compatibility=None):
    require(not any((root / name).exists() for name in CASES), "仅限全新副本")
    site, scheme, installation = install(root, compatibility=compatibility)
    checks = {}

    def checkpoint(label, *projects):
        require(stamps(site.code) == installation, "运行程序、扩展或登记库变化")
        state = {p.name: stamps(p.root) for p in projects}
        checks[label] = dict(installation=digest(installation), projects=state)
        return state

    first = Project(site, "estuary", scheme)
    first.accept(first.begin(1))
    pending = first.begin(2)
    stopped = first.step("next")
    require(
        stopped["action"] == "reconcile"
        and stopped["through"] == 2
        and stopped["event"] == pending["event"],
        "第一书应保留次批待审稿",
    )
    frozen = checkpoint("before_switch", first)
    # Closed copies are evidence only. Never execute or rebind an archived order.
    for name, (checksum, _, _) in frozen[first.name].items():
        raw = lab.ordinary(first.root / name).read_bytes()
        require(sha256(raw).hexdigest() == checksum, "原停点在取证时变化")
        lab.exclusive(root / "stopped" / name, raw)
    save(root / "stopped.json", dict(stopped=stopped, review=pending, files=frozen["estuary"]))

    city = Project(site, "city", scheme)
    switch(city, first)
    city.accept(city.begin(1), first)
    for sequence in (2, 3):
        city.accept(city.begin(sequence))
    city.finish()
    after_city = checkpoint("after_city", first, city)
    require(after_city[first.name] == frozen[first.name], "第二书改写第一书")

    letter = Project(site, "letter", scheme)
    switch(letter, city)
    letter.accept(letter.begin(1), city)
    letter.finish(city)
    before_resume = checkpoint("before_resume", first, city, letter)
    require(all(before_resume[k] == v for k, v in after_city.items()), "短文改写已存在的书")

    # Drop the pending packet. Reconstruct the event from disk before any further decision.
    original = load(root / "stopped.json")
    recovered = first.step("next")
    require(
        recovered == original["stopped"] and original["files"] == before_resume[first.name],
        "原书冻结位置发生变化",
    )
    pending = original["review"]
    current = first.step("compare", recovered["sequence"], event=recovered["event"])
    require(current == pending["view"], "恢复到其他稿件")
    first.accept(pending, city)
    first.accept(first.begin(3))
    first.finish(letter)
    after_resume = checkpoint("after_resume", first, city, letter)
    require(
        all(after_resume[p.name] == before_resume[p.name] for p in (city, letter)),
        "接续改写第二书或短文",
    )
    save(root / "checkpoints.json", checks)
    result = dict(
        scheme=scheme,
        checkpoints=digest(checks),
        stopped=stopped,
        resumed=recovered,
        projects={
            p.name: dict(
                trace=digest(p.result),
                closed=p.result["close"],
                readback=p.result["readback"],
                rejected=len(p.rejections),
            )
            for p in (first, city, letter)
        },
    )
    save(root / "trace.json", result)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--keep", action="store_true", help="保留共享安装、三个独立卷根及证据")
    if parser.parse_args().keep:
        folder = Path(tempfile.mkdtemp(prefix="project05-"))
        print(folder, flush=True)
        print(encode(cycle(folder)["projects"]))
    else:
        with tempfile.TemporaryDirectory(prefix="project05-") as temp:
            print(encode(cycle(Path(temp))["projects"]))
