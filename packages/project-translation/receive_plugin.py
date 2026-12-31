"""Body-only submissions through the native broker. No standalone writer or user paths."""

from contextlib import closing
from dataclasses import replace
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from xml.etree import ElementTree

from jobs.edition.preview_files import Evidence, parse, private_root
from jobs.schema import TEXT, obj
from kernel03.graph import digest, encode, require
from kernel03.runtime import Runtime
from pull05 import correction, packages, publication

NAME = "project-translation-receive"
VERSION = "1.8.0"
STRINGS = {"type": "array", "items": TEXT}
DOCUMENT = obj(dict(paragraphs=STRINGS, notes=STRINGS, issues=STRINGS))
SUBMIT = obj(
    dict(attempt=TEXT, batch=TEXT, manifest=TEXT, rows={"type": "array", "items": DOCUMENT})
)


def _grant(home, seed, binding, work, *, replay=False):
    m = binding
    link = m["native_link"]
    src = seed["fixed"]["source"]
    require(
        (replay or (m["phase"] == "confirmed" and m["lease"]))
        and m["ack"] == seed["fixed"]["handoff"]["expected"]
        and all(m[k] == link[k] for k in ("host", "thread", "generation"))
        and m["schedule_attempt"] == link["attempt"]
        and link.get("turn")
        and m["thread"] == seed["definition05"]["scope"][0]["thread"]
        and [m["host"]] == seed["definition05"]["allowed_hosts"]
        and seed["package05"]["id"] == NAME
        and seed["package05"]["version"] == VERSION,
        "本轮尚未确认或原会话不符",
    )
    require(
        src["candidate"] == f"candidate-{len(src['history']) + 1}.json" and len(src["history"]) < 3,
        "候选位置不符",
    )
    attempt = m.get("correction", {}).get("attempt", src["attempt"])
    return dict(
        enabled=False,
        action="receive_candidate",
        event=m["event"],
        workspace=digest(str(home)),
        host=m["host"],
        thread=m["thread"],
        generation=m["generation"],
        turn=link["turn"],
        dispatch=m["schedule_attempt"],
        attempt=attempt,
        package=seed["package05"]["digest"],
        plan=digest(seed["definition05"]),
        work=digest(work),
        instruction=digest(m["instruction"]),
        ack=digest(m["ack"]),
        batch=src["batch"]["id"],
        manifest=src["manifest"],
        limit=seed["delivery05"]["max_response_bytes"],
    )


def _permit(grant):
    return packages.PACKAGE_ROOT / ".local05" / ("candidate-" + grant["event"] + ".json")


def _presence(path):
    try:
        path.lstat()
    except FileNotFoundError:
        return False
    return True


def _publish(home, name, raw):
    """Expose only a complete, flushed file, never replace an existing destination."""
    folder = private_root(home)
    target = folder / name
    stream = NamedTemporaryFile(mode="wb", dir=folder, prefix=".receive-", delete=False)
    temp = Path(stream.name)
    try:
        with stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        require(Evidence(folder).read(temp.name) == raw, "临时稿不符")
        if os.name == "nt":
            temp.rename(target)
        else:
            os.link(temp, target, follow_symlinks=False)
    finally:
        temp.unlink(missing_ok=True)


def _receipt(job, src, wire):
    require(
        type(wire) is dict
        and set(wire) == {"attempt", "batch", "manifest", "rows"}
        and wire["manifest"] == src["manifest"]
        and wire["batch"] == src["batch"]["id"]
        and type(wire["rows"]) is list
        and len(wire["rows"]) == 1,
        "须提交本批唯一正文，不接受路径或旧附件回执",
    )
    doc = wire["rows"][0]
    raw = encode(doc).encode()
    require(len(raw) <= job.config["candidate_bytes"], "候选超限")
    segments = job.candidate.inspect(raw, src, job.files)
    for unit, paragraph in zip(src["selection"], doc["paragraphs"], strict=True):
        nodes = ElementTree.fromstring("<p>" + paragraph + "</p>").iter("fn")
        require(
            [node.attrib["n"] for node in nodes] == unit["notes"]
            and paragraph.count("<fn ") == len(unit["notes"]),
            "注释归属不符",
        )
    require(
        all(segments != old["attachment"]["segments"] for old in src["history"]),
        "不得换号重交退回的译文",
    )
    row = dict(
        file=src["candidate"], bytes=len(raw), sha256=job.files.fingerprint(raw), segments=segments
    )
    return raw, dict(attempt=wire["attempt"], batch=wire["batch"], rows=[row])


def _records(sql, kind):
    return [
        parse(raw)
        for (raw,) in sql.execute("SELECT detail FROM delivery WHERE kind=? ORDER BY seq", (kind,))
    ]


def _stored(home, sql, seed, m, request):
    """Rebuild the historical receipt without reusing or renewing a live permit."""
    src = seed["fixed"]["source"]
    grant = _grant(home, seed, m, correction.check(m, request), replay=True)
    grant["enabled"] = True
    answer = m["answer"]
    (row,) = answer["rows"]
    doc = Evidence(home).document(src["candidate"], row["sha256"])
    wire = dict(
        attempt=grant["attempt"], batch=grant["batch"], manifest=grant["manifest"], rows=[doc]
    )
    entry = dict(
        wire=digest(wire),
        grant=digest(grant),
        candidate=digest(answer),
        document=digest(doc),
        turn=grant["turn"],
        attempt=grant["attempt"],
    )
    stored = dict(candidate=entry["candidate"], host=grant["host"])
    if "correction" in m:
        stored.update(correction=m["correction"])
    require(
        "submission_pending" not in m
        and answer["attempt"] == entry["attempt"]
        and answer["batch"] == grant["batch"]
        and row["file"] == src["candidate"]
        and m["candidate"] == entry["candidate"]
        and m.get("submission_receipt") == entry
        and _records(sql, "submission_reserved") == [entry]
        and _records(sql, "stored") == [stored],
        "正文收存证据不符",
    )


def bundled_job(local):
    # local() creates a private module per reviewed package, never a shared installation.
    route = local("route_plugin.py")
    route.NAME, route.VERSION = NAME, VERSION
    original = route.verify_recipient

    def verify_recipient(home, event, batch, selection):
        original(home, event, batch, selection)
        files = Evidence(home)
        name = f"native05-{event}.sqlite3"
        with files.database(name), closing(Runtime(files.path(name), readonly=True)) as rt:
            m, state, seed = publication.inspect_order(rt, event)
            _stored(home, rt.db, seed, m, state["facts"]["request"])

    route.verify_recipient = verify_recipient
    previous = route.bundled_job(local)
    parent = type(previous.factory())

    class ReceivingJob(parent):
        @staticmethod
        def confirm_next(checking):
            require(not checking, "禁止仅核验订单交稿")
            return (
                "只经 submit 交正文。answer 只含本次 work 的 attempt、"
                "batch.id 对应的 batch、manifest "
                "及 rows。rows 是单元素数组，元素只含 paragraphs、notes、issues 三个字符串数组。"
                "按 selection 逐段，至少一条校记。禁止选路径、写文件、审批或合入。"
            )

        def grant_preview(self, home, seed, m, request):
            self.check_request(seed, request)
            grant = _grant(home, seed, m, correction.check(m, request))
            return dict(grant=grant, path=str(_permit(grant)))

        def receive_submission(self, b, m, wire, work):
            grant = _grant(b.home, b.seed, m, work)
            require(
                type(wire) is dict and wire.get("attempt") == grant["attempt"], "非已确认的请求"
            )
            confirmed = _records(b.sql, "confirmed")
            require(
                confirmed
                and confirmed[-1]["ack"] == grant["ack"]
                and confirmed[-1].get("correction") == m.get("correction")
                and confirmed[-1].get("skill") == m.get("skill"),
                "确认回执不符",
            )
            grant["enabled"] = True
            path = _permit(grant)
            require(_presence(path), "缺少本轮正文许可")
            Evidence(path.parent).read(path.name, digest(grant), limit=8192)
            src = b.seed["fixed"]["source"]
            raw, answer = _receipt(self, src, wire)
            require(len(encode(answer).encode()) <= grant["limit"], "回执超限")
            receipt = dict(
                wire=digest(wire),
                grant=digest(grant),
                candidate=digest(answer),
                document=answer["rows"][0]["sha256"],
                turn=grant["turn"],
                attempt=grant["attempt"],
            )
            home = private_root(b.home)
            name = src["candidate"]
            exists = _presence(home / name)
            reserved = _records(b.sql, "submission_reserved")
            if "submission_pending" not in m:
                require(not exists and not reserved, "存在未核清的候选或预约")
                return receipt, None
            require(reserved == [receipt] and m["submission_pending"] == receipt, "与原预约冲突")
            if not exists:
                _publish(home, name, raw)
            require(Evidence(home).read(name, receipt["document"]) == raw, "原单候选冲突")
            return receipt, answer

        def check_order(self, b, m):
            super().check_order(b, m)
            if m.get("candidate"):
                _stored(b.home, b.sql, b.seed, m, b.rt.state()["facts"]["request"])

    def factory(*_):
        base = previous.factory()
        job = ReceivingJob(base.files, base.materials, base.candidate, base.delivery)
        for name in (
            "source",
            "template",
            "artifacts",
            "review",
            "formats",
            "archive",
            "exists",
            "save",
        ):
            setattr(job, name, getattr(base, name))
        return job

    return replace(previous, submit=SUBMIT, factory=factory)
