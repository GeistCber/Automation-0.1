"""Project one committed edition to a private directory. Never edit a baseline or overwrite."""

from hashlib import sha256
import os

from jobs.edition.preview import preview
from jobs.edition.preview_files import Evidence, parse, private_root
from kernel03.graph import digest, encode, require

BOOK = {
    "book": "book.json",
    "ledger": "ledger.json",
    "approval": "approval.json",
    "queue": "queue.json",
}
PRODUCTS = {"docx": "book.docx", "pdf": "book.pdf", "chapter_table": "chapters.tsv"}
FINAL = {
    "compile_record": "compile.json",
    "handover": "handover.json",
    "checkpoint": "checkpoint.json",
}


def edition(b, m, receipt, view):
    """Rebuild the exact target in memory for the merge transaction and its later audit."""
    base = Evidence(b.home / "base")
    src = b.seed["fixed"]["source"]
    state = base.document("checkpoint.json", src["checkpoint"])

    def read(key):
        return base.document(state["refs"][key], state["file_sha256"][key])

    book, ledger, queue = read("book"), read("ledger"), read("queue")
    batch = src["batch"]
    section = book["outline"][0]
    rows = section["paragraphs"]
    require(digest(rows) == src["prefix"] and len(rows) + 1 == batch["first"], "底稿进度变化")
    rows.extend(row["after"] for row in view["rows"])
    book["cursor"].update(last=src["units"][-1], next=src["next_anchor"])
    entry = dict(
        section_id=section["id"],
        result_section_sha256=digest(rows),
        fragment_sha256=view["attachment"],
        batch=batch,
        base=view["base"],
        cursor_sha256=digest(book["cursor"]),
        candidate=m["candidate"],
        event=m["event"],
    )
    records = ledger["accepted_tasks"]
    require(
        receipt not in records and not any(r.get("batch") == batch for r in records.values()),
        "底稿已有该批回执",
    )
    records[receipt] = entry
    approval = dict(
        decision="approve",
        merge_id=receipt,
        fragment_sha256=view["attachment"],
        candidate=m["candidate"],
        base=view["base"],
        target=digest(view),
        review=m["formal_review"],
        approver=src["authorization"][0]["roles"]["approver"],
    )
    for item in queue["tasks"]:
        if item["id"] == state["last_confirmed"]["task_id"]:
            item.update(book_json="edition/book.json", last_merge_id=receipt)
    return dict(book=book, ledger=ledger, queue=queue, approval=approval)


def _path(home, name):
    return home / name if name == "checkpoint.json" else home / "edition" / name


def _get(home, name):
    path = _path(home, name)
    return Evidence(home).read(path.relative_to(home).as_posix(), limit=32 << 20)


def _put(home, name, raw):
    """An interrupted write with unknown bytes always requires reconciliation."""
    require(0 < len(raw) <= 32 << 20, "成果为空或超限")
    path = _path(home, name)
    private_root(path.parent)
    try:
        path.lstat()
    except FileNotFoundError:
        with path.open("xb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
    saved = _get(home, name)
    require(saved == raw, "已有成果内容冲突，停止对账 " + name)
    return saved


def fresh(home):
    for path in (home / "edition", home / "checkpoint.json"):
        try:
            path.lstat()
        except FileNotFoundError:
            continue
        raise ValueError("目标已有文件或链接，禁止覆盖")


def _book(home, record):
    for key, name in BOOK.items():
        require(_get(home, name) == encode(record[key]).encode(), "合入文件变化 " + name)


def materialize(b, m, record):
    """Recover only missing projections of the committed manuscript under write authority."""
    with b.transaction() as current:
        require(current == m and not b.blocked(), "工作单状态变化")
        if not m.get("projected"):
            _unprojected(b, m)
            b.check_schedule(m)
            (b.home / "edition").mkdir(exist_ok=True)
            private_root(b.home / "edition")
            for key, name in BOOK.items():
                _put(b.home, name, encode(record[key]).encode())
            current["projected"] = digest(record)
            b.log("formal_projection", edition=digest(record))
        _book(b.home, record)
    return dict(
        receipt=m["merged"],
        book=digest(record["book"]),
        through=len(record["book"]["outline"][0]["paragraphs"]),
    )


def _unprojected(b, m):
    require(
        "products" not in m
        and "delivered" not in m
        and not b.sql.execute(
            "SELECT 1 FROM delivery WHERE kind IN ('formal_projection','product','formal_delivery')"
        ).fetchone(),
        "已有书稿或交付回执，须先对账",
    )


def _finals(b, m, edition, outputs):
    src = b.seed["fixed"]["source"]
    state = Evidence(b.home / "base").document("checkpoint.json", src["checkpoint"])
    pins = state["file_sha256"]
    record = dict(
        template="single-section/1",
        receipt=m["merged"],
        book_sha256=digest(edition["book"]),
        source_sha256=pins["source"],
        outputs={v: outputs[k] for k, v in PRODUCTS.items()},
    )
    book = edition["book"]
    formal = state["domain"]["formal"]
    prior = formal.get("unresolved", [])
    candidate = Evidence(b.home).document(src["candidate"], m["answer"]["rows"][0]["sha256"])
    pending = list(dict.fromkeys(prior + candidate["issues"]))
    rows = book["outline"][0]["paragraphs"]
    formal.update(
        paragraph_count=len(rows),
        paragraphs_sha256=digest(rows),
        cursor_sha256=digest(book["cursor"]),
        last_suffix=book["cursor"]["last"],
        next_heading=book["cursor"]["next"],
        unresolved=pending,
    )
    handover = dict(
        instance=state["instance_id"],
        event=m["event"],
        batch=src["batch"],
        receipt=m["merged"],
        cursor=book["cursor"],
        unresolved=pending,
        notes=candidate["notes"],
        review=digest(m["formal_review"]),
        compile_sha256=digest(record),
        next_authorized=False,
    )
    state["last_confirmed"]["last_merge_id"] = m["merged"]
    state.update(
        revision=state["revision"] + 1,
        definition=b.seed["definition05"]["name"],
        definition_revision=str(b.seed["definition05"]["version"]),
        stop=dict(observed="single_batch_delivered"),
        last_attempt=dict(verify_before_replay=False, phase="delivered"),
        control=dict(mode="preview", authorization=None, active_claim=None),
    )
    state.pop("queue_observation", None)
    refs = state["refs"]
    for k in list(refs):
        refs[k] = "base/" + refs[k]
    for k, name in {
        **BOOK,
        **PRODUCTS,
        "compile_record": FINAL["compile_record"],
        "handover": FINAL["handover"],
    }.items():
        refs[k] = "edition/" + name
    pins.update({k: digest(v) for k, v in edition.items()})
    pins.update(outputs, compile_record=digest(record), handover=digest(handover))
    return dict(compile_record=record, handover=handover, checkpoint=state)


def _checked(b, m, edition):
    require(m.get("projected") == digest(edition), "须先按原回执恢复合入文件")
    projections = b.sql.execute("SELECT detail FROM delivery WHERE kind='formal_projection'")
    require(
        projections.fetchall() == [(encode(dict(edition=digest(edition))),)], "书稿回读回执不符"
    )
    _book(b.home, edition)
    hashes = m.get("products", {})
    expected = list(PRODUCTS) + list(FINAL)
    require(set(hashes) == set(expected[: len(hashes)]), "交付顺序冲突")
    receipts = b.sql.execute("SELECT detail FROM delivery WHERE kind='product' ORDER BY seq")
    require(
        [parse(row[0]) for row in receipts]
        == [dict(role=k, sha256=hashes[k], receipt=m["merged"]) for k in expected[: len(hashes)]],
        "交付回执缺失或冲突",
    )
    for k, name in {**PRODUCTS, **FINAL}.items():
        if k in hashes:
            raw = _get(b.home, name)
            require(sha256(raw).hexdigest() == hashes[k], "成品回读摘要不符 " + name)
            if k in PRODUCTS:
                b.adapter.template.verify(k, raw, edition["book"])
            else:
                finals = _finals(b, m, edition, {r: hashes[r] for r in PRODUCTS})
                require(raw == encode(finals[k]).encode(), "交付记录不符 " + name)
    return expected[len(hashes) :]


def verify(b, m, edition):
    """A scheduler receipt requires the same book, files, handover and preview readback."""
    require(
        not _checked(b, m, edition) and m.get("delivered") == digest(m["products"]),
        "成品或交接未回读通过，不能结束批次",
    )
    rows = b.sql.execute("SELECT detail FROM delivery WHERE kind='formal_delivery'").fetchall()
    require(
        rows == [(encode(dict(receipt=m["merged"], outputs=m["delivered"])),)], "交付验收回执不符"
    )
    _preview(b.home, edition)


def _preview(home, edition):
    report = preview(home)
    formal = report["tracks"]["formal"]
    require(
        report["next_check"]["action"] == "check_scope"
        and formal["delivery_gap"] == []
        and formal["approved_through"]
        == formal["delivered_through"]
        == len(edition["book"]["outline"][0]["paragraphs"])
        and formal["merge_id"] == edition["approval"]["merge_id"],
        "交接断点回读不符",
    )


def status(b, m, edition):
    """Return persisted business progress separately from broker closure."""
    if "projected" not in m:
        _unprojected(b, m)
        return dict(
            event=m["event"],
            receipt=m["merged"],
            merged=True,
            next_check="verify_manuscript_files",
            missing=["projection", *PRODUCTS, *FINAL],
            products={},
            batch_complete=False,
            project_complete=False,
        )
    missing = _checked(b, m, edition)
    if m.get("delivered"):
        verify(b, m, edition)
    return dict(
        event=m["event"],
        receipt=m["merged"],
        merged=True,
        missing=missing,
        products=m.get("products", {}),
        batch_complete=bool(m.get("delivered")),
        project_complete=False,
    )


def deliver(b, m, edition):
    """Commit one read-back receipt at a time. No path can call claim, approve or merge."""
    missing = _checked(b, m, edition)
    if not m.get("delivered"):
        for k in missing:
            with b.transaction() as current:
                require(not b.blocked() and current == m, "交付状态变化或已暂停")
                b.check_schedule(current)
                _book(b.home, edition)
                if k in PRODUCTS:
                    raw = b.adapter.template.render(k, edition["book"])
                    saved = _put(b.home, PRODUCTS[k], raw)
                    b.adapter.template.verify(k, saved, edition["book"])
                else:
                    files = _finals(b, m, edition, {r: m["products"][r] for r in PRODUCTS})
                    saved = _put(b.home, FINAL[k], encode(files[k]).encode())
                checksum = sha256(saved).hexdigest()
                current.setdefault("products", {})[k] = checksum
                b.log("product", role=k, sha256=checksum, receipt=m["merged"])
            m = b.meta()
        with b.transaction() as current:
            require(
                not b.blocked() and current == m and not _checked(b, m, edition), "交付状态变化"
            )
            b.check_schedule(current)
            _preview(b.home, edition)
            current["delivered"] = digest(current["products"])
            b.log("formal_delivery", receipt=m["merged"], outputs=current["delivered"])
        m = b.meta()
    return dict(status(b, m, edition), completed_now=missing)
