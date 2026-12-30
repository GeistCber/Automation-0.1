"""Explicit private-copy verification. Outputs identifiers and measurements, never text or keys."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from jobs.edition.adapter import TERMS
from kernel03.graph import digest, encode, load, require
from verification.translation_lab05 import EXPECTED, ROOT, Lab, exclusive, ordinary


CONFIG = ROOT / "config/translation"
PROJECT = "哲学著作首版中译"
INDEX = "9cdea0de4132eb32447db050709732085c551654f49c75f71c4f40b497596f94"
ORIGINALS = {
    "codex-a": "dd3ba74f165aa4cffe8ace4cefb866bfe935b343f0072667fde707c3690daa4a",
    "codex-b": "5a6acb2e296ffc4e7d867153ba6cb8d0c0265005deb3c9b001586cbaf5f1dbec",
}
# Recorded reader outputs, in the original order. Never derive these from new output.
READINGS = [
    (12084, "c8cf714f34415ae7c32df48eba9742edaa96d58c1b2f751483b838e618b33b84"),
    (54710, "5a79f9e43325163308f6779b0c8171554e955d57d8874f4868181e1176306c65"),
    (9716, "37a5793c1e48d9b6d89ff88718478a36a9be2b35b0141c32f8a641ac4a0ae251"),
    (9766, "b1e74ecb33815001e4df29a1cccd4db20953318451919fe2969e54eb65a20895"),
    (12274, "1c61e3db90bfd139a2fb01f1a987b98ede9239fc1a309b038fe926a3d64f06d2"),
    (9937, "5920798a823e69c7ff2dc74d544b65b12d399d764940b50bae98bcfd23dadaa9"),
    (7721, "47d1c9bc06d0f8eb99d53f344e1e1c047c7d835f9561cc91bb7dc114cbbca3f7"),
]


def _copy(path, expected, destination=None):
    source = ordinary(path)
    require(0 < source.stat().st_size <= 4194304, "输入大小异常")
    raw = source.read_bytes()
    require(sha256(raw).hexdigest() == expected, "已有副本摘要变化")
    if destination is not None:
        exclusive(destination, raw)
    return raw


def reference(lab, history):
    locations = load(CONFIG / "translation.json")["instructions"]
    pins = load(CONFIG / "project-files.json")
    approved = {**pins["rules"], **pins["snapshot_indexes"]}
    by_role = {role: approved[name] for role, name in locations.items()}
    for name in locations.values():
        _copy(history / PROJECT / name, approved[name], lab.root / "reference" / name)
    report = lab.run("reference", approved=by_role)
    require(
        set(report) == set(locations)
        and all(report[k]["sha256"] == h for k, h in by_role.items())
        and report["formal"]["crlf"] == 17
        and report["supplement"]["crlf"] == 19,
        "七项原始字节或换行不符",
    )
    return report


def _stage(lab, sample):
    hashes = json.loads(_copy(sample / "material.json", INDEX))
    spec = load(CONFIG / "translation.json")["instructions"]
    baseline = load(CONFIG / "checkpoint.json")
    refs = baseline["refs"]
    names = {
        **{k: spec[k] for k in ("supplement", "formal", "auxiliary_index", "handover", "project")},
        "book": refs["book"],
        "source": refs["source"],
        "aux": refs["D054"],
        "parallel": "笛卡尔/原著/la_wikisource_1685/blaeu1685_p101_150.json",
        "brief": "work.md",
    }
    files = {}
    for role, name in names.items():
        relative = name if role == "brief" else PROJECT + "/" + name
        _copy(sample / relative, hashes[relative], lab.home / relative)
        files[role] = dict(path=name, sha256=hashes[relative])
    require(len(hashes) == len(files), "非白名单材料")
    task = dict(
        profile="redacted-formal",
        root=PROJECT,
        section="resp-4",
        first=84,
        last=104,
        pages=[277, 286],
        parallel_pages=[135, 140],
        terms=sorted(TERMS),
        issues=[dict(file="D054", line=12, note="编号待核")],
        files=files,
    )
    return lab.definition(task), hashes


def _checked_receipt(lab, opened):
    reply = lab.run("receive", event=opened["event"])
    require("source" in reply, "未确认材料 " + reply.get("rejected", ""))
    source = reply["source"]
    baseline = load(CONFIG / "checkpoint.json")["domain"]["formal"]
    require(
        source["prefix"] == baseline["paragraphs_sha256"]
        and source["cursor"] == baseline["cursor_sha256"]
        and len(source["glossary"]) == 9
        and digest(source["glossary"])
        == "0e1c0b5c9b5addaf42ac34fb6b663a8bb92bda00ad13cdf20926a882995661ce"
        and source["issues"] == [dict(file="D054", line=12, note="编号待核")]
        and source["input_bytes"] == 2008884
        and source["reading_bytes"] == 116208
        and source["intake"] == "offline",
        "断点、术语、疑点或输入有变",
    )
    parts = source["attachments"]
    require(
        [(item["bytes"], item["sha256"]) for item in parts[1:]] == READINGS,
        "阅读输出与原七组记录不一致",
    )
    for item in parts:
        raw = _copy(lab.home / item["file"], item["sha256"])
        require(len(raw) == item["bytes"], "附件长度不符")
    return reply


def intake(lab, sample, candidates, group):
    definition, hashes = _stage(lab, sample)
    opened = lab.run("open", plan=definition)
    require("event" in opened, "离线收件未就绪 " + opened.get("rejected", ""))
    reply = _checked_receipt(lab, opened)
    source = reply["source"]
    original = candidates / group / "candidate.json"
    raw = _copy(original, ORIGINALS[group])
    normalized = encode(json.loads(raw.decode("utf-8-sig"))).encode()
    require((raw == normalized) == (group == "codex-b"), "意外的原件编码")
    exclusive(lab.home / "candidate.json", normalized)
    event = opened["event"]
    row = lab.run("row", event=event)
    require("segments" in row and len(row["segments"]) == 21, "附件被拒 " + row.get("rejected", ""))
    require(
        row["sha256"] == sha256(normalized).hexdigest()
        and row["segments"]
        == [sha256(p.encode()).hexdigest() for p in json.loads(raw)["paragraphs"]],
        "候选或逐段摘要不符",
    )
    answer = dict(attempt=source["attempt"], batch=source["batch"]["id"], rows=[row])

    def submit(value):
        return lab.run("submit", token=reply["token"], event=event, answer=value)

    part = lab.home / "reading" / "context.txt"
    saved = lab.root / "original-context"
    part.rename(saved)
    try:
        exclusive(part, saved.read_bytes() + b" ")
        require("阅读附件字节不符" in submit(answer).get("rejected", ""), "材料变化未拒绝")
    finally:
        if part.exists():
            part.rename(lab.root / "rejected-context")
        saved.rename(part)
    changed = dict(answer, rows=[dict(row, sha256="0" * 64)])
    require("摘要" in submit(changed).get("rejected", ""), "错误摘要未拒绝")
    stored = submit(answer)
    require(stored.get("status") == "stored", "收件失败 " + stored.get("rejected", ""))
    require(submit(answer)["status"] == "duplicate", "重复提交被再次执行")
    require("冲突" in submit(changed).get("rejected", ""), "冲突未拦截")
    status = lab.run("readback", event=event)
    require(
        status.get("candidate") == digest(answer) and status.get("queue") == "delivered",
        "重开回执不一致",
    )
    for relative, expected in hashes.items():
        _copy(sample / relative, expected)
        _copy(lab.home / relative, expected)
    _copy(original, ORIGINALS[group])
    return dict(
        **opened,
        **status,
        original=ORIGINALS[group],
        normalized_in_temp=raw != normalized,
        attachment=row,
        input_bytes=source["input_bytes"],
        parts=source["attachments"],
        request_bytes=reply["request_bytes"],
        response_bytes=len(encode(answer).encode()),
        prefix=source["prefix"],
        terms=len(source["glossary"]),
        markers=len(source["markers"]),
        issues=len(source["issues"]),
        work=reply["work"],
        view=reply["view"],
        changed_material_rejected=True,
        wrong_digest_rejected=True,
        duplicate="duplicate",
        conflict_rejected=True,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("history", "sample", "candidates"):
        parser.add_argument("--" + key, required=True, type=Path)
    args = parser.parse_args()
    require(
        args.history.name in ("内核实测-01", "统一动作实测-04")
        and args.sample.name in ("antigravity-a", "antigravity-b")
        and args.sample.parent.name == "完整译校对照-05"
        and args.candidates.name == "comparison-05"
        and args.candidates.parent.name == "automation05-native-lab",
        "只接受已核对的实验副本",
    )
    for path in vars(args).values():
        ordinary(path, directory=True)
    report = dict(package=EXPECTED, mode="offline_intake", host_calls=0, approvals=0, merges=0)
    for group in ORIGINALS:
        with TemporaryDirectory(prefix="project05-") as tmp:
            lab = Lab(Path(tmp))
            if "reference" not in report:
                report["reference"] = reference(lab, args.history)
            report[group] = intake(lab, args.sample, args.candidates, group)
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
