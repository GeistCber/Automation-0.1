"""An opt-in pull05 job. One dedicated workspace, one frozen batch, up to three drafts."""

from contextlib import closing
from dataclasses import replace
import re

from jobs.edition.preview import preview
from jobs.edition.preview_files import Evidence, parse, private_root
from kernel03.graph import digest, encode, load, require, valid
from kernel03.runtime import Runtime
from pull05 import plan, publication, relay
from pull05.broker import dbpath
from pull05.scheduler import Scheduler

NAME = "project-translation-formal"
ROLES = {"reviewer", "approver", "writer", "compiler"}


def _scope(scope):
    require(type(scope) is list and len(scope) == 1, "仅允许一批")
    spec = scope[0]
    require(
        type(spec) is dict
        and set(spec) == {"batch", "sha256", "checkpoint", "release", "thread", "roles"}
        and valid(spec["batch"])
        and all(re.fullmatch("[0-9a-f]{64}", spec[k]) for k in ("sha256", "checkpoint", "release"))
        and valid(spec["thread"])
        and type(spec["roles"]) is dict
        and set(spec["roles"]) == ROLES
        and all(valid(v) for v in spec["roles"].values()),
        "须冻结批次、断点、正式包、会话和操作角色",
    )
    return spec


def _baseline(home, spec, task, blobs, io):
    """Check the approved prefix, including the previous delivery. No live queue access."""
    base = private_root(home) / "base"
    state = Evidence(base).document("checkpoint.json", spec["checkpoint"])
    report = preview(base)
    formal = report["tracks"]["formal"]
    require(
        report["next_check"]["action"] == "check_scope"
        and report["queue"]["status"] == "pending"
        and formal["section"] == task["section"]
        and formal["approved_through"]
        == formal["merged_through"]
        == formal["delivered_through"]
        == task["first"] - 1
        and all(state["file_sha256"][k] == task["files"][k]["sha256"] for k in ("book", "source")),
        "底稿、批准、合入、上次交付或占用未核清",
    )
    require(
        state["file_sha256"]["book"] == report["evidence"][state["refs"]["book"]]["sha256"]
        and Evidence(base).document("checkpoint.json", spec["checkpoint"]) == state,
        "读取时底稿断点变化",
    )
    book = io.parse(blobs["book"])
    cursor = book["cursor"]
    require(
        all(
            isinstance(book["glossary"][key], str) and book["glossary"][key].strip()
            for key in task["terms"]
        ),
        "指定术语须有明确译法",
    )
    page, end = task["pages"]
    require(page == end and len(book["outline"]) == 1, "仅支持单章、同页完整段落")
    pages = [p for p in io.parse(blobs["source"])["pages"] if p["pdf"] == page]
    require(len(pages) == 1, "原页不唯一")
    lines = pages[0]["wikitext"].splitlines()
    require(lines.count(cursor["next"]) == 1, "起点锚不唯一")
    start = lines.index(cursor["next"])
    stop = start + task["last"] - task["first"] + 1
    require(
        0 < start < stop < len(lines)
        and cursor["last"] == lines[start - 1]
        and lines.count(lines[stop]) == 1
        and all(t.strip() for t in lines[start - 1 : stop + 1]),
        "须有连续、完整的起止原文及下一锚",
    )
    return dict(
        base=state["file_sha256"]["book"],
        checkpoint=spec["checkpoint"],
        first_line=start + 1,
        units=lines[start:stop],
        next_anchor=lines[stop],
    )


def _prior(home, row, d, history):
    """Only a returned, audited draft with its original stop receipt permits a revision."""
    event = row["event"]
    with closing(Runtime(dbpath(home, event), readonly=True)) as rt:
        rt.audit()
        m, state, seed = publication.inspect_order(rt, event)
        review = m.get("formal_review", {})
        src = seed["fixed"]["source"]
        decision = row["decision"] or {}
        require(
            m["phase"] == state["mode"] == "closed"
            and row["state"] == "delivered"
            and decision.get("outcome") == "stop"
            and decision.get("evidence") == "rejected " + m["candidate"]
            and decision.get("attempt") == row["attempt"] == m["schedule_attempt"]
            and not row["child"]
            and not m.get("merged")
            and seed["definition05"] == d
            and src["history"] == history
            and seed["package05"] == row["payload"]["package05"]
            and state["facts"]["decision"] == "reject"
            and state["facts"]["actor"] == "operator"
            and state["facts"]["reviewed_hash"] == m["candidate"] == digest(m["answer"])
            and state["facts"]["answer"] == m["answer"]
            and review.get("verdict") == "return"
            and review["target"] == m["comparison"]
            and review["reviewer"] == d["scope"][0]["roles"]["reviewer"]
            and rt.db.execute("SELECT detail FROM delivery WHERE kind='decision'").fetchall()
            == [(encode(dict(choice="reject", candidate=m["candidate"])),)]
            and rt.db.execute("SELECT detail FROM delivery WHERE kind='formal_review'").fetchall()
            == [(encode(review),)],
            "须先核实退修决定和原稿，驳回或未决不得续写",
        )
        file = m["answer"]["rows"][0]
        raw = Evidence(home).read(file["file"], file["sha256"], limit=65536)
        require(file["file"] == src["candidate"] and len(raw) == file["bytes"], "退回稿不符")
        return dict(event=event, candidate=m["candidate"], review=review, attachment=file)


def _record(b, event):
    row = b.sql.execute(
        "SELECT w.key,w.trigger,w.payload,w.state,w.attempt,d.request,d.child "
        "FROM schedule.wake_events w LEFT JOIN schedule.decisions d USING(event) WHERE w.event=?",
        (event,),
    ).fetchone()
    require(row, "调度事件缺失")
    key, trigger, raw, state, attempt, decision, child = row
    envelope = parse(raw)
    return dict(
        event=event,
        key=key,
        trigger=trigger,
        payload=envelope["data"],
        scope=envelope["scope"],
        target=envelope["target"],
        parent=envelope["parent"],
        state=state,
        attempt=attempt,
        decision=parse(decision) if decision else None,
        child=child,
    )


def _lineage(home, d, *, previous=None, opening=False):
    spec = d["scope"][0]
    with Scheduler(home) as q:
        require(
            not q.db.execute("SELECT 1 FROM holds WHERE scope=?", (d["name"],)).fetchone(),
            "调度已暂停",
        )
        rows = [q.get(r[0]) for r in q.db.execute("SELECT event FROM wake_events ORDER BY rowid")]
    history = []
    key = "formal/root"
    for index, row in enumerate(rows):
        data = row["payload"]
        require(
            row["key"] == key
            and not row["hold"]
            and not row["parent"]
            and row["trigger"] == "manual"
            and row["scope"] == d["name"]
            and data["plan"] == digest(d)
            and data["package05"]["digest"] == spec["release"]
            and data["thread"] == row["target"] == spec["thread"]
            and data["host"] == d["allowed_hosts"][0]
            and not data["instruction"],
            "单批须使用专属副本、原目标和原计划，不得跳稿或在暂停时接续",
        )
        if (opening and index == len(rows) - 1) or (
            not opening
            and index == len(rows) - 1
            and previous == (history[-1]["event"] if history else None)
        ):
            require(not opening or row["state"] == "uncertain", "本稿不在投递中")
            return history, key
        history.append(_prior(home, row, d, history))
        key = "formal/" + row["event"]
    require(
        not opening and previous == (history[-1]["event"] if history else None),
        "须明确指定上一退修事件",
    )
    return history, key


def bundled_job(local):
    """A separate job identity adds a mandatory output interface without changing old jobs."""
    intake = local("intake.py").bundled_job(local)
    base = type(intake.factory())
    output = local("formal_review.py")
    artifacts = local("formal_delivery.py")
    template = local("formal_template.py")

    class Formal(base):
        name = NAME
        check_scope = staticmethod(_scope)

        def use_package(self, manifest):
            super().use_package(manifest)
            require(manifest["version"] == "1.4.0", "正式流程版本不符")
            self.pin = digest(manifest)

        def contract(self, home, definition):
            spec = _scope(definition["scope"])
            require(
                definition["business"] == NAME
                and definition.get("native") is True
                and definition["version"] == 2
                and definition["flow"] is None
                and definition["events"] == ["manual"]
                and len(definition["allowed_hosts"]) == 1
                and spec["release"] == self.pin,
                "仅接受明确选择正式包与流程的独立新根任务",
            )
            plan.check_target(
                home, dict(host=definition["allowed_hosts"][0], thread=spec["thread"])
            )
            task, blobs, _ = self.files.inputs(home, spec, self.config)
            return _baseline(home, spec, task, blobs, self.files)

        def enqueue(self, home, d, previous):
            """Reuse the same scheduler key on retry. Never lift a hold or wake a host."""
            self.contract(home, d)
            self._snapshot(home, d["scope"])
            history, key = _lineage(home, d, previous=previous)
            require(len(history) < 3, "已达单批修订上限")
            return relay.schedule(
                home, key, d["name"], d["allowed_hosts"][0], d["scope"][0]["thread"], "manual"
            )

        @staticmethod
        def authorized_scope(seed):
            return seed["fixed"]["source"]["authorization"]

        def seed_for(self, home, definition, predecessor):
            boundary = self.contract(home, definition)
            self.artifacts.fresh(home)
            history, _ = _lineage(home, definition, opening=True)
            require(len(history) < 3, "已达单批修订上限")
            seed = super().seed_for(home, definition, predecessor)
            src = seed["fixed"]["source"]
            src.update(
                **boundary,
                history=history,
                authorization=definition["scope"],
                candidate=f"candidate-{len(history) + 1}.json",
            )
            try:
                (home / src["candidate"]).lstat()
            except FileNotFoundError:
                pass
            else:
                raise ValueError("建单前已有同版候选")
            self._references(src)
            return seed

        def _references(self, source):
            for record in source["history"]:
                file = record["attachment"]
                source["reading_bytes"] += file["bytes"]
                source["attachments"].append({k: file[k] for k in ("file", "bytes", "sha256")})
            require(source["reading_bytes"] <= self.config["reading_bytes"], "退修附件超限")

        def bind(self, seed, flow):
            require(flow == load(self.flow_path), "正式工作流不符")
            return super().bind(seed, flow)

        def check_order(self, b, m):
            """Recheck archived votes, the frozen queue, active attempt and designated recipient."""
            d = b.seed["definition05"]
            src = b.seed["fixed"]["source"]
            history = []
            for item in src["history"]:
                row = _record(b, item["event"])
                require(
                    row["payload"]["plan"] == digest(d) and _prior(b.home, row, d, history) == item,
                    "退修历史与原决定不符",
                )
                history.append(item)
            row = _record(b, m["event"])
            data = row["payload"]
            require(
                row["key"] == ("formal/" + history[-1]["event"] if history else "formal/root")
                and row["parent"] is None
                and row["trigger"] == "manual"
                and row["scope"] == data["name"] == d["name"]
                and row["state"] == "delivered"
                and row["attempt"] == m["schedule_attempt"]
                and data["plan"] == digest(d)
                and data["package05"] == b.seed["package05"]
                and data["flow_hash"] == b.rt.state()["flow"]
                and row["target"] == data["thread"] == m["thread"] == d["scope"][0]["thread"]
                and data["host"] == m["host"] == d["allowed_hosts"][0]
                and not row["child"],
                "调度事件、原尝试或冻结目标冲突",
            )
            decision = row["decision"]
            if decision:
                require(
                    m.get("delivered")
                    and decision["outcome"] == "accepted"
                    and decision["evidence"] == m.get("merged")
                    and decision["attempt"] == row["attempt"],
                    "调度决定与交付回执冲突",
                )
            else:
                b.check_schedule(m)

        def check(self, home, seed):
            d = seed["definition05"]
            src = seed["fixed"]["source"]
            snap = self._snapshot(home, d["scope"])
            past = src["history"]
            for old in past:
                file = old["attachment"]
                Evidence(home).read(
                    file["file"], file["sha256"], limit=self.config["candidate_bytes"]
                )
            snap.update(
                **self.contract(home, d),
                history=past,
                authorization=d["scope"],
                attempt=src["attempt"],
                intake="native",
                candidate=f"candidate-{len(past) + 1}.json",
            )
            self._references(snap)
            require(snap == src, "冻结材料或修订记录已变")
            return home

        @staticmethod
        def confirm_next(checking):
            require(not checking, "不支持仅核验引文")
            return "仅向本次 candidate 路径提交译稿和逐段摘要，等待独立审校。"

        def receipt(self, home, source):
            name = source["candidate"]
            raw = self.files.read(home, name, self.config["candidate_bytes"])
            segments = self.candidate.inspect(raw, source, self.files)
            require(
                all(segments != old["attachment"]["segments"] for old in source["history"]),
                "不得换号重交退回的译文",
            )
            return dict(
                file=name, bytes=len(raw), sha256=self.files.fingerprint(raw), segments=segments
            )

    def factory(*_):
        prev = intake.factory()
        adapter = Formal(prev.files, prev.materials, prev.candidate, prev.delivery)
        adapter.artifacts = artifacts
        adapter.template = template
        return adapter

    return replace(intake, factory=factory, output=output)
