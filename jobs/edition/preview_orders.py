"""Read the frozen project-translation queue and receipts, never the active package."""

from hashlib import sha256
import re
import sqlite3

from jobs.edition.preview_files import Evidence, parse
from kernel03.graph import digest, require, valid
from kernel03.runtime import Runtime
from pull05.correction import check as corrected_prompt
from pull05.plan import check_result, check_session


class _Order(Runtime):
    """Reuse journal validation on the existing immutable connection, without Runtime setup."""

    def __init__(self, db: sqlite3.Connection):
        self.db = db


def _one(db, query, key):
    row = db.execute(query, (key,)).fetchone()
    require(row, "对应记录缺失，须核对原单")
    return row[0]


def _materials(copy, identity, scope, folder):
    batch = copy.document(folder + "batch.json", scope["sha256"])
    require(
        all(type(batch[k]) is int for k in ("first", "last"))
        and 0 < batch["first"] <= batch["last"]
        and f"{batch['section']}.P{batch['first']}-{batch['last']}" == scope["batch"],
        "批次清单与冻结段号不符",
    )
    for role, expected in identity.items():
        entry = batch["files"][role]
        require(entry["sha256"] == expected, f"工作单与项目的 {role} 不同")
    for role, entry in batch["files"].items():
        prefix = "" if role == "brief" else batch["root"] + "/"
        copy.read(folder + prefix + entry["path"], entry["sha256"])
    return batch


def _candidate(copy, source, meta, db, name):
    answer = meta["answer"]
    candidate = meta["candidate"]
    require(
        digest(answer) == candidate
        and answer["batch"] == source["batch"]["id"]
        and answer["attempt"] == meta.get("correction", {}).get("attempt", source["attempt"])
        and len(answer["rows"]) == 1,
        "原轮次、候选或摘要冲突",
    )
    stored = db.execute("SELECT detail FROM delivery WHERE kind='stored'").fetchall()
    require(len(stored) == 1 and parse(stored[0][0])["candidate"] == candidate, "收存回执冲突")
    row = answer["rows"][0]
    require(row["file"] == name, "候选位置冲突")
    raw = copy.read(row["file"], row["sha256"])
    doc = parse(raw)
    require(
        len(raw) == row["bytes"]
        and len(doc["paragraphs"]) == source["batch"]["last"] - source["batch"]["first"] + 1
        and [sha256(p.encode()).hexdigest() for p in doc["paragraphs"]] == row["segments"],
        "候选段落与收存回执冲突",
    )
    require(
        isinstance(doc["issues"], list) and all(isinstance(s, str) for s in doc["issues"]),
        "候选疑点格式不符",
    )
    return dict(sha256=candidate, attachment=row["file"], unresolved=doc["issues"])


def _decision(copy, seed, meta, state, result):
    facts, event = state["facts"], meta["event"]
    closed = meta["phase"] == "closed"
    require(closed == (state["mode"] == "closed"), "工作单终态与运行记录冲突")
    with copy.database("stops05.sqlite3") as stops:
        if meta["phase"] == "paused":
            reason = _one(stops, "SELECT reason FROM holds WHERE event=?", event)
            require(state["mode"] == "paused" and reason == meta["stop"]["reason"], "暂停证据冲突")
            result["stop"] = reason
        if not closed:
            require("merged" not in meta and not facts.get("decision"), "未结案单出现决定或合入")
            if "candidate" in meta:
                require(
                    not stops.execute("SELECT 1 FROM results WHERE event=?", (event,)).fetchone()
                    and not stops.execute(
                        "SELECT 1 FROM accepted WHERE event=?", (event,)
                    ).fetchone(),
                    "在审候选已有副本批准或合入记录",
                )
            return
        require(
            facts["actor"] == "operator"
            and facts["reviewed_hash"] == meta["candidate"]
            and facts["decision"] in ("approve", "reject"),
            "审批对象冲突",
        )
        result["decision"] = facts["decision"]
        scope = seed["scope05"]
        accepted = stops.execute(
            "SELECT scope,candidate FROM accepted WHERE event=?", (event,)
        ).fetchone()
        stored = stops.execute(
            "SELECT scope,candidate,receipt,body FROM results WHERE event=?", (event,)
        ).fetchone()
        if facts["decision"] == "approve":
            require(accepted == (scope, meta["candidate"]), "副本批准台账冲突")
        else:
            require(not accepted, "驳回稿出现批准台账")
        if stored or "merged" in meta:
            receipt = digest([scope, event, meta["candidate"], state["rev"]])
            require(
                accepted
                and stored
                and stored[:2] == accepted
                and stored[2] == receipt == meta.get("merged")
                and parse(stored[3]) == meta["answer"],
                "副本合入回执冲突",
            )
            result["copy_receipt"] = receipt


def _order(copy, db, result, data, target, attempt, plan, folder):
    event = result["event"]
    rt = _Order(db)
    rt.audit()
    state = rt.state()
    seed = rt.inputs(state)
    flow = rt.graph(state)
    meta = parse(_one(db, "SELECT body FROM binding WHERE one=?", 1))
    source = seed["fixed"]["source"]
    require(
        meta["event"] == event
        and meta["thread"] == target
        and meta["host"] == data["host"]
        and meta["schedule_attempt"] == attempt
        and seed["definition05"] == plan
        and seed["package05"] == data["package05"]
        and digest(flow) == result["workflow"]["sha256"]
        and source["manifest"] == result["scope"]["sha256"]
        and source["batch"]["id"] == result["scope"]["batch"]
        and (seed.get("predecessor") or {}).get("event") == result["parent"],
        "工作单与调度事件、冻结流程或授权不符",
    )
    with copy.database("inbox05.sqlite3") as inbox:
        mail = inbox.execute(
            "SELECT payload,state FROM wake_events WHERE event=?", (event,)
        ).fetchone()
        require(mail and parse(mail[0]) == data, "收件箱与原事件不符")
        # The local inbox reserves a ticket. The scheduler acknowledges the mailbox write.
        if result["queue"] == "delivered":
            expected = dict(event=event, attempt=attempt, generation=1, status="mailbox")
            notices = db.execute("SELECT detail FROM delivery WHERE kind='notification'")
            first = [d for (raw,) in notices if (d := parse(raw))["generation"] == 1]
            require(mail[1] != "pending" and first == [expected], "首轮收件回执冲突")
    require(
        meta["phase"]
        in {
            "ready",
            "claiming",
            "claimed",
            "confirmed",
            "submitted",
            "checking",
            "review",
            "closed",
            "paused",
        }
        and (state["mode"] == "paused") == (meta["phase"] == "paused"),
        "工作单阶段或暂停状态冲突",
    )
    request = state["facts"]["request"]
    skill = request.get("skill")
    result.update(
        phase=meta["phase"],
        generation=meta["generation"],
        stage=state["stage"],
        prompt_sha256=sha256(request["prompt"].rsplit("\n", 1)[0].encode()).hexdigest(),
        work_sha256=digest(corrected_prompt(meta, request)),
        skill={k: skill[k] for k in ("id", "version", "sha256")} if skill else None,
        correction_recorded="correction" in meta,
        material_bytes=source["input_bytes"],
        reading_bytes=source["reading_bytes"],
    )
    for entry in source["attachments"]:
        raw = copy.read(entry["file"], entry["sha256"])
        require(len(raw) == entry["bytes"], "阅读附件长度不一致")
    phase = meta["held"] if meta["phase"] == "paused" else meta["phase"]
    submitted = phase in ("submitted", "checking", "review", "closed")
    require(submitted == ("answer" in meta) == ("candidate" in meta), "工作单阶段与候选不符")
    name = folder + "candidate.json"
    if plan["business"] == "project-translation-formal":
        history = source["history"]
        name = f"candidate-{len(history) + 1}.json"
        require(
            source["candidate"] == name
            and source["authorization"] == plan["scope"]
            and source["base"] == result["base"]
            and source["checkpoint"] == result["checkpoint"]
            and len(history) < 3,
            "正式单批修订依据不符",
        )
        result["draft"] = len(history) + 1
        result["previous"] = [item["event"] for item in history]
        if "formal_review" in meta:
            review = meta["formal_review"]
            saved = db.execute("SELECT detail FROM delivery WHERE kind='formal_review'").fetchall()
            require(
                len(saved) == 1
                and parse(saved[0][0]) == review
                and review["target"] == meta["comparison"],
                "审校记录冲突",
            )
            result["verdict"] = review["verdict"]
        if "merged" in meta:
            products = meta.get("products", {})
            for key, checksum in products.items():
                names = {
                    "docx": "edition/book.docx",
                    "pdf": "edition/book.pdf",
                    "chapter_table": "edition/chapters.tsv",
                    "compile_record": "edition/compile.json",
                    "handover": "edition/handover.json",
                    "checkpoint": "checkpoint.json",
                }
                copy.read(names[key], checksum)
            result["products"] = sorted(products)
            result["delivery_recorded"] = bool(meta.get("delivered"))
            if result["delivery_recorded"]:
                require(
                    len(products) == 6 and meta["delivered"] == digest(products), "交付回执冲突"
                )
    if submitted:
        result["candidate"] = _candidate(copy, source, meta, db, name)
    if phase in ("review", "closed"):
        require(state["facts"]["answer"] == meta["answer"], "送审稿与收存稿不符")
    _decision(copy, seed, meta, state, result)


def _inspect(copy, queue, plans, identity, row, info, result):
    event, status, attempt, _ = row
    data = info["data"]
    frozen = plans.execute(
        "SELECT body FROM plans WHERE name=? AND hash=?", (data["name"], data["plan"])
    ).fetchone()
    require(frozen, "原定义缺失，不能套用当前默认版")
    plan = parse(frozen[0])
    pin = data["package05"]
    require(
        digest(plan) == data["plan"]
        and plan["business"] == pin["id"]
        and plan["business"] in ("project-translation", "project-translation-formal")
        and plan["name"] == info["scope"] == data["name"]
        and data["host"] in plan["allowed_hosts"]
        and data["thread"] == info["target"],
        "计划、包或目标不符",
    )
    stage = data.get("stage", 0)
    steps = plan.get("sequence", [plan])
    require(
        type(stage) is int
        and 0 <= stage < len(steps)
        and (stage == 0) == (result["parent"] is None),
        "批次越界或前序不符",
    )
    step = steps[stage]
    if "sequence" in plan:
        check_session(plan, data, stage, info["target"])
    scope = step["scope"][0]
    if plan["business"] == "project-translation-formal":
        require(
            scope["release"] == pin["digest"]
            and pin["version"] == "1.4.0"
            and scope["thread"] == data["thread"]
            and plan.get("native") is True
            and plan["version"] == 2
            and plan["events"] == ["manual"]
            and plan["flow"] is None
            and "sequence" not in plan,
            "正式单批计划与选版不符",
        )
        copy.read("base/checkpoint.json", scope["checkpoint"])
        result.update(base=identity["book"], checkpoint=scope["checkpoint"])
    require(valid(scope["batch"]), "无效批次")
    folder = "batches/" + scope["batch"] + "/" if "sequence" in plan else ""
    graph = plan["flow"]
    if graph is None:
        graph = parse(_one(queue, "SELECT body FROM queued_flows WHERE event=?", result["root"]))
        require(digest(graph) == data["flow_hash"], "排队流程摘要冲突")
    hold = queue.execute("SELECT reason FROM holds WHERE scope=?", (plan["name"],)).fetchone()
    result.update(
        definition=dict(name=plan["name"], version=plan["version"], sha256=data["plan"]),
        workflow=dict(id=graph["id"], version=graph["version"], sha256=digest(graph)),
        package=dict(id=pin["id"], version=pin["version"], sha256=pin["digest"]),
        host=data["host"],
        scope=dict(batch=scope["batch"], sha256=scope["sha256"]),
        limits={
            k: plan["limits"][k]
            for k in ("max_rows", "max_request_bytes", "max_response_bytes", "max_claims")
        },
        events=plan["events"],
        reserve_percent=plan["reserve_percent"],
        hold=hold[0] if hold else None,
        phase="queued",
    )
    batch = _materials(copy, identity, scope, folder)
    result["range"] = {k: batch[k] for k in ("section", "first", "last", "pages")}
    result["questions"] = [
        dict(file=q["file"], line=q["line"], note=q["note"]) for q in batch["issues"]
    ]
    name = f"native05-{event}.sqlite3"
    if status == "pending":
        require(not attempt, "待派事件已有未决尝试")
        return
    require(status in ("uncertain", "delivered") and attempt, "缺少调度尝试")
    outcome = queue.execute(
        "SELECT outcome FROM wake_attempts WHERE event=? AND attempt=?", (event, attempt)
    ).fetchone()
    require(outcome == ("delivered" if status == "delivered" else None,), "调度尝试结果冲突")
    if status == "uncertain":
        result["phase"] = "unknown"
    with copy.database(name) as db:
        _order(copy, db, result, data, info["target"], attempt, plan, folder)


def inspect_orders(copy: Evidence, identity: dict, orders: list) -> None:
    """Read a dedicated work copy, matching by frozen digest, never by title or max batch."""
    by_id = {}
    with (
        copy.database("scheduler05.sqlite3") as queue,
        copy.database("definitions05.sqlite3") as plans,
    ):
        for row in queue.execute(
            "SELECT event,state,attempt,payload FROM wake_events ORDER BY rowid"
        ):
            event, status, _, raw = row
            require(re.fullmatch("[0-9a-f]{32}", event), "无效调度事件标识")
            info = parse(raw)
            data = info["data"]
            parent = info["parent"]
            result = dict(event=event, parent=parent, root=event, queue=status)
            orders.append(result)
            with copy.inspect(f"scheduler05.wake_events / native05-{event}"):
                if parent is not None:
                    prior, previous_attempt = by_id.get(parent, (None, None))
                    decision = queue.execute(
                        "SELECT request,child FROM decisions WHERE event=?", (parent,)
                    ).fetchone()
                    require(decision and decision[1] == event, "前序决定未指定本事件")
                    choice = parse(decision[0])
                    check_result(choice, data, previous_attempt)
                    require(
                        prior
                        and prior.get("copy_receipt")
                        and prior["copy_receipt"] == data["receipt"]
                        and prior["definition"]["sha256"] == data["plan"],
                        "缺少同计划前批副本合入回执",
                    )
                    result["root"] = prior["root"]
                _inspect(copy, queue, plans, identity, row, info, result)
                if "draft" in result:
                    require(
                        result["previous"] == list(by_id)
                        and all(
                            o.get("verdict") == "return" and o.get("decision") == "reject"
                            for o, _ in by_id.values()
                        ),
                        "修订顺序或退回依据不符",
                    )
                by_id[event] = result, row[2]
    require(orders, "缺少独立译校调度事件")
    expected = {f"native05-{o['event']}.sqlite3" for o in orders if o["queue"] != "pending"}
    require(
        {p.name for p in copy.root.glob("native05-*.sqlite3")} <= expected,
        "有未匹配的工作单文件",
    )
