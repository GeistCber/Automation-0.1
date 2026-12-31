"""Separate structural evidence, editorial opinion, operator decision and copy write."""

import re
from xml.etree import ElementTree

from jobs.edition.preview_files import Evidence, parse
from kernel03.graph import digest, encode, require
from pull05 import ownership, relay


def _roles(b):
    return b.seed["definition05"]["scope"][0]["roles"]


def _one(b, kind, expected):
    rows = b.sql.execute("SELECT detail FROM delivery WHERE kind=?", (kind,)).fetchall()
    require(rows == [(encode(expected),)], "缺少唯一回执或记录冲突 " + kind)


def _compare(b, m):
    src = b.seed["fixed"]["source"]
    file = m["answer"]["rows"][0]
    copy = Evidence(b.home)
    draft = copy.document(src["candidate"], file["sha256"])
    prior = src["history"]
    previous = None
    if prior:
        old = prior[-1]["attachment"]
        previous = copy.document(old["file"], old["sha256"])["paragraphs"]
    issues, rows = [], []
    base = Evidence(b.home / "base")
    checkpoint = base.document("checkpoint.json", src["checkpoint"])
    target = base.document(checkpoint["refs"]["book"], src["base"])
    target["outline"][0]["paragraphs"].extend(draft["paragraphs"])
    try:
        b.adapter.template.validate(target)
    except ValueError as exc:
        issues.append(str(exc))
    for i, (original, text) in enumerate(zip(src["units"], draft["paragraphs"], strict=True)):
        number = src["batch"]["first"] + i
        root = ElementTree.fromstring("<p>" + text + "</p>")
        notes = [tag.get("n") for tag in root.iter("fn")]
        expected = re.findall(r'<fn n="([^"]+)">', original)
        if notes != expected or len(expected) != original.count("<fn"):
            issues.append(f"§{number} 注号或次序与原文不符")
        for note in root.iter("fn"):
            tail = note.tail
            note.clear()
            note.tail = tail
        body = "".join(root.itertext())
        for term, translation in src["glossary"].items():
            if term in original and translation not in body:
                issues.append(f"§{number} 缺指定术语 {term}")
        rows.append(
            dict(
                number=number,
                source_line=src["first_line"] + i,
                original=original,
                before=previous[i] if previous else None,
                after=text,
                changed=previous is None or text != previous[i],
                notes=notes,
            )
        )
    return dict(
        event=m["event"],
        batch=src["batch"],
        revision=len(prior) + 1,
        parent=prior[-1]["candidate"] if prior else None,
        base=src["base"],
        checkpoint=src["checkpoint"],
        candidate=m["candidate"],
        attachment=file["sha256"],
        package=b.seed["package05"]["digest"],
        plan=digest(b.seed["definition05"]),
        rows=rows,
        blockers=issues,
        issues=draft["issues"],
        notes=draft["notes"],
        next_anchor=src["next_anchor"],
    )


def compare_and_record(b):
    """Rebuild the merge preview from the verified candidate and its immediate parent."""
    b.audit()
    with b.transaction() as m:
        require(m["phase"] == "review" and not b.blocked(), "只对照待审稿")
        b.check_schedule(m)
        view = _compare(b, m)
        target = digest(view)
        if "comparison" not in m:
            m["comparison"] = target
            b.log("compared", target=target, blockers=view["blockers"])
        require(m["comparison"] == target, "合入预览变化")
        _one(b, "compared", dict(target=target, blockers=view["blockers"]))
        return dict(target=target, preview=view)


def _check_report(b, view, report):
    fields = ("semantic", "terms", "omissions")
    verdict = report.get("verdict")
    require(
        set(report) == {"reviewer", "target", "verdict", "blockers", *fields}
        and report["reviewer"] == _roles(b)["reviewer"]
        and report["target"] == digest(view)
        and verdict in ("pass", "return", "reject")
        and all(type(report[k]) is str and report[k].strip() for k in fields)
        and type(report["blockers"]) is list
        and all(type(v) is str and v.strip() for v in report["blockers"])
        and len(encode(report).encode()) <= 4096,
        "审校人、对象、结论或语义、术语、漏译依据不全",
    )
    if verdict == "pass":
        require(not (view["blockers"] or report["blockers"]), "尚有阻断项")
    elif verdict == "return":
        require(report["blockers"], "退修须列明修改要求")


def record_review(b, report):
    """One immutable opinion per candidate. A pass does not authorize a write."""
    b.audit()
    with b.transaction() as m:
        require(m["phase"] == "review" and not b.blocked(), "仅能审校待审候选")
        b.check_schedule(m)
        view = _compare(b, m)
        _check_report(b, view, report)
        require(m.get("comparison") == digest(view), "须先核对当前合入预览")
        if "formal_review" not in m:
            m["formal_review"] = report
            b.log("formal_review", **report)
        require(m["formal_review"] == report, "审校意见冲突")
        _one(b, "formal_review", report)
        return dict(review=digest(report), verdict=report["verdict"])


def _verified(b, m):
    b.adapter.check_order(b, m)
    require(not b.blocked() and m["candidate"] == digest(m["answer"]), "已暂停或候选变化")
    view = _compare(b, m)
    report = m.get("formal_review")
    require(report and m["comparison"] == digest(view), "当前版本缺少审校或底稿变化")
    _check_report(b, view, report)
    _one(b, "compared", dict(target=digest(view), blockers=view["blockers"]))
    _one(b, "formal_review", report)
    _one(b, "native_receipt_verified", dict(turn=m["turn"], candidate=m["candidate"]))
    _one(b, "verified", dict(candidate=m["candidate"]))
    return view, report


def _intent(b, m, role, packet):
    view, report = _verified(b, m)
    expected = dict(
        actor=_roles(b)[role],
        target=digest(view),
        review=digest(report),
        candidate=m["candidate"],
        base=view["base"],
    )
    require(packet == expected, "角色、预览、审校、候选或目标底稿版本不符")
    return view, report


def gate(b, m):
    """Broker.decide calls this even on the legacy operator CLI."""
    _, report = _intent(b, m, "approver", getattr(b, "formal_approval", None))
    require(report["verdict"] == "pass", "退回稿或驳回稿不能批准")


def _decide(b, packet):
    b.audit()
    token = packet.pop("token")
    action = packet.pop("decision")
    m = b.meta()
    _, report = _intent(b, m, "approver", packet)
    choice = "approve" if report["verdict"] == "pass" else report["verdict"]
    require(choice == action, "决定与本稿审校结论不符")
    b.formal_approval = packet
    try:
        result = b.decide(token, "approve" if action == "approve" else "reject")
    finally:
        del b.formal_approval
    if action != "approve":
        relay.finish(b.home, m["event"])
    return dict(phase=result["phase"], decision=action, candidate=m["candidate"])


def write(b, m, receipt):
    """Only ownership.merge calls here, inside its attached-database transaction."""
    view, report = _intent(b, m, "writer", getattr(b, "formal_write", None))
    require(report["verdict"] == "pass", "只允许合入获批修订稿")
    b.adapter.artifacts.fresh(b.home)
    edition = b.adapter.artifacts.edition(b, m, receipt, view)
    b.adapter.template.validate(edition["book"])
    b.sql.execute(
        "CREATE TABLE IF NOT EXISTS stops.formal_editions("
        "scope TEXT PRIMARY KEY,receipt TEXT UNIQUE,body TEXT NOT NULL)"
    )
    b.sql.execute(
        "INSERT INTO stops.formal_editions VALUES(?,?,?)", (b.scope, receipt, encode(edition))
    )
    b.log("formal_merge", receipt=receipt, edition=digest(edition), writer=_roles(b)["writer"])


def _merged(b, m, receipt):
    view, report = _verified(b, m)
    state = b.rt.state()
    facts = state["facts"]
    require(
        report["verdict"] == "pass"
        and m["phase"] == state["mode"] == "closed"
        and facts["decision"] == "approve"
        and facts["actor"] == "operator"
        and facts["reviewed_hash"] == m["candidate"]
        and receipt
        == m.get("merged")
        == digest([b.scope, m["event"], m["candidate"], state["rev"]]),
        "批准或合入依据冲突",
    )
    _one(b, "decision", dict(choice="approve", candidate=m["candidate"]))
    _one(b, "merged", dict(candidate=m["candidate"], receipt=receipt))
    result = b.sql.execute(
        "SELECT a.event,a.candidate,r.receipt,r.body,f.body "
        "FROM stops.accepted a JOIN stops.results r USING(scope,event,candidate) "
        "JOIN stops.formal_editions f USING(scope,receipt) WHERE a.scope=?",
        (b.scope,),
    ).fetchone()
    require(
        result and result[:4] == (m["event"], m["candidate"], receipt, encode(m["answer"])),
        "合入台账或候选回执冲突",
    )
    edition = parse(result[4])
    require(edition == b.adapter.artifacts.edition(b, m, receipt, view), "正文、游标或台账变化")
    _one(
        b,
        "formal_merge",
        dict(receipt=receipt, edition=digest(edition), writer=_roles(b)["writer"]),
    )
    return edition


def check_written(b, m, receipt):
    """Do not release the scheduler slot just because the manuscript was merged."""
    edition = _merged(b, m, receipt)
    b.adapter.artifacts.verify(b, m, edition)


def operate(b, operation, packet):
    """Operator commands are never registered as model tools."""
    if operation == "compare":
        return compare_and_record(b)
    if operation == "review":
        return record_review(b, packet)
    if operation == "decide":
        return _decide(b, dict(packet))
    b.audit()
    m = b.meta()
    if operation == "merge":
        require(b.rt.state()["facts"].get("decision") == "approve", "须批准当前修订稿")
        _intent(b, m, "writer", packet)
        if not m.get("merged"):
            b.formal_write = packet
            try:
                ownership.merge(b, packet["candidate"])
            finally:
                del b.formal_write
            m = b.meta()
        record = _merged(b, m, m["merged"])
        return b.adapter.artifacts.materialize(b, m, record)
    require(operation in ("deliver", "status") and m.get("merged"), "本稿未合入")
    edition = _merged(b, m, m["merged"])
    if operation == "status":
        return b.adapter.artifacts.status(b, m, edition)
    require(
        packet == dict(actor=_roles(b)["compiler"], receipt=m["merged"]), "交付人或合入回执不符"
    )
    result = b.adapter.artifacts.deliver(b, m, edition)
    require(relay.finish(b.home, m["event"]) is None, "单批不能生成后继")
    return result
