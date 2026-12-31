"""Rebuild closure evidence on every read. A previous signature never hides lost work."""

from hashlib import sha256
from io import BytesIO
import os
from zipfile import BadZipFile, ZIP_STORED, ZipFile, ZipInfo

from jobs.edition.preview_files import Evidence, private_root
from kernel03.graph import digest, encode, require


def _bytes(value):
    return encode(value).encode()


def _hash(raw):
    return sha256(raw).hexdigest()


OUTPUTS = (
    "intent.json",
    "book.json",
    "chapters.tsv",
    "memory.json",
    "index.json",
    "bibliography.json",
    "evidence.json",
    "book.docx",
    "book.pdf",
    "book.epub",
    "compile.json",
    "handover.json",
)


def _outputs(job, vol, proof, lines, folder, missing, completed, publish):
    book = dict(vol.book, bibliography=vol.charter["bibliography"])
    inputs = dict(
        evidence=digest(proof),
        template=vol.charter["template"],
        tracks={k: digest(v["receipt.json"]) for k, v in lines.items()},
    )
    data = {
        "intent.json": _bytes(dict(**inputs, compiler=vol.project["roles"]["compiler"])),
        "book.json": _bytes(book),
        "chapters.tsv": job.template.render("chapter_table", book),
        "memory.json": _bytes(proof["memory"]),
        "index.json": _bytes(
            dict(
                volume=vol.pin,
                first=proof["first"],
                last=proof["last"],
                paragraphs=proof["index"],
            )
        ),
        "bibliography.json": _bytes(dict(references=book["bibliography"])),
        "evidence.json": _bytes(proof),
    }

    def take(name, expected):
        if name in missing:
            if not publish:
                return None
            _put(folder, name, expected)
            completed.append(name)
        e = Evidence(folder)
        return e.read(name, _hash(expected)) if expected is not None else e.read(name)

    for name, raw in data.items():
        saved = take(name, raw)
        if saved is None:
            return {}
        if name == "chapters.tsv":
            job.template.verify("chapter_table", saved, book)
    for kind, compiler in job.formats.items():
        name = "book." + kind
        raw = compiler.render(book) if publish and name in missing else None
        saved = take(name, raw)
        if saved is None:
            return {}
        compiler.verify(saved, book)
        data[name] = saved
    record = dict(inputs, outputs={k: _hash(v) for k, v in data.items()})
    data["compile.json"] = _bytes(record)
    data["handover.json"] = _bytes(
        dict(
            project=vol.project["instance"],
            charter=proof["charter"],
            release=job.pin,
            cursor=book["cursor"],
            compile_sha256=digest(record),
            batches=len(vol.history),
            through=vol.offset,
            next=None,
            tracks={
                name: dict(
                    receipt=docs["receipt.json"],
                    unresolved=docs["index.json"]["unresolved"],
                    next=docs["index.json"]["next"],
                )
                for name, docs in lines.items()
            },
        )
    )
    for name in ("compile.json", "handover.json"):
        if take(name, data[name]) is None:
            return {}
    return data


def _put(folder, name, raw):
    require(0 < len(raw) <= 32 << 20, "交付文件为空或超限")
    with (private_root(folder) / name).open("xb") as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())
    Evidence(folder).read(name, _hash(raw))


def _missing(job, folder):
    existing = set()
    if job.exists(folder):
        existing = {f.name for f in private_root(folder).iterdir()}
    gates = ["approval.json", "archive.zip", "close.json"]
    require(existing <= set(OUTPUTS) | set(gates), "整卷存在未核对文件")
    expected = list(OUTPUTS) + gates
    require(
        set(expected[: len(existing)]) == existing,
        "既有回执前缺少必交件，禁止跳过或覆盖",
    )
    return [k for k in OUTPUTS if k not in existing]


def _vote(vol, target, packet):
    require(
        set(packet) == {"actor", "target", "decision", "evidence"}
        and packet["actor"] == vol.charter["roles"]["owner"]
        and packet["target"] == target
        and packet["decision"] == "approve"
        and type(packet["evidence"]) is str
        and packet["evidence"].strip(),
        "结案须项目负责人明确批准当前版本、成品与三线回执",
    )


def _archive(vol, proof, data, lines, approval):
    """An offline copy with decisions and source references, no live claim or credential."""
    members = {"final/" + k: raw for k, raw in data.items()}
    members["final/approval.json"] = _bytes(approval)
    members["charter.json"] = _bytes(vol.charter)
    members["project.json"] = _bytes(vol.project)
    for line, docs in lines.items():
        for name, doc in docs.items():
            members[line + "/" + name] = _bytes(doc)
    for item, evidence in zip(vol.history, proof["batches"], strict=True):
        batch = f"batch-{item['sequence']:04d}"
        e = Evidence(vol.root / batch)
        for path in (
            "batch.json",
            "context.json",
            "checkpoint.json",
            "edition/ledger.json",
            "edition/approval.json",
            "edition/handover.json",
            "edition/compile.json",
            "edition/book.json",
            "edition/chapters.tsv",
            "edition/book.docx",
            "edition/book.pdf",
        ):
            members[batch + "/" + path] = e.read(path)
        for name, pin in evidence["evidence"]["candidates"].items():
            members[batch + "/" + name] = e.read(name, pin)
    listing = {name: _hash(raw) for name, raw in members.items()}
    members["manifest.json"] = _bytes(listing)
    return members, listing


def _pack(members):
    output = BytesIO()
    with ZipFile(output, "w") as z:
        for name in sorted(members):
            z.writestr(ZipInfo(name), members[name])
    return output.getvalue()


def _read_archive(folder, members):
    saved = Evidence(folder).read("archive.zip", limit=32 << 20)
    try:
        with ZipFile(BytesIO(saved)) as z:
            require(z.namelist() == sorted(members), "归档成员冲突")
            for info in z.infolist():
                raw = members[info.filename]
                require(
                    info.compress_type == ZIP_STORED
                    and info.file_size == len(raw)
                    and z.read(info) == raw,
                    "归档索引或内容冲突",
                )
    except BadZipFile as exc:
        raise ValueError("归档损坏") from exc
    return _hash(saved)


def command(job, vol, proof, lines, action, packet):
    require(action in ("compile", "inspect", "approve", "close"), "未知整卷操作")
    folder = vol.root / "final"
    missing = _missing(job, folder)
    completed = []
    if action == "compile":
        require(
            packet == dict(actor=vol.project["roles"]["compiler"], target=digest(proof)),
            "编译人或书稿版本不符",
        )
        folder.mkdir(exist_ok=True)
    data = _outputs(job, vol, proof, lines, folder, missing, completed, action == "compile")
    missing = _missing(job, folder)
    report = dict(
        project_complete=False,
        formal_complete=True,
        missing=missing,
        completed_now=completed,
        evidence=digest(proof),
        through=vol.offset,
        next=None,
        approved=False,
        tracks={k: docs["receipt.json"] for k, docs in lines.items()},
    )
    if missing:
        require(action == "inspect", "整卷必交件未齐")
        return report
    plan = dict(
        charter=proof["charter"],
        release=job.pin,
        book=proof["book"],
        outputs={k: _hash(v) for k, v in data.items()},
    )
    target = digest(plan)
    report.update(target=target, plan=plan)
    if action == "approve":
        _vote(vol, target, packet)
        job.save(folder, "approval.json", packet)
    if not job.exists(folder / "approval.json"):
        require(action != "close", "整卷尚未批准")
        return report
    approval = Evidence(folder).document("approval.json")
    Evidence(folder).read("approval.json", digest(approval))
    _vote(vol, target, approval)
    report["approved"] = True
    report["approval"] = digest(approval)
    if action == "close":
        require(
            packet
            == dict(
                actor=vol.charter["roles"]["archivist"], target=target, approval=digest(approval)
            ),
            "归档人、整卷审批或目标不符",
        )
    elif not job.exists(folder / "archive.zip"):
        return report
    members, listing = _archive(vol, proof, data, lines, approval)
    if action == "close" and not job.exists(folder / "archive.zip"):
        _put(folder, "archive.zip", _pack(members))
        completed.append("archive.zip")
    receipt = dict(
        project_complete=True,
        approval=digest(approval),
        target=target,
        archive=_read_archive(folder, members),
        evidence=digest(proof),
        through=vol.offset,
        actor=vol.charter["roles"]["archivist"],
        last_receipt=vol.previous,
        manifest=digest(listing),
        next=None,
    )
    if action == "close" and not job.exists(folder / "close.json"):
        job.save(folder, "close.json", receipt)
        completed.append("close.json")
    if job.exists(folder / "close.json"):
        Evidence(folder).read("close.json", digest(receipt))
        report.update(project_complete=True, close=receipt)
    return report
