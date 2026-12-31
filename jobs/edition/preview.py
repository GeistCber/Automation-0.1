"""Translation progress from an isolated checkpoint, manuscript and optional 0.5 work copy."""

import argparse
from hashlib import sha256
from pathlib import Path
import re

from config import TRANSLATION_DIR
from jobs.edition.preview_files import Evidence, parse
from jobs.edition.snapshot import canonical_digest as digest
from kernel03.graph import require


def _label(value) -> str:
    require(isinstance(value, str) and 0 < len(value) <= 240, "标识或说明无效")
    return value


def _labels(values) -> list[str]:
    require(isinstance(values, list), "需要说明清单")
    return [_label(value) for value in values]


def _section(book: dict, section: str) -> list:
    rows = [part["paragraphs"] for part in book["outline"] if part["id"] == section]
    require(len(rows) == 1 and isinstance(rows[0], list), "书稿章节缺失或不唯一")
    require(all(isinstance(p, str) and p.strip() for p in rows[0]), "正文段落缺失")
    return rows[0]


class Project:
    """Interpret pinned records without treating a recorded permission as a live grant."""

    def __init__(self, copy: Evidence, state: dict):
        self.copy = copy
        self.state = state
        self.refs = state["refs"]
        self.pins = state["file_sha256"]
        self.domain = state["domain"]
        self.formal = self.domain["formal"]
        self.section = _label(self.formal["section"])
        self.identity = {}
        self.tracks = {k: None for k in ("formal", "auxiliary", "deep_review")}

    def read(self, role: str) -> bytes:
        return self.copy.read(self.refs[role], self.pins[role])

    def document(self, role: str) -> dict:
        return parse(self.read(role))

    def metadata(self) -> dict:
        c = self.state["control"]
        require(c["mode"] == "preview", "仅接受预览断点")
        attempt = self.state["last_attempt"]
        require(type(attempt["verify_before_replay"]) is bool, "未决结果标记无效")
        revision = self.state["revision"]
        require(type(revision) is int and revision > 0, "断点版本无效")
        return dict(
            instance=_label(self.state["instance_id"]),
            work=_label(self.domain["work"]),
            volume=_label(self.domain.get("volume", self.domain["work"])),
            edition=_label(self.formal["edition"]),
            definition=_label(self.state["definition"]),
            definition_revision=_label(self.state["definition_revision"]),
            checkpoint_revision=revision,
            authorization="none" if c["authorization"] is None else "recorded_only",
            change_scope={
                "preview": "只读，无修改权限",
                "existing_orders": "原定义、版本、范围和授权保持冻结，纠正及审批另行授权",
                "new_root": "可另选方案、版本、材料、预算与绑定，须重新核定权限",
            },
            active_claim_recorded=c["active_claim"] is not None,
            stop=_label(self.state["stop"]["observed"]),
            verify_before_replay=(
                attempt["verify_before_replay"] or attempt.get("phase") == "uncertain"
            ),
        )

    def manuscript(self) -> dict:
        book, source = self.document("book"), self.document("source")
        require(
            book["source"] == self.formal.get("source_id", self.refs["source"]),
            "book.source 与底本引用冲突",
        )
        rows = _section(book, self.section)
        cursor = book["cursor"]
        f = self.formal
        require(
            cursor["section"] == self.section
            and type(f["paragraph_count"]) is int
            and len(rows) == f["paragraph_count"]
            and digest(rows) == f["paragraphs_sha256"],
            "book.outline 与断点章节、段数或正文摘要冲突",
        )
        require(digest(cursor) == f["cursor_sha256"], "book.cursor 与断点冲突")
        require(digest(book["glossary"]) == f["glossary_sha256"], "book.glossary 与断点冲突")
        page = str(cursor["pdf"])
        printed = str(cursor["printed"])
        require(
            page == str(f.get("physical_page", page))
            and printed == str(f.get("printed_page", printed)),
            "断点页码与游标冲突",
        )
        pages = [p for p in source["pages"] if str(p["pdf"]) == page]
        require(
            len(pages) == 1 and str(pages[0]["printed"]) == printed,
            "book.cursor 与底本原页映射冲突",
        )
        if "last_suffix" in f:
            require(cursor["last"].endswith(f["last_suffix"]), "原文末端锚点冲突")
        if "next_heading" in f:
            require(cursor["next"].startswith(f["next_heading"]), "原文下一锚点冲突")
        self.identity = {k: self.copy.files[self.refs[k]]["sha256"] for k in ("book", "source")}
        return dict(
            section=self.section,
            manuscript_through=len(rows),
            anchor=dict(
                pdf=page,
                printed=printed,
                last=digest(cursor["last"]) if cursor.get("last") else None,
                next=digest(cursor["next"]) if cursor.get("next") else None,
            ),
            glossary_entries=len(book["glossary"]),
            unresolved=_labels(f.get("unresolved", [])),
            approved_through=None,
            merged_through=None,
            delivered_through=None,
            delivery_gap=None,
        )

    def merged(self, formal: dict) -> None:
        ledger = self.document("ledger")["accepted_tasks"]
        key = _label(self.state["last_confirmed"]["last_merge_id"])
        entry = ledger[key]
        require(
            entry["section_id"] == self.section
            and entry["result_section_sha256"] == self.formal["paragraphs_sha256"],
            "book.outline 与 ledger.accepted_tasks 的章节或合入摘要冲突",
        )
        formal.update(merge_id=key, merged_through=formal["manuscript_through"])
        if "approval" in self.refs:
            approval = self.document("approval")
            require(
                approval["decision"] == "approve"
                and approval["merge_id"] == key
                and approval["fragment_sha256"] == entry["fragment_sha256"],
                "approval 与合入候选不一致",
            )
            formal["approved_through"] = formal["merged_through"]

    def delivery(self, formal: dict) -> None:
        record = self.document("compile_record")
        require(record["source_sha256"] == self.identity["source"], "编译底本摘要不符")
        through = formal["manuscript_through"]
        if record["book_sha256"] != self.identity["book"]:
            if "delivery_book" not in self.refs:
                self.copy.problem("compile_record.book_sha256", "缺少对应的已编译书稿", "unknown")
                return
            previous = self.read("delivery_book")
            require(sha256(previous).hexdigest() == record["book_sha256"], "已编译书稿摘要不符")
            saved = parse(previous)
            rows = _section(saved, self.section)
            require(
                saved["source"] == self.formal.get("source_id", self.refs["source"])
                and saved["cursor"]["section"] == self.section
                and rows == _section(self.document("book"), self.section)[: len(rows)],
                "已编译书稿与当前底本、章节或正文前缀冲突",
            )
            through = len(rows)
            require(through < formal["manuscript_through"], "同段数书稿已变，交付范围须重核")
        names = set()
        for role in ("docx", "pdf", "chapter_table"):
            name = self.refs[role]
            leaf = Path(name).name
            require(leaf not in names, "编译输出引用重复")
            names.add(leaf)
            require(self.pins[role] == record["outputs"][leaf], f"编译输出 {role} 摘要冲突")
            self.copy.read(name, self.pins[role], limit=128 << 20)
        self.read("handover")
        formal["delivered_through"] = through
        merged = formal["merged_through"]
        if merged is not None:
            formal["delivery_gap"] = [through + 1, merged] if through < merged else []

    def queue(self) -> dict:
        queue = self.document("queue")
        task = self.state["last_confirmed"]["task_id"]
        rows = [t for t in queue["tasks"] if t["id"] == task]
        require(len(rows) == 1 and rows[0]["book_json"] == self.refs["book"], "队列书稿冲突")
        row = rows[0]
        limits = queue["budget"]
        keys = ("max_sections_per_run", "max_source_pages_per_run")
        require(all(type(limits[k]) is int and limits[k] > 0 for k in keys), "队列预算无效")
        return dict(
            task=_label(task),
            status=_label(row["status"]),
            lease_recorded=bool(row.get("lease")),
            limits={k: limits[k] for k in keys},
        )

    def auxiliary(self) -> dict:
        aux = self.domain["auxiliary"]
        key = _label(aux["candidate_id"])
        name = Path(self.refs[key]).name
        self.read(key)
        require(name in self.read("aux_index").decode("utf-8-sig"), "分册索引与辅助稿冲突")
        lines = self.read("aux_pages").decode("utf-8-sig").splitlines()
        bounds = _labels(aux["candidate_pages"])
        require(len(bounds) == 2, "辅助页范围有误")
        edges = [re.fullmatch(r"([A-Za-z]*)([0-9]+)", v) for v in bounds]
        require(all(edges) and edges[0][1] == edges[1][1], "辅助页标不一致")
        first, last = (int(v[2]) for v in edges)
        require(0 <= last - first < 10000, "辅助页范围越界")
        hits = {line.split("\t")[0] for line in lines if "\t" in line and name + ":" in line}
        for page in range(first, last + 1):
            require(edges[0][1] + str(page) in hits, f"辅助页码表缺少第 {page} 页的批次引用")
        if "aux_total" in self.refs:
            total = self.read("aux_total").decode("utf-8-sig")
            require(Path(self.refs["aux_index"]).parent.name in total, "辅助总索引未命中分册")
        return dict(
            edition=_label(aux["edition"]),
            reported_through=_label(aux["volume_index_reported_through"]),
            candidate=key,
            pages=bounds,
            unresolved=_labels(aux.get("out_of_scope_notes", [])),
            evidence=[key, "aux_index", "aux_pages"],
            total_index_checked="aux_total" in self.refs,
        )

    def review(self) -> dict:
        review = self.domain["deep_review"]
        target = _label(review["target"])
        if not review["evidence_refs"]:
            self.copy.problem("domain.deep_review.evidence_refs", "缺少核校报告", "unknown")
            return dict(target=target, status="unknown", accepted_ranges=None)
        refs = _labels(review["evidence_refs"])
        for ref in refs:
            report = self.document(ref)
            for key in ("target", "accepted_ranges", "rule_versions", "unresolved"):
                require(report[key] == review[key], f"深度核校报告与断点 {key} 冲突")
            require(report["source_sha256"] == self.identity["source"], "深度核校底本冲突")
        return dict(
            target=target,
            status=_label(review["status"]),
            accepted_ranges=_labels(review["accepted_ranges"]),
            rule_versions=_labels(review["rule_versions"]),
            unresolved=_labels(review["unresolved"]),
            evidence=refs,
        )


def _advice(report: dict) -> tuple[str, str]:
    project = report["project"] or {}
    formal = report["tracks"]["formal"] or {}
    queue = report["queue"] or {}
    orders = report["orders"]
    if report["status"] == "conflict":
        return "reconcile_evidence", "证据冲突。按 issues 所列位置对账，停止推断。"
    if project.get("verify_before_replay") or any(o.get("queue") == "uncertain" for o in orders):
        return "reconcile_effects", "先核实上次尝试是否已有结果，禁止重发。"
    if any(o.get("phase") == "paused" or o.get("hold") for o in orders):
        return "respect_pause", "保留暂停状态及原候选，等待用户核定。"
    if any(i["source"] != "domain.deep_review.evidence_refs" for i in report["issues"]):
        return "inspect_evidence", "先核对缺失的记录，不据此推定进度或执行权限。"
    gap = formal.get("delivery_gap")
    if gap:
        return "check_delivery", f"先核第 {gap[0]}–{gap[1]} 段的交付证据，不重译、不重派。"
    if (
        project.get("active_claim_recorded")
        or queue.get("lease_recorded")
        or queue.get("status") == "in_progress"
    ):
        return "check_claim", "核对原领取状态及回执，不能重复领取。"
    if any(o.get("phase") == "review" for o in orders):
        return "review_candidate", "核对待审稿、疑点和原审批范围，等待人工决定。"
    if orders and orders[-1].get("delivery_recorded") is False:
        return "check_delivery", "已有单批合入回执，先核对缺失成品和交接，不重译、不重复合入。"
    if any(o.get("phase") != "closed" or not o.get("copy_receipt") for o in orders):
        return "check_order", "核对已有事件、原轮次和候选，不重复派发。"
    return "check_scope", "核对三线未决问题、交接和授权范围。预览不授予执行权。"


def _snapshot(project: Project, report: dict) -> None:
    copy = project.copy
    report["project"] = project.metadata()
    with copy.inspect("queue.tasks"):
        report["queue"] = project.queue()
    with copy.inspect("book / source / cursor"):
        project.tracks["formal"] = project.manuscript()
    formal = project.tracks["formal"]
    if formal is not None:
        with copy.inspect("ledger.accepted_tasks / approval"):
            project.merged(formal)
        with copy.inspect("compile_record / outputs / handover"):
            project.delivery(formal)
    with copy.inspect("domain.auxiliary / aux_index / aux_pages"):
        project.tracks["auxiliary"] = project.auxiliary()
    with copy.inspect("domain.deep_review"):
        project.tracks["deep_review"] = project.review()
    report["tracks"] = project.tracks


def preview(root: Path, *, historical: bool = False, home: Path | None = None) -> dict:
    """Return independent verified facts and a non-executable next check. Never resume."""
    copy = Evidence(root)
    report = dict(
        read_only=True,
        execution_authorized=False,
        editable=[],
        checkpoint="config/translation/checkpoint.json" if historical else "checkpoint.json",
        project=None,
        queue=None,
        tracks=dict(formal=None, auxiliary=None, deep_review=None),
        orders=[],
        work_copy_supplied=home is not None,
        sources={},
        evidence=copy.files,
        issues=copy.issues,
    )
    with copy.inspect("checkpoint"):
        if historical:
            state = parse((TRANSLATION_DIR / "checkpoint.json").read_bytes())
            pins = parse((TRANSLATION_DIR / "project-files.json").read_bytes())
            profile = parse((TRANSLATION_DIR / "translation.json").read_bytes())
            state["refs"]["aux_total"] = profile["instructions"]["auxiliary_index"]
            for role in ("aux_index", "aux_pages", "aux_total", "handover"):
                state["file_sha256"][role] = pins["snapshot_indexes"][state["refs"][role]]
        else:
            state = copy.document("checkpoint.json")
        observation = state.get("queue_observation", {})
        if "snapshot_queue_sha256" in observation:
            pins = state["file_sha256"]
            expected = observation["snapshot_queue_sha256"]
            require(pins.setdefault("queue", expected) == expected, "队列快照摘要冲突")
        project = Project(copy, state)
        _snapshot(project, report)
        report["sources"] = {
            role: path
            for role, path in project.refs.items()
            if isinstance(path, str) and path in copy.files
        }
        if home is not None and project.identity:
            from jobs.edition.preview_orders import inspect_orders

            work = Evidence(home)
            with work.inspect("scheduler05.sqlite3 / definitions05.sqlite3"):
                inspect_orders(work, project.identity, report["orders"])
            work.verify()
            report["work_evidence"] = work.files
            copy.issues.extend(work.issues)
    copy.verify()
    kinds = {issue["kind"] for issue in copy.issues}
    report["status"] = "conflict" if "conflict" in kinds else "incomplete" if kinds else "observed"
    action, reason = _advice(report)
    report["next_check"] = dict(action=action, reason=reason)
    return report


def main(argv: list[str]) -> dict:
    parser = argparse.ArgumentParser(
        prog="automation preview",
        description="只读核对隔离翻译项目，不执行任务。",
        allow_abbrev=False,
    )
    parser.add_argument("--project", required=True, type=Path, help="含 checkpoint.json 的隔离副本")
    parser.add_argument("--home", type=Path, help="可选，配套的静止 0.5 译校工作区副本")
    parser.add_argument("--historical", action="store_true", help="显式使用随程序提供的历史断点")
    args = parser.parse_args(argv)
    return preview(args.project, historical=args.historical, home=args.home)
