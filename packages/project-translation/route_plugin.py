"""A complete, pre-approved batch itinerary over the book package's existing gates."""

from contextlib import closing
from dataclasses import replace
from pathlib import Path
from uuid import UUID

from jobs.edition.preview_files import Evidence, parse
from kernel03.graph import digest, encode, load, require
from kernel03.runtime import Runtime
from pull05 import correction, publication, skills

NAME = "project-translation-route"
VERSION = "1.7.0"


def itinerary(volume):
    files = Evidence(volume.root)
    plan = files.document("route.json")
    files.read("route.json", digest(plan))
    p = volume.project
    require(
        set(plan) == {"version", "charter", "owner", "steps"}
        and type(plan["version"]) is int
        and plan["version"] == 1
        and plan["charter"] == digest(volume.charter)
        and plan["owner"] == volume.charter["roles"]["owner"]
        and type(plan["steps"]) is list
        and plan["steps"],
        "须由原项目负责人明确指定完整批次路线",
    )
    start = 0
    sessions = {}
    for step in plan["steps"]:
        rows = volume.adapter.source.select(volume.rows, start, p["through"], p["limits"])
        require(
            rows
            and type(step) is dict
            and set(step) == {"batch", "host", "thread"}
            and step["batch"] == f"{rows[0]['section']}.P{rows[0]['number']}-{rows[-1]['number']}"
            and step["host"] in ("codex", "antigravity")
            and isinstance(step["thread"], str)
            and str(UUID(step["thread"])) == step["thread"]
            and UUID(step["thread"]).int
            and sessions.setdefault(step["host"], step["thread"]) == step["thread"],
            "批次路线与原文范围或已有会话不符",
        )
        start += len(rows)
    first = plan["steps"][0]
    require(
        start == len(volume.rows)
        and len(set(sessions.values())) == len(sessions)
        and (first["host"], first["thread"]) == (p["host"], p["thread"]),
        "路线须完整且首端与原绑定一致，禁止隐式更换会话",
    )
    return plan


def handoff(seed, prior):
    if not prior:
        return
    frame = seed["fixed"]["handoff"]
    view = frame["view"]
    view.update(previous_executor=prior["host"], revision=prior["through"])
    view["receipts"] = [dict(batch_id=prior["batch"], effect_id=prior["receipt"])]
    view["batches"][0] = {"id": prior["batch"]}
    view["last_stop"] = {"reason": "accepted_delivery"}
    frame["expected"].update(
        previous_executor=prior["host"],
        revision=prior["through"],
        last_effect=prior["receipt"],
        last_batch=prior["batch"],
        stop_reason="accepted_delivery",
    )


def verify_recipient(home, event, batch, selection):
    """Re-read the frozen host evidence; no dependency on a currently connected host."""
    source = Evidence(home)
    name = f"native05-{event}.sqlite3"
    with source.database(name), closing(Runtime(source.path(name), readonly=True)) as rt:
        m, state, seed = publication.inspect_order(rt, event)
        fixed = seed["fixed"]
        link = m["native_link"]
        ack = m["ack"]
        step, previous = batch["destination"], batch["transfer"]

        def records(kind):
            return [
                parse(row[0])
                for row in rt.db.execute(
                    "SELECT detail FROM delivery WHERE kind=? ORDER BY rowid", (kind,)
                )
            ]

        claims, confirmations = records("claimed"), records("confirmed")
        require(
            all(link[k] == m[k] == step[k] for k in ("host", "thread"))
            and link["attempt"] == m["schedule_attempt"]
            and link["generation"] == m["generation"]
            and link["turn"] == m["turn"]
            and (step["host"] == "codex" or link.get("attempted"))
            and fixed["source"]["route"] == batch["route"]
            and claims
            and claims[-1]["host"] == step["host"]
            and confirmations
            and confirmations[-1]["ack"] == digest(ack)
            and confirmations[-1].get("skill") == m.get("skill")
            and fixed["source"]["transfer"] == previous
            and ack == fixed["handoff"]["expected"]
            and ack["next_batch"] == step["batch"],
            "非本批指定宿主、轮次或交接确认",
        )
        if previous:
            require(
                ack["previous_executor"] == previous["host"]
                and ack["last_effect"] == previous["receipt"]
                and ack["last_batch"] == previous["batch"]
                and ack["revision"] == previous["through"]
                and ack["stop_reason"] == "accepted_delivery",
                "前次有效交付与接收方确认不符",
            )
        request = state["facts"]["request"]
        require(request.get("skill") == selection, "原技能选择不符")
        if selection:
            skills.check_confirmation(seed, m, request, correction.check(m, request))
            require(
                records("skill_loaded") == [m["skill_receipt"]],
                "缺少本轮唯一 Skill 加载记录",
            )


def bundled_job(local):
    previous = local("book_plugin.py").bundled_job(local)
    chain = local("volume_chain.py")
    proof = local("final_evidence.py")
    option = local("skill_plugin.py")
    parent = type(previous.factory())

    class Routed(chain.Volume):
        def __init__(self, adapter, root, pin):
            super().__init__(adapter, root, pin)
            self.charter = proof.contract(self)
            self.route = itinerary(self)

        def replay(self, before=None):
            super().replay(before)
            if self.offset < len(self.rows) and not self.block:
                # prepare_batch binds this batch only. The on-disk project and
                # the completed book always retain the original root identity.
                step = self.route["steps"][len(self.history)]
                self.project = dict(self.project, host=step["host"], thread=step["thread"])
            return self

        def proposal(self):
            batch = super().proposal()
            if not batch:
                return None
            n = len(self.history)
            step = self.route["steps"][n]
            require(step["batch"] == batch["batch"], "批次与用户指定路线不一致")
            previous = None
            if n:
                last = self.history[-1]
                prior = self.route["steps"][n - 1]
                previous = dict(
                    batch=prior["batch"],
                    host=prior["host"],
                    through=self.offset,
                    event=last["event"],
                    receipt=last["receipt"],
                    products=last["products"],
                    book=last["book"],
                )
            return dict(
                batch,
                charter=digest(self.charter),
                route=digest(self.route),
                destination=step,
                transfer=previous,
            )

        def materials(self, batch):
            base, context, d = super().materials(batch)
            step = self.route["steps"][batch["sequence"] - 1]
            d.update(business=NAME, version=5, allowed_hosts=[step["host"]])
            d["scope"][0]["thread"] = step["thread"]
            context.update(approved_memory=proof.approved_memory(self), transfer=batch["transfer"])
            size = len(encode(context).encode())
            require(
                size <= self.adapter.config["reading_bytes"]
                and size + len(encode(batch).encode()) <= self.adapter.config["input_bytes"],
                "完整交接与记忆超限",
            )
            return base, context, d

        def accept(self, batch, event):
            home = self.home
            certificate = super().accept(batch, event)
            for issued in chain.issued(home):
                verify_recipient(home, issued, batch, self.adapter.selection)
            return certificate

    class RoutedJob(parent):
        name = NAME

        def use_package(self, manifest):
            require(
                manifest["business"] == NAME and manifest["version"] == VERSION,
                "须选择明确指定宿主的独立新版本",
            )
            self.pin = digest(manifest)
            self.prompt = manifest["prompt"]
            self.selection = option._selection(manifest)
            if self.selection:
                option._stage(load(Path(__file__).parent / manifest["flow"]), self.selection)
                self.confirm_status = (
                    super().confirm_status + "仅按本轮 skill.text 核验授权版本，不查找同名项。"
                )

        def request(self, seed):
            request = super().request(seed)
            if self.selection:
                require(seed["package05"]["digest"] == self.selection["package"], "Skill 包不符")
                request["skill"] = self.selection
            return request

        def volume(self, root, pin):
            return Routed(self, root, pin)

        def contract(self, home, definition):
            result = super().contract(home, definition)
            batch = Evidence(home).document("batch.json", definition["scope"][0]["sha256"])
            return dict(result, transfer=batch["transfer"], route=batch["route"])

        def seed_for(self, home, definition, predecessor):
            seed = super().seed_for(home, definition, predecessor)
            handoff(seed, seed["fixed"]["source"]["transfer"])
            return seed

    def factory(*_):
        base = previous.factory()
        job = RoutedJob(base.files, base.materials, base.candidate, base.delivery)
        for key in (
            "source",
            "template",
            "artifacts",
            "review",
            "formats",
            "archive",
            "exists",
            "save",
        ):
            setattr(job, key, getattr(base, key))
        return job

    return replace(previous, factory=factory)
