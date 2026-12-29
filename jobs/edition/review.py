"""Read the approved predecessor and keep human issue decisions out of model inputs."""

from contextlib import closing
import json
import sqlite3

from jobs.edition import memory
from kernel03.graph import digest, require
from kernel03.runtime import Runtime
from pull05.broker import dbpath


def _decisions(db, event, candidate):
    """Only explicit decisions about this exact review count as resolutions."""
    decisions = {}
    for at, raw in db.execute(
        "SELECT at,detail FROM delivery WHERE kind='issue_resolved' ORDER BY seq"
    ):
        record = json.loads(raw)
        require(
            record["event"] == event
            and record["candidate"] == candidate
            and record["actor"] == "operator"
            and record["evidence"].strip()
            and record["issue"] not in decisions,
            "疑点处理记录与复核候选不一致",
        )
        decisions[record["issue"]] = {**record, "at": at}
    return decisions


def _previous(b, parent):
    """Never infer the predecessor from the last cursor, newest candidate or nearby file."""
    event, candidate, receipt = (parent[k] for k in ("event", "candidate", "receipt"))
    with closing(Runtime(dbpath(b.home, event), readonly=True)) as rt:
        rt.audit()
        state = rt.state()
        seed, facts = rt.inputs(state), state["facts"]
        answer = facts["answer"]
        require(
            state["mode"] == "closed"
            and seed["base"]["instance"] == b.seed["base"]["instance"]
            and seed["definition05"] == b.seed["definition05"]
            and facts["actor"] == "operator"
            and facts["decision"] == "approve"
            and facts["reviewed_hash"] == digest(answer) == candidate
            and digest([seed["scope05"], event, candidate, state["rev"]]) == receipt
            and answer["batch"] == parent["batch"]
            and answer["rows"][-1]["translation"] == parent["last_paragraph"],
            "上批批准依据不符",
        )
        stored = b.sql.execute(
            "SELECT body FROM stops.results WHERE event=? AND candidate=? AND receipt=?",
            (event, candidate, receipt),
        ).fetchone()
        require(stored and json.loads(stored[0]) == answer, "上批合入回执不符")
        memory.check_written(b, dict(event=event, candidate=candidate, answer=answer), receipt)
        return seed, answer, _decisions(rt.db, event, candidate)


def _paragraphs(seed, answer, compared):
    source = {r["paragraph"]: r for r in seed["fixed"]["source"]["rows"]}
    for row in answer["rows"]:
        n = row["paragraph"]
        evidence = compared.get(n, {})
        flags = evidence.get("issue", {})
        warnings = []
        # An observation, never a verdict. Only the comparison's body parser
        # distinguishes a number in the text from one mentioned in a footnote.
        if flags.get("candidate_number_5") and flags.get("flagged"):
            warnings.append("正文出现第五条的写法，同时列有疑点。请复核编号依据和措辞。")
        yield {
            **row,
            "source_latin": source[n]["latin"],
            "pdf_lines": source[n]["pdf_lines"],
            "apparatus": source[n].get("apparatus", []),
            "flags": flags,
            "markers": evidence.get("markers"),
            "terms": evidence.get("terms"),
            "warnings": warnings,
        }


def _issues(rows, origin, event, candidate, batch, receipt=None):
    for row in rows:
        if row["issue"].strip():
            yield dict(
                origin=origin,
                event=event,
                candidate=candidate,
                batch=batch,
                receipt=receipt,
                paragraph=row["paragraph"],
                text=row["issue"],
                source_latin=row["source_latin"],
                translation=row["translation"],
                note=row["note"],
            )


def _report(b, m):
    seed = b.seed
    parent = seed.get("predecessor")
    history = seed["fixed"]["handoff"]["view"]["quote_history"]["review"]
    issues = [
        dict(
            origin="history",
            candidate=history["effect_id"],
            batch=history["batch_id"],
            line=item["line"],
            text=item["note"],
        )
        for item in seed["issues"]
    ]
    decisions = {}
    predecessor_status = "none"
    warnings = []
    if parent:
        try:
            prior, answer, prior_decisions = _previous(b, parent)
            prior_rows = list(_paragraphs(prior, answer, {}))
            issues.extend(
                _issues(
                    prior_rows,
                    "predecessor",
                    parent["event"],
                    parent["candidate"],
                    parent["batch"],
                    parent["receipt"],
                )
            )
            decisions = prior_decisions
            predecessor_status = "verified"
        except (OSError, ValueError, KeyError, TypeError, sqlite3.Error):
            predecessor_status = "unverified"
            warnings.append("上批批准记录、回执或已合入译段无法核对。不能据此认定上批没有疑点。")

    comparison_status = "pending"
    compared = {}
    if m.get("comparison"):
        try:
            result = memory.gate(b, m)
            compared = {row["paragraph"]: row for row in result["rows"]}
            comparison_status = "verified"
        except (OSError, ValueError, KeyError, TypeError, sqlite3.Error):
            comparison_status = "unverified"
            warnings.append("无法复现原对照记录。请核对参考副本，当前不展示未经确认的对照标记。")

    rows = []
    if m.get("answer"):
        rows = list(_paragraphs(seed, m["answer"], compared))
        issues.extend(_issues(rows, "current", m["event"], m["candidate"], m["answer"]["batch"]))
        current = _decisions(b.sql, m["event"], m["candidate"])
        require(decisions.keys().isdisjoint(current), "存在冲突的疑点处理记录")
        decisions.update(current)

    root = parent["event"] if parent else m["event"]
    for item in issues:
        # Origin changes from current to predecessor after merge. Identity does not.
        key = digest(
            [
                seed["base"]["instance"],
                root,
                item.get("event"),
                item["candidate"],
                item.get("line"),
                item.get("paragraph"),
                item["text"],
            ]
        )
        item.update(id=key, status="open")
        if key in decisions:
            item.update(status="resolved", resolution=decisions[key])
    return dict(
        issues=issues,
        rows=rows,
        warnings=warnings,
        predecessor_status=predecessor_status,
        comparison=m.get("comparison"),
        comparison_status=comparison_status,
    )


def supplement(b, m):
    return {"edition_review": _report(b, m)}


def resolve(b, token, issue, evidence):
    """Append one operator observation without approving, merging or altering the candidate."""
    require(isinstance(evidence, str) and 0 < len(evidence.strip()) <= 400, "需要明确处理依据")
    b.audit()
    with b.sql:
        b.sql.execute("BEGIN IMMEDIATE")
        m, state = b.meta(), b.rt.state()
        require(
            m["phase"] == "review"
            and state["mode"] == "running"
            and state["entry"] == token
            and token not in evidence
            and state["facts"]["proof"]["candidate"] == digest(m["answer"]) == m["candidate"],
            "复核令牌失效或候选已改变",
        )
        require(not b.blocked(), "工作单已暂停")
        b.check_schedule(m)
        view = _report(b, m)
        require(
            view["comparison_status"] == "verified" and view["predecessor_status"] != "unverified",
            "复核依据不完整，不可消除疑点",
        )
        target = next((item for item in view["issues"] if item["id"] == issue), None)
        require(target, "疑点不属于本次复核")
        record = dict(
            issue=issue,
            event=m["event"],
            candidate=m["candidate"],
            actor="operator",
            evidence=evidence.strip(),
        )
        if target["status"] == "resolved":
            previous = target["resolution"]
            require(all(previous[k] == v for k, v in record.items()), "疑点已处理，依据冲突")
            return {"status": "duplicate", **record}
        b.log("issue_resolved", **record)
        return {"status": "resolved", **record}
