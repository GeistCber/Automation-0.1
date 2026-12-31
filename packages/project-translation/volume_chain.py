"""Reconstruct a volume from the frozen source and an unbroken chain of accepted editions."""

from contextlib import closing
import re
from types import SimpleNamespace

from jobs.edition.preview_files import Evidence, parse, private_root
from kernel03.graph import digest, encode, require, valid
from kernel03.runtime import Runtime
from pull05 import publication

NAME = "project-translation-volume"
VERSION = "1.5.0"


def exists(path):
    try:
        path.lstat()
    except FileNotFoundError:
        return False
    return True


def save(root, name, value):
    """Publish once. On restart, accept only the exact bytes previously requested."""
    raw = encode(value).encode()
    path = private_root(root) / name
    if not exists(path):
        with path.open("xb") as stream:
            stream.write(raw)
    require(Evidence(root).read(name) == raw, "已有记录冲突 " + name)


def directory(root, n):
    return root / f"batch-{n:04d}"


def issued(home, *, recover=False):
    """The scheduler and the external issue receipts must describe the same prefix."""
    root = Evidence(home.parent)
    with Evidence(home).database("scheduler05.sqlite3") as db:
        rows = db.execute("SELECT event,key FROM wake_events ORDER BY rowid").fetchall()
    require(len(rows) <= 3, "本批调度事件异常")
    names = {p.name for p in home.glob("native05-*.sqlite3")}
    require(names <= {f"native05-{e}.sqlite3" for e, _ in rows}, "存在未对账工作单")
    for i in range(3):
        name = f"{home.name}.event-{i + 1}.json"
        if i >= len(rows):
            require(not exists(home.parent / name), "调度事件丢失，禁止重复排队")
            continue
        event, key = rows[i]
        require(
            key == ("formal/root" if not i else "formal/" + rows[i - 1][0]),
            "调度顺序冲突",
        )
        record = dict(event=event, key=key, batch=digest(Evidence(home).document("batch.json")))
        if recover and i == len(rows) - 1 and not exists(home.parent / name):
            save(home.parent, name, record)
        root.read(name, digest(record))
    return [event for event, _ in rows]


def _project(root, pin, release):
    p = Evidence(root).document("project.json", pin)
    require(
        set(p)
        == {
            "instance",
            "title",
            "author",
            "chapters",
            "source",
            "glossary",
            "through",
            "limits",
            "release",
            "host",
            "thread",
            "roles",
        }
        and p["release"] == release
        and valid(p["instance"])
        and p["host"] in ("codex", "antigravity")
        and valid(p["thread"])
        and type(p["roles"]) is dict
        and set(p["roles"]) == {"reviewer", "approver", "writer", "compiler"}
        and all(valid(v) for v in p["roles"].values())
        and isinstance(p["glossary"], dict)
        and all(
            type(s) is str and s.strip()
            for s in (p["title"], p["author"], *p["glossary"], *p["glossary"].values())
        )
        and type(p["limits"]) is dict,
        "项目、方案、角色或绑定不完整",
    )
    return p


def _receipt(home, event, expected, adapter, batch):
    """Cross-check the read-only runtime, decisions, stop ledger and every delivered byte."""
    e = Evidence(home)
    require(re.fullmatch("[0-9a-f]{32}", event), "原事件标识无效")
    with e.database("definitions05.sqlite3") as db:
        frozen = db.execute(
            "SELECT hash,body FROM plans WHERE name=? AND version=?",
            (expected["name"], expected["version"]),
        ).fetchone()
        routes = db.execute("SELECT host,thread,workspace FROM routes").fetchall()
        require(
            frozen == (digest(expected), encode(expected))
            and routes
            == [(expected["allowed_hosts"][0], expected["scope"][0]["thread"], str(home))],
            "原冻结计划或本机绑定缺失、冲突",
        )
    name = f"native05-{event}.sqlite3"
    with e.database(name), closing(Runtime(e.path(name), readonly=True)) as rt:
        rt.audit()
        m, state, seed = publication.inspect_order(rt, event)
        source = seed["fixed"]["source"]
        require(
            m.get("merged") and m.get("delivered") and m.get("projected"),
            "本批尚未完成合入和全部交付，须按原事件补缺",
        )
        receipt = m["merged"]
        candidate = digest(m["answer"])
        facts = state["facts"]
        require(
            seed["definition05"] == expected
            and seed["package05"]["digest"] == adapter.pin
            and source["selection"] == batch["selection"]
            and source["volume"] == batch["volume"]
            and source["sequence"] == batch["sequence"]
            and state["mode"] == m["phase"] == "closed"
            and facts["decision"] == "approve"
            and facts["actor"] == "operator"
            and facts["reviewed_hash"] == m["candidate"] == candidate
            and facts["answer"] == m["answer"]
            and m["formal_review"]["verdict"] == "pass"
            and m["formal_review"]["target"] == m["comparison"]
            and m["delivered"] == digest(m["products"])
            and rt.db.execute("SELECT COUNT(*) FROM delivery WHERE kind='merged'").fetchone()
            == (1,),
            "缺少原审批、原事件或唯一合入",
        )
        audit = SimpleNamespace(home=home, seed=seed, sql=rt.db, adapter=adapter)
        output = adapter.review
        view = output._compare(audit, m)
        output._check_report(audit, view, m["formal_review"])
        require(digest(view) == m["comparison"], "审校预览与本批不符")
        output._one(audit, "compared", dict(target=m["comparison"], blockers=[]))
        output._one(audit, "formal_review", m["formal_review"])
        output._one(audit, "decision", dict(choice="approve", candidate=candidate))
        output._one(audit, "merged", dict(candidate=candidate, receipt=receipt))
        output._one(audit, "native_receipt_verified", dict(turn=m["turn"], candidate=candidate))
        output._one(audit, "verified", dict(candidate=candidate))
        output._one(
            audit,
            "formal_merge",
            dict(
                receipt=receipt,
                edition=m["projected"],
                writer=expected["scope"][0]["roles"]["writer"],
            ),
        )
        rebuilt = adapter.artifacts.edition(audit, m, receipt, view)
        adapter.artifacts.verify(audit, m, rebuilt)
    events = issued(home)
    require(events == [h["event"] for h in source["history"]] + [event], "事件链冲突")
    for old in source["history"]:
        prior = old["event"]
        path = f"native05-{prior}.sqlite3"
        with e.database(path), closing(Runtime(e.path(path), readonly=True)) as rt:
            rt.audit()
            previous, state_before, seed_before = publication.inspect_order(rt, prior)
            require(
                previous["phase"] == state_before["mode"] == "closed"
                and state_before["facts"]["decision"] == "reject"
                and previous["formal_review"] == old["review"]
                and previous["formal_review"]["verdict"] == "return"
                and previous["candidate"] == old["candidate"] == digest(previous["answer"])
                and previous["answer"]["rows"] == [old["attachment"]]
                and seed_before["definition05"] == expected
                and not previous.get("merged"),
                "退修链不完整",
            )
            prior_log = SimpleNamespace(sql=rt.db)
            output._one(prior_log, "formal_review", old["review"])
            output._one(prior_log, "decision", dict(choice="reject", candidate=old["candidate"]))
    with e.database("scheduler05.sqlite3") as q:
        wake = q.execute(
            "SELECT trigger,payload FROM wake_events WHERE event=?", (event,)
        ).fetchone()
        require(wake and wake[0] == "manual", "无原调度记录")
        envelope = parse(wake[1])
        data = envelope["data"]
        require(
            envelope["parent"] is None
            and envelope["scope"] == data["name"] == expected["name"]
            and data["host"] == m["host"] == expected["allowed_hosts"][0]
            and envelope["target"]
            == data["thread"]
            == m["thread"]
            == expected["scope"][0]["thread"]
            and data["plan"] == digest(expected)
            and data["package05"] == seed["package05"]
            and data["flow_hash"] == state["flow"]
            and not data["instruction"],
            "原调度对象或冻结版本不符",
        )
        decision, child, attempt, status = (
            q.execute(
                "SELECT request,child,attempt,state FROM decisions JOIN wake_events USING(event) "
                "WHERE event=?",
                (event,),
            ).fetchone()
            or (None,) * 4
        )
        require(
            decision
            and not child
            and status == "delivered"
            and parse(decision)["outcome"] == "accepted"
            and parse(decision)["evidence"] == receipt
            and parse(decision)["attempt"] == attempt == m["schedule_attempt"]
            and not q.execute("SELECT 1 FROM holds").fetchone()
            and q.execute("SELECT event FROM wake_events ORDER BY rowid").fetchall()
            == [(item,) for item in events],
            "交付调度尚未核清或暂停",
        )
    with e.database("stops05.sqlite3") as db:
        rows = db.execute(
            "SELECT a.event,a.candidate,r.receipt,r.body,f.body FROM accepted a "
            "JOIN results r USING(scope,event,candidate) "
            "JOIN formal_editions f USING(scope,receipt)"
        ).fetchall()
        require(
            len(rows) == 1
            and rows[0][:4] == (event, candidate, receipt, encode(m["answer"]))
            and not db.execute("SELECT 1 FROM holds").fetchone(),
            "合入回执不唯一或暂停",
        )
        edition = parse(rows[0][-1])
    require(edition == rebuilt and digest(edition) == m["projected"], "已合入的版本不一致")
    draft = e.document(source["candidate"], m["answer"]["rows"][0]["sha256"])
    for a in source["attachments"]:
        e.read(a["file"], a["sha256"])
    e.verify()
    return edition, draft, receipt, candidate, m["delivered"]


class Volume:
    def __init__(self, adapter, root, pin):
        self.adapter = adapter
        self.root = private_root(root)
        self.pin = pin
        p = self.project = _project(root, pin, adapter.pin)
        self.rows = adapter.source.units(p["source"], p["chapters"])
        require(
            type(p["through"]) is int and 0 < p["through"] <= len(self.rows),
            "须明确授权连续的原文章段范围",
        )
        self.book = dict(
            title=p["title"],
            author=p["author"],
            glossary=p["glossary"],
            instance=p["instance"],
            chapter_order=[c["id"] for c in p["chapters"]],
            outline=[dict(c, paragraphs=[]) for c in p["chapters"]],
            cursor=dict(section=self.rows[0]["section"], last="", next=self.rows[0]["anchor"]),
        )
        self.ledger = dict(accepted_tasks={})
        self.history = []
        self.offset = 0
        self.previous = ""
        self.block = None
        self.pending = []

    @property
    def home(self):
        return directory(self.root, len(self.history) + 1)

    def proposal(self):
        require(not self.block, "章界待复核或有未决疑点")
        p = self.project
        selected = self.adapter.source.select(self.rows, self.offset, p["through"], p["limits"])
        if not selected:
            return None
        start, last = selected[0], selected[-1]
        section = start["section"]
        offset = self.offset + len(selected)
        return dict(
            volume=self.pin,
            sequence=len(self.history) + 1,
            previous=self.previous,
            lineage=digest(self.history),
            selection=selected,
            section=section,
            first=start["number"],
            last=last["number"],
            next_anchor=self.rows[offset]["anchor"] if offset < len(self.rows) else "",
            batch=f"{section}.P{start['number']}-{last['number']}",
        )

    def materials(self, batch):
        p = self.project
        book = dict(self.book)
        chapter = batch["section"]
        book["outline"] = sorted(book["outline"], key=lambda c: c["id"] != chapter)
        queue = dict(tasks=[dict(id=p["instance"], last_merge_id=self.previous)])
        base = dict(book=book, ledger=self.ledger, queue=queue)
        checkpoint = dict(
            volume=self.pin,
            sequence=batch["sequence"],
            previous=self.previous,
            refs={k: k + ".json" for k in base},
            file_sha256={k: digest(v) for k, v in base.items()},
            last_confirmed=dict(task_id=p["instance"]),
        )
        base["checkpoint"] = checkpoint
        selection = batch["selection"]
        chosen = {(u["section"], u["number"]) for u in selection}
        require(
            len(selection) <= self.adapter.config["max_paragraphs"]
            and len({page for u in selection for page in u["pages"]})
            <= self.adapter.config["max_pages"],
            "选段超过包内段数或页数上限",
        )
        pages = []
        for page in p["source"]["pages"]:
            parts = [f for f in page["parts"] if (f["section"], f["number"]) in chosen]
            if parts:
                pages.append(dict(page, parts=parts))
        context = dict(
            instance=p["instance"],
            title=p["title"],
            author=p["author"],
            lineage=batch["lineage"],
            previous=self.previous,
            prior=[
                dict(anchor=u["anchor"], original=u["text"], translation=t)
                for u, t in zip(self.rows[: self.offset], self.texts(), strict=True)
            ][-3:],
            glossary=p["glossary"],
            chapter=book["outline"][0]["title"],
            unresolved=self.pending,
            pages=pages,
        )
        size = len(encode(context).encode())
        require(
            size <= self.adapter.config["reading_bytes"]
            and size + len(encode(batch).encode()) <= self.adapter.config["input_bytes"],
            "完整语境和原页超限",
        )
        spec = dict(
            batch=batch["batch"],
            sha256=digest(batch),
            checkpoint=digest(checkpoint),
            release=p["release"],
            thread=p["thread"],
            roles=p["roles"],
        )
        definition = dict(
            name=p["instance"],
            business=NAME,
            native=True,
            version=3,
            scope=[spec],
            allowed_hosts=[p["host"]],
            events=["manual"],
            terms=[],
            flow=None,
            reserve_percent=0,
            limits=dict(max_rows=1, max_request_bytes=24576, max_response_bytes=8192, max_claims=3),
        )
        return base, context, definition

    def texts(self):
        return [t for chapter in self.book["outline"] for t in chapter["paragraphs"]]

    def check_input(self, batch):
        base, context, definition = self.materials(batch)
        root = Evidence(self.root)
        root.read(self.home.name + ".reserved.json", digest(batch))
        root.read(self.home.name + ".ready.json", digest(definition))
        e = Evidence(self.home)
        e.read("batch.json", digest(batch))
        e.read("context.json", digest(context))
        for key, doc in base.items():
            e.read(f"base/{key}.json", digest(doc))
        return definition

    def accept(self, batch, event):
        definition = self.check_input(batch)
        edition, draft, receipt, candidate, products = _receipt(
            self.home, event, definition, self.adapter, batch
        )
        book = edition["book"]
        ledger = edition["ledger"]
        offset = self.offset + len(batch["selection"])
        entry = ledger["accepted_tasks"][receipt]
        expected = parse(encode(self.book))
        chapter = expected["outline"][expected["chapter_order"].index(batch["section"])]
        require(len(chapter["paragraphs"]) + 1 == batch["first"], "起点错位")
        chapter["paragraphs"].extend(draft["paragraphs"])
        expected["cursor"].update(
            section=batch["section"],
            last=self.rows[offset - 1]["anchor"],
            next=batch["next_anchor"],
        )
        require(
            receipt not in self.ledger["accepted_tasks"]
            and ledger["accepted_tasks"] == {**self.ledger["accepted_tasks"], receipt: entry}
            and entry["selection"] == digest(batch["selection"])
            and entry["candidate"] == edition["approval"]["candidate"] == candidate
            and entry["event"] == event
            and entry["sequence"] == batch["sequence"]
            and entry["volume"] == self.pin
            and entry["result_section_sha256"] == digest(chapter["paragraphs"])
            and book == expected
            and len(chapter["paragraphs"]) == batch["last"],
            "合入范围、候选、章界或累计版本冲突",
        )
        certificate = dict(
            volume=self.pin,
            sequence=batch["sequence"],
            batch=digest(batch),
            event=event,
            candidate=candidate,
            receipt=receipt,
            products=products,
            book=digest(book),
        )
        self.history.append(certificate)
        self.book, self.ledger = book, ledger
        self.offset = offset
        self.previous = receipt
        self.pending.extend(draft["issues"])
        if offset == len(self.rows) or self.rows[offset]["section"] != chapter["id"]:
            self.block = dict(
                volume=self.pin,
                section=chapter["id"],
                cursor=book["cursor"],
                approved=digest(self.history),
                issues=self.pending,
                through=offset,
            )
        return certificate

    def boundary(self, packet):
        require(
            self.block
            and set(packet) == {"target", "actor", "evidence", "resolutions"}
            and packet["target"] == digest(self.block)
            and packet["actor"] == self.project["roles"]["reviewer"]
            and type(packet["evidence"]) is str
            and packet["evidence"].strip()
            and type(packet["resolutions"]) is list
            and len(packet["resolutions"]) == len(self.pending)
            and all(type(s) is str and s.strip() for s in packet["resolutions"]),
            "须核对本章覆盖、下一原文锚和每个疑点",
        )
        self.history[-1]["boundary"] = digest(packet)
        self.block = None
        self.pending = []

    def replay(self, before=None):
        """Never discover work by a maximum number or move past an unsealed batch."""
        while before is None or len(self.history) + 1 < before:
            home = self.home
            seal = self.root / (home.name + ".accepted.json")
            if not exists(seal):
                break
            saved = Evidence(self.root).document(seal.name)
            batch = self.proposal()
            require(batch and self.accept(batch, saved["event"]) == saved, "接续回执不符")
            if self.block:
                name = home.name + ".boundary.json"
                if not exists(self.root / name):
                    break
                self.boundary(Evidence(self.root).document(name))
        require(before is None or len(self.history) + 1 == before, "前批尚未完整交付")
        return self

    def view(self):
        result = dict(
            volume=self.pin,
            through=self.offset,
            batches=len(self.history),
            last=self.previous,
            cursor=self.book["cursor"],
            project_complete=False,
        )
        if self.block:
            return dict(result, action="boundary", target=digest(self.block), check=self.block)
        batch = self.proposal()
        if not batch:
            return dict(result, action="end")
        self.materials(batch)
        if exists(self.root / (self.home.name + ".reserved.json")):
            self.check_input(batch)
            events = issued(self.home)
            if events:
                return dict(
                    result,
                    action="reconcile",
                    event=events[-1],
                    target=digest(batch),
                    sequence=batch["sequence"],
                )
        else:
            require(not exists(self.home), "已有未知工作区，须先对账")
        return dict(result, action="batch", proposal=batch, target=digest(batch))
