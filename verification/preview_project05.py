"""P1 replay. Read only named, pinned offline copies. Never use live clients or catalogues."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

from jobs.edition.preview_files import private_root
from kernel03.graph import digest, encode, load, require
from verification.project_translation05 import CONFIG, PROJECT, intake
from verification.translation_lab05 import ROOT, Lab, exclusive, ordinary


def inventory(root: Path) -> dict:
    """Include new files, directories and SQLite sidecars as well as existing file bytes."""
    result = {}
    for path in root.rglob("*"):
        info = path.lstat()
        value = (info.st_size, info.st_mtime_ns, info.st_ino, info.st_nlink)
        if info.st_nlink == 1 and path.is_file():
            value += (sha256(ordinary(path).read_bytes()).hexdigest(),)
        result[path.relative_to(root)] = value
    return result


def observe(project: Path, home: Path | None = None, *, historical=False) -> dict:
    """Run both public entry points sequentially with no shared interpreter state."""
    args = ["preview", "--project", str(project)]
    if historical:
        args.append("--historical")
    roots = [project]
    if home:
        roots.append(home)
        args.extend(["--home", str(home)])
    before = [inventory(r) for r in roots]
    outputs = []
    for command in (["-m", "automation"], [str(ROOT / "automation05.py")]):
        p = subprocess.run(
            [sys.executable, "-B", "-S", "-X", "utf8", *command, *args],
            cwd=ROOT,
            capture_output=True,
            timeout=45,
        )
        require(p.returncode == 0 and not p.stderr, "预览入口失败：" + p.stderr.decode()[:240])
        outputs.append(p.stdout)
        require([inventory(r) for r in roots] == before, "预览改动了副本或运行记录")
    require(outputs[0] == outputs[1], "旧入口与模块入口报告不同")
    return json.loads(outputs[0])


def _stage(history: Path, destination: Path) -> None:
    """Only copy pinned manuscript evidence, never copy gate state, credentials or scripts."""
    state = load(CONFIG / "checkpoint.json")
    refs = state["refs"]
    pins = load(CONFIG / "project-files.json")["snapshot_indexes"]
    files = {refs[k]: v for k, v in state["file_sha256"].items()}
    files[refs["queue"]] = state["queue_observation"]["snapshot_queue_sha256"]
    total = load(CONFIG / "translation.json")["instructions"]["auxiliary_index"]
    for name in (total, refs["aux_index"], refs["aux_pages"], refs["handover"]):
        files[name] = pins[name]
    for name, expected in files.items():
        raw = ordinary(history / PROJECT / name).read_bytes()
        require(sha256(raw).hexdigest() == expected, "历史证据字节变化")
        exclusive(destination / name, raw)


def replay(history: Path, sample: Path, candidates: Path, group: str) -> dict:
    """Keep historical project and 0.5 candidate evidence distinct, even for the same text."""
    for root in (history, sample, candidates):
        private_root(root)
    with TemporaryDirectory(prefix="project05-") as tmp:
        lab = Lab(Path(tmp))
        project = lab.root / "snapshot"
        _stage(history, project)
        saved = intake(lab, sample, candidates, group)
        report = observe(project, lab.home, historical=True)
        (order,) = report["orders"]
        tracks = report["tracks"]
        formal = tracks["formal"]
        require(
            report["status"] == "incomplete"
            and [i["source"] for i in report["issues"]] == ["domain.deep_review.evidence_refs"]
            and report["next_check"]["action"] == "reconcile_effects"
            and formal["merged_through"] == formal["delivered_through"] == 83
            and formal["approved_through"] is None
            and formal["glossary_entries"] == 153
            and tracks["auxiliary"]["candidate"] == "D054"
            and tracks["auxiliary"]["total_index_checked"]
            and tracks["deep_review"]["status"] == "unknown"
            and order["candidate"]["sha256"] == saved["candidate"]
            and order["phase"] == "submitted"
            and order["range"]["first"] == 84
            and order["range"]["last"] == 104
            and order["material_bytes"] == saved["input_bytes"]
            and order["reading_bytes"] == 116208,
            "预览与历史断点或原收件回执不符 " + str(report["issues"]),
        )
        after = lab.run("readback", event=saved["event"])
        require(after["candidate"] == saved["candidate"], "预览后旧单无法接续")
        return dict(
            group=group,
            merged=83,
            compiled=83,
            submitted=[84, 104],
            candidate=saved["candidate"][:12],
            package=order["package"]["version"],
            deep_review="unknown",
            next_check=report["next_check"]["action"],
            unchanged=True,
        )


def fixture(root: Path, material_root: Path, *, compiled=None) -> dict:
    """Small synthetic book with evidence in three separate tracks and dummy output bytes."""
    book = load(material_root / "book.json")
    rows = book["outline"][0]["paragraphs"]
    saved = load(material_root / "book.json")
    if compiled is not None:
        saved["outline"][0]["paragraphs"] = rows[:compiled]
    refs = {}
    pins = {}

    def put(role, name, value):
        raw = encode(value).encode() if isinstance(value, dict) else value
        exclusive(root / name, raw)
        refs[role] = name
        pins[role] = sha256(raw).hexdigest()
        return pins[role]

    put("book", "book.json", book)
    put("source", "pages.json", (material_root / "pages.json").read_bytes())
    fragment = digest(rows[-1])
    item = dict(section_id="essay", result_section_sha256=digest(rows), fragment_sha256=fragment)
    put("ledger", "book-合并台账.json", dict(accepted_tasks={"m1": item}))
    approval = dict(decision="approve", merge_id="m1", fragment_sha256=fragment)
    put("approval", "approval.json", approval)
    old = put("delivery_book", "prior/book.json", saved)
    outputs = {}
    for role, name in (("pdf", "a.pdf"), ("docx", "a.docx"), ("chapter_table", "章节表.tsv")):
        outputs[name] = put(role, name, ("synthetic " + name).encode())
    record = dict(book_sha256=old, source_sha256=pins["source"], outputs=outputs)
    put("compile_record", "编译记录.json", record)
    put("handover", "交接.md", b"synthetic handover")
    task = dict(id="book-1", status="pending", book_json=refs["book"], lease=None)
    budget = dict(max_sections_per_run=1, max_source_pages_per_run=3)
    put("queue", "queue.json", dict(tasks=[task], budget=budget))
    put("B1", "volume/B1.md", b"synthetic notes")
    put("aux_total", "index.md", b"volume/index.md")
    put("aux_index", "volume/index.md", b"B1.md")
    put("aux_pages", "volume/pages.tsv", b"PA1\tB1.md:1\nPA2\tB1.md:2")
    aux = dict(
        candidate_id="B1",
        edition="参考本",
        candidate_pages=["PA1", "PA2"],
        volume_index_reported_through="PA2",
        out_of_scope_notes=["异文待核"],
    )
    review = dict(
        target="essay",
        accepted_ranges=["essay.P1"],
        rule_versions=["v3"],
        unresolved=["引文来源待核"],
    )
    put("report", "review.json", dict(**review, source_sha256=pins["source"]))
    formal = dict(
        edition="校订本",
        section="essay",
        source_id=book["source"],
        paragraph_count=len(rows),
        paragraphs_sha256=digest(rows),
        cursor_sha256=digest(book["cursor"]),
        glossary_sha256=digest(book["glossary"]),
        unresolved=["术语待定"],
    )
    state = dict(
        instance_id="test-copy",
        definition="example",
        definition_revision="1",
        revision=3,
        control=dict(mode="preview", active_claim=None, authorization=None),
        last_attempt=dict(verify_before_replay=False),
        stop=dict(observed="user_stop"),
        last_confirmed=dict(last_merge_id="m1", task_id=task["id"]),
        refs=refs,
        file_sha256=pins,
        domain=dict(
            work="示例",
            volume="卷一",
            formal=formal,
            auxiliary=aux,
            deep_review=dict(**review, status="partial", evidence_refs=["report"]),
        ),
    )
    exclusive(root / "checkpoint.json", encode(state).encode())
    return state


def example(root: Path) -> tuple[Path, Lab, str]:
    """Set up a disposable candidate for 21–22 without granting approval or writing a book."""
    from verification.test_project_translation05 import material, proposal

    lab = Lab(root)
    task = material(lab.home)
    inputs = lab.home / "input"
    path = inputs / "book.json"
    book = load(path)
    book["outline"][0]["paragraphs"] = [f"示例 {i}" for i in range(1, 21)]
    book["cursor"].update(last="anchor-20", next="anchor-21")
    path.write_bytes(encode(book).encode())
    task["files"]["book"]["sha256"] = digest(book)
    task.update(first=21, last=22)
    event = lab.run("open", plan=lab.definition(task))["event"]
    reply = lab.run("receive", event=event)
    exclusive(lab.home / "candidate.json", encode(proposal()).encode())
    row = lab.run("row", event=event)
    answer = dict(attempt=reply["source"]["attempt"], batch="essay.P21-22", rows=[row])
    stored = lab.run("submit", event=event, token=reply["token"], answer=answer)
    require(stored["status"] == "stored", "合成候选未收存")
    project = root / "snapshot"
    fixture(project, inputs, compiled=15)
    return project, lab, event


if __name__ == "__main__":
    if sys.argv[1:] == ["--example"]:
        with TemporaryDirectory(prefix="project05-") as tmp:
            project, lab, _ = example(Path(tmp))
            print(json.dumps(observe(project, lab.home), indent=2, ensure_ascii=False))
        raise SystemExit
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("history", "sample", "candidates"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--group", choices=["codex-a", "codex-b"], required=True)
    print(json.dumps(replay(**vars(parser.parse_args())), ensure_ascii=False))
