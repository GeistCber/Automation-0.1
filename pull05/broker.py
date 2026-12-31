"""Delivery ledger next to a 0.4 runtime. No control over a desktop model loop."""

from contextlib import closing, contextmanager
from pathlib import Path
import json
import re
import secrets
import time

from actions04.host import Host, ROOT
from jobs.registry import (
    adapter_for,
    output_for,
    safe_home,
    seed_from_copy,
    handoff_from_copy,
    check_copy,
)
from kernel03.graph import digest, encode, require, load
from kernel03.runtime import Runtime, uid
from pull05 import correction, material, packages, publication, skills
from pull05.delivery import UUID
from pull05.plan import sequence_pin


_RESERVED = object()


def policy() -> dict:
    """Reject policy changes that would allow a different delivery or approval model."""
    rules = load(ROOT.parent / "native05.json")
    require(
        rules["version"] == 1
        and rules["delivery"] == "pull"
        and rules["stop_at"] == "human"
        and rules["max_unconfirmed"] == 1
        and rules["allow_publish"] is False,
        "不支持的策略",
    )
    return rules


def business_adapter(name):
    return adapter_for(name, seed_from_copy, handoff_from_copy, check_copy)


def _effect(seed, state):
    pending = state.get("pending") or {}
    return seed["grants"].get(pending.get("action"))


def dbpath(home: Path, event: str) -> Path:
    """Derive a local database name only after validating the event and work directory."""
    require(
        isinstance(event, str) and len(event) == 32 and all(c in "0123456789abcdef" for c in event),
        "事件格式错误",
    )
    return safe_home(home) / ("native05-" + event + ".sqlite3")


def create(
    home,
    host,
    thread,
    *,
    instruction="",
    event=None,
    predecessor=None,
    business="translation",
    rules=None,
    definition=None,
    flow=None,
    migrate_attempt=None,
    schedule_attempt=None,
):
    """Bind a new task to its input snapshot, execution limits and designated session."""
    home = safe_home(home)
    adapter = business_adapter(business)
    if definition is not None:
        from pull05.plan import rules_for

        limits = rules_for(definition)
        require(
            (rules is None or encode(limits) == encode(rules))
            and (flow is None or flow == definition["flow"]),
            "策略或流程与冻结定义不符",
        )
        flow = definition["flow"]
    else:
        limits = policy() if rules is None else rules
    local = host == "local-count" and definition and definition.get("local_modes")
    require(
        host in limits["allowed_hosts"]
        and (local or host in ("codex", "antigravity"))
        and UUID.fullmatch(thread),
        "未授权的宿主或会话",
    )
    require(isinstance(instruction, str) and len(instruction) <= 180, "要求过长")
    if migrate_attempt is not None:
        require(
            isinstance(migrate_attempt, str)
            and re.fullmatch(r"[A-Za-z0-9_-]{1,64}", migrate_attempt),
            "迁移尝试标识无效",
        )
    event = event or uid()
    if schedule_attempt is not None:
        require(definition and re.fullmatch("[0-9a-f]{32}", schedule_attempt), "需要有效调度尝试")
    if definition and sequence_pin(definition):
        from pull05.relay import _predecessor
        from pull05.scheduler import Scheduler

        require(schedule_attempt and predecessor is None, "连续计划仅接受调度库内的前序")
        with Scheduler(home) as queue:
            row = queue.get(event)
            p = row["payload"]
            require(
                row["attempt"] == schedule_attempt
                and row["state"] == "uncertain"
                and not row["hold"]
                and (host, thread, instruction) == (p["host"], p["thread"], p["instruction"]),
                "连续计划未获本次投递授权",
            )
            predecessor = _predecessor(home, queue, row, definition)
    path = dbpath(home, event)

    def check_existing():
        with closing(Runtime(path, readonly=True)) as old:
            m, state, previous = publication.inspect_order(old, event)
            require(
                (m["host"], m["thread"], m["instruction"]) == (host, thread, instruction)
                and previous.get("predecessor") == predecessor
                and previous.get("business05", "translation") == business
                and previous.get("definition05") == definition
                and m.get("schedule_attempt") == schedule_attempt
                and (rules is None or previous["delivery05"] == rules)
                and (flow is None or digest(flow) == state["flow"])
                and (
                    migrate_attempt is None
                    or previous["fixed"]["source"]["attempt"] == migrate_attempt
                ),
                "重复事件内容冲突",
            )

    if path.exists():
        check_existing()
        return event
    if definition and definition.get("native"):
        require(schedule_attempt, "原生定义只能通过独立调度进入")
    pin = (
        packages.queued(home, event, schedule_attempt, adapter, limits)
        if schedule_attempt is not None
        else packages.bind(adapter, limits)
    )
    queued_default = schedule_attempt is not None and flow is None
    if queued_default:
        from pull05.queued_flow import resolve

        flow = resolve(home, event, schedule_attempt, definition, predecessor)
    seed = (
        adapter.seed_for(home, definition, predecessor)
        if hasattr(adapter, "seed_for")
        else adapter.seed(home)
    )
    if migrate_attempt is not None:
        seed["fixed"]["source"]["attempt"] = migrate_attempt
    if predecessor:
        seed["predecessor"] = predecessor
    # The original bilingual adapter includes the default flow in its stop scope.
    scope = adapter.scope(seed, digest(flow)) if queued_default else adapter.scope(seed)
    seed.update(delivery05=limits, business05=business, scope05=scope)
    if pin:
        seed["package05"] = pin
    if definition is not None:
        require(
            type(definition) is dict and definition.get("business") == business, "业务与定义不一致"
        )
        seed["definition05"] = definition
    material.scope(adapter, seed, host, instruction)
    flow = load(adapter.flow_path) if flow is None else flow
    bound = adapter.bind(seed, flow)
    with publication.build(path, event, check_existing) as db:
        db.initialize(bound, flow)
        db.control("resume")
        s = adapter.prepare(db)
        require(_effect(bound, s) == "model" and s["pending"]["status"] == "ready", "工作单未就绪")
        if pin:
            adapter.check_request(seed, s["facts"]["request"])
        material.confirmation(
            adapter,
            seed,
            dict(event=event, host=host, thread=thread, generation=1, instruction=instruction),
            s["facts"]["request"],
            {},
            False,
            preview=True,
        )
        db.db.executescript("""
          CREATE TABLE binding(one INTEGER PRIMARY KEY CHECK(one=1),body TEXT NOT NULL);
          CREATE TABLE delivery(seq INTEGER PRIMARY KEY,kind TEXT,at REAL,detail TEXT);
        """)
        meta = dict(
            event=event,
            host=host,
            thread=thread,
            instruction=instruction,
            phase="ready",
            claims=0,
            notify="pending",
            revision=s["rev"],
            generation=1,
            lease=None,
        )
        if schedule_attempt:
            meta["schedule_attempt"] = schedule_attempt
        with db.db:
            db.db.execute("BEGIN IMMEDIATE")
            db.db.execute("INSERT INTO binding VALUES(1,?)", (encode(meta),))
            db.db.execute(
                "INSERT INTO delivery(kind,at,detail) VALUES('ready',?,?)",
                (time.time(), encode({"instance": s["instance"], "flow": s["flow"]})),
            )
    return event


class Broker:
    def __init__(self, home, event):
        self.home = safe_home(home)
        self.rt = Runtime(dbpath(self.home, event))
        self.sql = self.rt.db
        try:
            _, _, self.seed = publication.inspect_order(self.rt, event)
        except BaseException:
            self.rt.close()
            raise
        self.rules = self.seed["delivery05"]
        self.business = self.seed.get("business05", "translation")
        self.adapter = business_adapter(self.business)
        self.output = output_for(self.business)
        # A retry key, thread or provider is not a new business assignment.
        self.scope = self.seed.get("scope05") or self.adapter.scope(
            self.seed, self.rt.state()["flow"]
        )
        guard = self.home / "stops05.sqlite3"
        require(
            guard.resolve() == guard and (not guard.exists() or guard.stat().st_nlink == 1),
            "停止库不是独立文件",
        )
        self.sql.execute("ATTACH DATABASE ? AS stops", (str(guard),))
        self.sql.execute(
            "CREATE TABLE IF NOT EXISTS stops.holds(scope TEXT,event TEXT PRIMARY KEY,reason TEXT)"
        )
        path = self.home / "scheduler05.sqlite3"
        self.scheduled = bool(
            self.meta().get("schedule_attempt") or (self.seed.get("definition05") and path.exists())
        )
        if self.scheduled:
            require(
                path.resolve(strict=True) == path and path.stat().st_nlink == 1,
                "调度库缺失或非独立文件",
            )
            self.sql.execute("ATTACH DATABASE ? AS schedule", (str(path),))

    def ensure_package(self):
        """Keep stop/status accessible even when an installed release is missing."""
        pin = self.seed.get("package05")
        if not pin and not getattr(self.adapter, "catalog", None):
            return
        try:
            packages.bind(self.adapter, self.rules, pin, legacy=True)
            self.adapter.check_request(self.seed, self.rt.state()["facts"]["request"])
        except packages.Unavailable as exc:
            if self.scheduled and not self.sql.in_transaction:
                from pull05.scheduler import Scheduler

                with Scheduler(self.home) as queue:
                    queue.hold(self.seed["definition05"]["name"], "wait", str(exc))
            raise

    def check_schedule(self, m, *, initial=None):
        """BEGIN IMMEDIATE holds the attached scheduler through notify/claim changes."""
        attempt = m.get("schedule_attempt")
        if not attempt:
            require("host_handoff" not in self.seed.get("definition05", {}), "缺少换端调度尝试")
            require(initial is None, "非调度单不能指定调度尝试")
            if self.scheduled:
                require(
                    not self.sql.execute(
                        "SELECT 1 FROM schedule.holds WHERE scope=?",
                        (self.seed["definition05"]["name"],),
                    ).fetchone(),
                    "调度已暂停",
                )
            return
        scope = self.seed["definition05"]["name"]
        row = self.sql.execute(
            """SELECT state,payload,trigger,target FROM schedule.slots
            JOIN schedule.wake_events USING(event)
            WHERE event=? AND scope=? AND attempt=? AND local=1
            AND NOT EXISTS (SELECT 1 FROM schedule.holds WHERE scope=?)""",
            (m["event"], scope, attempt, scope),
        ).fetchone()
        require(row and row[0] in ("uncertain", "delivered"), "调度已暂停、已结束或需对账")
        if "host_handoff" in self.seed["definition05"]:
            require(row[3] == m["thread"], "调度占用与换端会话不符")
        if sequence_pin(self.seed["definition05"]):
            self._check_session(m, json.loads(row[1]), row[2])
        if self.seed.get("predecessor") and self.seed["definition05"].get("sequence"):
            parent = self.seed["predecessor"]
            slot = self.sql.execute(
                "SELECT child,request FROM schedule.decisions WHERE event=?", (parent["event"],)
            ).fetchone()
            receipt = self.sql.execute(
                "SELECT candidate,receipt,body FROM stops.results WHERE event=?", (parent["event"],)
            ).fetchone()
            require(
                slot
                and slot[0] == m["event"]
                and json.loads(slot[1])["evidence"] == parent["receipt"]
                and receipt
                and receipt[0] == parent["candidate"] == digest(json.loads(receipt[2]))
                and receipt[1] == parent["receipt"],
                "前序决定、候选或合入回执不符",
            )
        if initial is not None:
            require(
                initial == attempt and row[0] == "uncertain" and m["generation"] == 1,
                "调度尝试不符",
            )
        else:
            require(row[0] == "delivered", "先通过 relay 完成调度投递和对账")

    def _check_session(self, m, envelope, trigger):
        """Validate the attached queue under the same lock as the lease or decision."""
        from pull05.plan import check_result, check_sender, check_session, check_target, stage_for

        d = self.seed["definition05"]
        parent = self.seed.get("predecessor")
        payload = envelope["data"]
        index = stage_for(d, parent)
        check_session(d, payload, index, m["thread"])
        if "host_handoff" in d:
            check_target(self.home, d["sequence"][index])
        require(
            envelope["target"] == m["thread"]
            and envelope["scope"] == d["name"]
            and envelope["parent"] == (parent or {}).get("event")
            and payload["host"] == m["host"]
            and payload["package05"] == self.seed["package05"]
            and trigger in d["events"]
            and (trigger == "result") == bool(parent),
            "工作单与冻结批次不符",
        )
        if parent:
            prior = self.sql.execute(
                """SELECT request,attempt,payload,trigger FROM schedule.decisions
                JOIN schedule.wake_events USING(event) WHERE event=? AND state='delivered'""",
                (parent["event"],),
            ).fetchone()
            require(prior, "前序决定缺失")
            check_result(json.loads(prior[0]), payload, prior[1])
            if "host_handoff" in d:
                check_sender(d, payload, json.loads(prior[2]), prior[3])
                require(parent["host"] == d["sequence"][index - 1]["host"], "交出端身份不符")

    def close(self):
        self.rt.close()

    def meta(self):
        return json.loads(self.sql.execute("SELECT body FROM binding WHERE one=1").fetchone()[0])

    def log(self, kind, **details):
        self.sql.execute(
            "INSERT INTO delivery(kind,at,detail) VALUES(?,?,?)",
            (kind, time.time(), encode(details)),
        )

    def blocked(self):
        return bool(
            self.sql.execute("SELECT 1 FROM stops.holds WHERE scope=?", (self.scope,)).fetchone()
        )

    @staticmethod
    def read_only(m):
        w = m.get("watch", {})
        return bool(
            m.get("read_only")
            or w.get("review_only")
            or w.get("agy_continuation")
            or m.get("transfer05", {}).get("read_only")
        )

    def _hold(self, m, reason, proof=None):
        """Revoke the externally visible capability and freeze the runtime atomically."""
        require(
            m["phase"] in ("ready", "claiming", "claimed", "confirmed", "submitted"),
            "不可停止当前阶段",
        )
        s = self.rt.state()
        require(s["mode"] == "running" and _effect(self.seed, s) == "model", "不是可撤销的模型动作")
        descriptor = {
            "stage": s["stage"],
            "reason": reason,
            "rev": s["rev"] + 1,
            "generation": m["generation"],
            "proof": proof or {},
        }
        m.update(
            held=m["phase"],
            phase="paused",
            lease=None,
            stop=descriptor,
            pending_before=s["pending"]["status"],
        )
        m.pop("submit_token", None)
        if "retired" in m:
            m["retired"] = dict.fromkeys(m["retired"])
        s["pending"]["status"] = "held"
        s.update(mode="paused", reason=reason, last_stop=descriptor)
        self.rt._append(s, "pause", descriptor)
        m["revision"] = s["rev"]
        self.sql.execute("INSERT INTO stops.holds VALUES(?,?,?)", (self.scope, m["event"], reason))
        from pull05.ownership import release

        release(self, m)
        self.log("revoked", reason=reason, generation=m["generation"])

    def interrupted_submission(self, m: dict, turn: str | None) -> bool:
        """Identify a previously applied stop, never a substitute for the tool receipt."""
        stop = m.get("stop", {})
        if not turn or m.get("held") != "submitted" or stop.get("generation") != m["generation"]:
            return False
        if stop.get("reason") == "native_interrupt":
            return stop["proof"].get("turn") == turn
        # A later manual pause replaces last_stop, but cannot undo the native stop.
        # Reuse the existing event-local log so already paused orders need no migration.
        if (
            stop.get("reason") != "manual_hold"
            or not sequence_pin(self.seed.get("definition05", {}))
            or m.get("native_link", {}).get("turn") != turn
            or m.get("watch", {}).get("turn") != turn
        ):
            return False
        evidence = self.stop_evidence()
        return evidence["generation"] == m["generation"] and any(
            s["applied"] and s["turn"] == turn for s in evidence["signals"]
        )

    def native_stop(self, thread, generation, proof):
        with self.transaction() as m:
            require(thread == m["thread"] and generation == m["generation"], "过期会话或代次")
            w = m.get("watch", {})
            require(
                (w.get("host"), w.get("thread"), w.get("generation"))
                == (m["host"], thread, generation),
                "停止观察未绑定本次领取",
            )
            valid = {
                "codex": {
                    ("codex.turn_aborted", "interrupted"),
                    ("codex.Interrupt", "interrupted"),
                },
                "antigravity": {("antigravity.Stop", "USER_CANCELED")},
            }
            require(
                (proof.get("source"), proof.get("reason")) in valid[m["host"]]
                and isinstance(proof.get("turn"), str)
                and proof["turn"].strip(),
                "没有明确中断信号",
            )
            if w.get("channel") == "hook":
                require(proof["source"] == "codex.Interrupt", "仅允许原生 Interrupt 回调")
            if (
                w.get("channel") == "bridge"
                and m["phase"] == "ready"
                and not w.get("turn")
                and proof["source"] == "codex.turn_aborted"
            ):
                from pull05.bridge import _bound
                from pull05.native_proof import interruption

                link, prompt = _bound(self, m)
                require(interruption(link, prompt) == proof["turn"], "领取前中断无法对应本轮通知")
                w["turn"] = link["turn"] = proof["turn"]
                self.log("interrupted_before_claim", turn=proof["turn"], generation=generation)
            if w.get("channel"):
                require(w.get("turn") == proof["turn"], "信号与领取轮次不符")
            if m["phase"] != "paused" and self.interrupted_submission(m, proof["turn"]):
                return (
                    False  # Already handled and explicitly resumed for receipt verification only.
                )
            if m["phase"] == "paused":
                prev = m.get("stop", {})
                if (
                    prev.get("generation") == generation
                    and prev.get("reason") == "native_interrupt"
                    and prev["proof"]["turn"] == proof["turn"]
                    and proof["source"] != prev["proof"]["source"]
                ):
                    # One diagnostic receipt per source, never another runtime transition.
                    seen = any(
                        json.loads(r[0])["generation"] == generation
                        for r in self.sql.execute(
                            "SELECT detail FROM delivery WHERE kind='stop_duplicate'"
                        )
                    )
                    if not seen:
                        self.log("stop_duplicate", generation=generation, **proof)
                return False
            require(m["notify"] != "pending" or m["phase"] != "ready", "尚未投递")
            self._hold(m, "native_interrupt", proof)
            self.log("native_stop", generation=generation, **proof)
            return True

    @contextmanager
    def transaction(self, *, check_package=False):
        if check_package:
            self.ensure_package()
        with self.sql:
            self.sql.execute("BEGIN IMMEDIATE")
            m = self.meta()
            yield m
            self.sql.execute("UPDATE binding SET body=? WHERE one=1", (encode(m),))

    def status(self) -> dict:
        """Return progress without the review token or the submitted answer."""
        m = self.meta()
        s = self.rt.state()
        return {
            **{
                k: m[k]
                for k in ("event", "phase", "notify", "host", "claims", "generation", "instruction")
            },
            "runtime_mode": s["mode"],
            "lease_active": bool(m["lease"])
            and not self.blocked()
            and m["phase"] in ("claiming", "claimed", "confirmed"),
            "blocked": self.blocked(),
            "stop": m.get("stop"),
            "stage": s["stage"],
            "revision": s["rev"],
            "batch": self.seed["base"]["batch"]["id"],
            "business": self.business,
            **({"skill": m.get("skill_receipt", m["skill"])} if "skill" in m else {}),
            **({"correction": m["correction"]} if "correction" in m else {}),
            **(
                {"submission_pending": m["submission_pending"]} if "submission_pending" in m else {}
            ),
            "events": [r[0] for r in self.sql.execute("SELECT kind FROM delivery ORDER BY seq")],
        }

    def progress_history(self, m):
        progress = list(m.get("transfer05", {}).get("progress", []))
        for (raw,) in self.sql.execute(
            "SELECT detail FROM delivery WHERE kind='review_progress' ORDER BY seq"
        ):
            row = json.loads(raw)
            progress.append({k: row[k] for k in ("generation", "line", "excerpts")})
        return progress

    def resume_info(self, m):
        if not m.get("stop"):
            return {}
        stop = m["stop"]
        progress = self.adapter.resume_info(self.seed, self.progress_history(m))
        return {
            "resume": {
                "last_stop": stop["reason"],
                "source": stop["proof"].get("source"),
                "generation": m["generation"],
                "batch": self.seed["base"]["batch"]["id"],
                "progress": progress,
            }
        }

    def check_budget(self, m):
        material.confirmation(
            self.adapter,
            self.seed,
            m,
            self.rt.state()["facts"]["request"],
            self.resume_info(m),
            self.read_only(m),
            preview=True,
        )

    def _over_budget(self, m, error):
        self._hold(m, "material_budget", {"required": error.required, "limit": error.limit})

    def notify(self, send, *, schedule_attempt=None) -> dict:
        """Commit an unknown outcome before external I/O so a crash cannot trigger a resend.

        The local mailbox participates in the transaction. An external reply can
        update notification state only while its generation is still current.
        """
        self.ensure_package()
        with self.transaction() as m:
            if self.blocked() or m["phase"] != "ready" or m["notify"] != "pending":
                return {"status": "suppressed"}
            self.check_schedule(m, initial=schedule_attempt)
            if self.seed.get("definition05"):
                self.check_budget(m)
                # An in-process delivery needs no out-of-transaction I/O.
                result = send(m["host"], m["thread"], m["event"])
                m["notify"] = result["status"]
                self.log("notifying", host=m["host"], generation=m["generation"])
                self.log(
                    "notification", generation=m["generation"], attempt=schedule_attempt, **result
                )
                return result
            m["notify"] = "unknown"
            self.log("notifying", host=m["host"], generation=m["generation"])
        result = send(m["host"], m["thread"], m["event"])
        with self.transaction() as after:
            if m["generation"] == after["generation"]:
                after["notify"] = result["status"]
                self.log("notification", **result)
        return result

    def _check_resume(self, m: dict, text: str) -> None:
        """A manual pause can precede the first reconciliation after a lost response."""
        require("submission_pending" not in m, "提交中断且领取已撤销，保留原单待对账")
        link = m.get("native_link", {})
        if link.get("unknown"):
            require(text.strip(), "原生执行结果未知，须先对账并说明恢复依据")
        reason = m.get("stop", {}).get("reason")
        if reason == "reconcile_cancel":
            require(text.strip(), "需核对无法唯一关联的取消信号，再说明恢复依据")
        if (
            sequence_pin(self.seed.get("definition05", {}))
            and reason == "manual_hold"
            and link
            and m["held"] in ("ready", "claimed", "confirmed")
            and not text.strip()
        ):
            # A lost notification or a finished turn is ambiguous even when the
            # supervisor did not run in time to persist native_result_unknown.
            from pull05.bridge import check_active

            try:
                check_active(self, m)
            except ValueError as exc:
                raise ValueError("原轮次状态不明，须先对账并说明恢复依据") from exc

    def control(self, op: str, *, text="", host=None, thread=None):
        """Apply an operator pause, correction or resume under the binding transaction."""
        denied = None
        if op in ("correct", "resume"):
            self.ensure_package()
        with self.transaction() as m:
            if op == "pause":
                require(
                    m["phase"] in ("ready", "claiming", "claimed", "confirmed", "submitted"),
                    "当前不可暂停",
                )
                if thread:
                    require(m["thread"] == thread and text.strip(), "停止证据与原窗不符")
                    self.log("window_stop_observed", thread=thread, observation=text[:120])
                self._hold(m, "manual_hold")
            elif op == "resume":
                require(m["phase"] == "paused", "仅明确暂停后可恢复")
                if self.seed.get("definition05", {}).get("native"):
                    self.check_schedule(m)
                    require(
                        not (host or thread) or (host, thread) == (m["host"], m["thread"]),
                        "原生队列恢复须保留已绑定的目标，不能改派",
                    )
                self._check_resume(m, text)
                if m.get("stop"):
                    s = self.rt.state()
                    require(
                        s["mode"] == "paused"
                        and s["pending"]["status"] == "held"
                        and s["last_stop"] == m["stop"],
                        "暂停凭据不匹配",
                    )
                    s["pending"]["status"] = m.pop("pending_before")
                    s.update(mode="running", reason="enabled")
                    self.rt._append(
                        s, "resume", {"generation": m["generation"], "reason": "operator"}
                    )
                    m["revision"] = s["rev"]
                    self.sql.execute(
                        "DELETE FROM stops.holds WHERE scope=? AND event=?",
                        (self.scope, m["event"]),
                    )
                if m["held"] == "submitted":
                    require(not host and not thread, "已有结果，只可验收")
                    m["phase"] = "submitted"
                else:
                    if m["held"] == "claiming":
                        require(text.strip(), "在途状态未知，须先对账并说明恢复依据")
                        state = self.rt.state()
                        require(
                            _effect(self.seed, state) == "model"
                            and state["pending"]["status"] in ("ready", "issued"),
                            "先对账，不得重发",
                        )
                        m["revision"] = state["rev"]
                    if host or thread:
                        require(
                            host in self.rules["allowed_hosts"] and UUID.fullmatch(thread or ""),
                            "重绑无效",
                        )
                        m.update(host=host, thread=thread)
                    m.update(phase="ready", generation=m["generation"] + 1, notify="pending")
                    if self.read_only(m):
                        m["read_only"] = True
                    m.pop("ack", None)
                    m.pop("skill", None)
                    m.pop("watch", None)
                    m.pop("native_link", None)
                    m.pop("status_probe", None)
                    m.pop("worker_mode", None)
                    if text:
                        require(len(text) <= 180, "恢复指令过长")
                        if text != m["instruction"]:
                            correction.revise(m, self.rt.state()["facts"]["request"], text)
                    self.check_budget(m)
            elif op == "correct":
                require("submission_pending" not in m, "须先核清原提交")
                require(
                    m["phase"] in ("claimed", "confirmed") and 0 < len(text) <= 180, "纠正不可用"
                )
                correction.revise(m, self.rt.state()["facts"]["request"], text)
                m["phase"] = "claimed"
                m.pop("skill", None)
                try:
                    self.check_budget(m)
                except material.MaterialBudget as exc:
                    # An explicit correction retires the old authority even if it cannot fit.
                    self._over_budget(m, exc)
                    denied = exc
                except skills.SkillUnavailable as exc:
                    self._hold(m, "skill_unavailable")
                    denied = exc
            else:
                raise ValueError("控制命令无效")
            self.log(
                op,
                generation=m["generation"],
                instruction=m["instruction"],
                **({"correction": m["correction"]} if "correction" in m else {}),
            )
        if denied is not None:
            raise denied
        return self.status()

    def audit(self):
        """Check that the execution state still matches its recorded evidence."""
        self.ensure_package()
        audit = self.rt.audit()
        m = self.meta()
        s = self.rt.state()
        if m.get("stop") and m["phase"] == "paused":
            require(
                s["mode"] == "paused"
                and s["pending"]["status"] == "held"
                and s["last_stop"] == m["stop"]
                and m["lease"] is None
                and self.sql.execute(
                    "SELECT 1 FROM stops.holds WHERE scope=? AND event=?", (self.scope, m["event"])
                ).fetchone(),
                "停止状态不一致",
            )
        self.check_material()
        if "correction" in m:
            correction.check(m, s["facts"]["request"])
        if "answer" in m:
            self.validate(m["answer"], m)
            self.adapter.check_ack(self.seed["fixed"]["handoff"], m["ack"])
            require(digest(m["answer"]) == m["candidate"], "本地候选已变化")
        if m["phase"] in ("review", "closed"):
            facts = s["facts"]
            proof = facts["proof"]
            if m.get("transfer05", {}).get("review_evidence"):
                from pull05.transfer import check_review

                require(proof == self._proof(m, facts["evidence"]), "迁入验收证明不符")
                check_review(self, m, s)
            else:
                require(
                    facts["answer"] == m["answer"]
                    and proof == self._proof(m, facts["evidence"])
                    and facts["evidence"] == self._evidence(m),
                    "执行回执核对失败",
                )
            if s["mode"] == "closed":
                # Runtime.audit replays the frozen graph, including the edge selected
                # by this decision. Stage labels are business metadata.
                require(
                    facts["actor"] == "operator"
                    and facts["reviewed_hash"] == m["candidate"]
                    and facts["decision"] in ("approve", "reject"),
                    "人工回执不符",
                )
        return audit

    def stop_evidence(self):
        """Read the ordered receipts. Auditing never initiates an observer or applies a stop."""
        m = self.meta()
        w = m.get("watch", {})
        signals = []
        for seq, kind, at, raw in self.sql.execute(
            "SELECT seq,kind,at,detail FROM delivery "
            "WHERE kind IN ('native_stop','stop_duplicate') ORDER BY seq"
        ):
            proof = json.loads(raw)
            if proof.get("generation") == m["generation"]:
                signals.append(
                    dict(
                        seq=seq,
                        source=proof["source"],
                        turn=proof["turn"],
                        received=proof.get("received"),
                        recorded=at,
                        applied=(kind == "native_stop"),
                    )
                )
        return dict(
            channel=w.get("channel"),
            generation=m["generation"],
            signals=signals,
            pending=self.rt.state()["pending"]["status"]
            if self.rt.state().get("pending")
            else None,
        )

    def decide(self, token: str, choice: str):
        """Verify the candidate and audit trail before recording an operator decision."""
        m = self.meta()
        require(m["phase"] == "review" and choice and token, "需要复核令牌和明确决定")
        self.audit()
        if self.seed.get("definition05", {}).get("native"):
            self.check_schedule(m)
        if self.output and choice == "approve":
            self.output.gate(self, m)
        s = self.rt.state()
        if s["mode"] == "closed":
            # Kernel commit succeeded but the matching delivery commit did not.
            last = self.rt.history()[-1]
            require(
                last["kind"] == "transition" and last["detail"]["token"] == token,
                "复核令牌不符",
            )
        elif s["pending"]["status"] == "received":
            # Only finish the exact decision already persisted. Never ask the
            # human action to run twice or infer a choice from an issued token.
            receipt = {"decision": choice, "actor": "operator", "reviewed_hash": m["candidate"]}
            require(
                s["mode"] == "running"
                and _effect(self.seed, s) == "decision"
                and s["entry"] == s["pending"]["token"] == token
                and choice in ("approve", "reject")
                and s["pending"]["payload"] == receipt,
                "已收复核回执与令牌、候选或人工决定冲突",
            )
            self.rt.observe(token, receipt)
            self.rt.advance(token)
        else:
            Host().decide(self.rt, token, choice, "operator")
        with self.transaction() as current:
            s = self.rt.state()
            require(
                s["mode"] == "closed"
                and s["facts"]["decision"] == choice
                and s["facts"]["reviewed_hash"] == current["candidate"],
                "人工决定冲突",
            )
            if current["phase"] == "review":
                current["phase"] = "closed"
                from pull05.ownership import release

                release(self, current)
                self.log("decision", choice=choice, candidate=current["candidate"])
        return self.status()

    def handle(
        self, name: str, args: dict, host: str, thread: str, *, worker_mode: str | None = None
    ) -> dict:
        result = self._handle(name, args, host, thread, worker_mode)
        if result is _RESERVED:
            # The intent is now durable. Re-enter every gate before writing any bytes.
            result = self._handle(name, args, host, thread, worker_mode)
            require(result is not _RESERVED, "提交预约丢失，须先对账")
        return result

    def _handle(self, name, args, host, thread, worker_mode):
        """Route a command from the bound session, committing its state and evidence together.

        Claiming requires two transactions. Persist the reservation before the runtime
        issues work, then recheck the lease before exposing its token to the caller.
        """
        require(args["event"] == self.meta()["event"], "错误事件")
        denied = None
        if name not in ("stop", "status"):
            self.ensure_package()
        with self.transaction() as binding:
            require(host == binding["host"] and thread == binding["thread"], "非绑定会话")
            if name == "status":
                return self.status()
            if (
                self.seed.get("definition05", {}).get("native")
                and name != "stop"
                and binding["phase"] in ("ready", "claimed", "confirmed")
            ):
                from pull05.bridge import check_active

                self.check_schedule(binding)
                check_active(self, binding)

            if name == "claim":
                state = self._begin_claim(binding, worker_mode)
            elif name not in ("confirm", "submit") or not self._stale_request(binding, name, args):
                try:
                    return self._handle_lease_command(binding, name, args)
                except material.MaterialBudget as exc:
                    # Previously issued orders may predate admission checks.
                    self._over_budget(binding, exc)
                    denied = exc

        if denied is not None:
            raise denied
        # A rejected stale request must still commit its revocation / draft fingerprint.
        require(name == "claim", "提交令牌失效，纠正后须重新确认并核对答复")
        return self._finish_claim(binding, state)

    def _stale_request(self, binding, name, args):
        if binding["phase"] not in ("claimed", "confirmed"):
            return False
        # Pre-upgrade work orders recorded the correction in delivery only.
        # Never reissue or mutate a previously stored candidate.
        legacy = (
            "correction" not in binding
            and binding["lease"]
            and secrets.compare_digest(binding["lease"], args["token"])
            and self.sql.execute("SELECT 1 FROM delivery WHERE kind='correct' LIMIT 1").fetchone()
        )
        if legacy:
            correction.revise(binding, self.rt.state()["facts"]["request"], binding["instruction"])
            binding["phase"] = "claimed"
            self.log("correction_bound", correction=binding["correction"])
        if name != "submit":
            return False
        obsolete = (
            "correction" in binding
            and getattr(self.adapter, "reject_obsolete_drafts", False)
            and not self.blocked()
            and not self.read_only(binding)
            and len(encode(args["answer"]).encode()) <= self.rules["max_response_bytes"]
            and correction.obsolete(binding, args, self.seed["base"]["batch"]["id"])
        )
        return legacy or obsolete

    def _begin_claim(self, binding: dict, worker_mode: str | None) -> dict:
        """Reserve this scope and lease in the caller's transaction."""
        from pull05.ownership import reserve

        host = binding["host"]
        if host == "local-count":
            require(
                worker_mode in self.seed["definition05"]["local_modes"]
                and binding["notify"] == "mailbox",
                "未授权本地盘点或工作单未到达",
            )
            binding["worker_mode"] = worker_mode
        else:
            require(worker_mode is None, "原生会话不允许冒用本地执行回执")

        self.check_schedule(binding)
        if binding.get("schedule_attempt"):
            require(binding["notify"] == "mailbox", "当前代次还未投递")
        require(not self.blocked(), "该批任务已停止，需明确恢复")
        require(
            binding["phase"] == "ready" and binding["claims"] < self.rules["max_claims"],
            "已领取、已停止或超出预算",
        )
        state = self.rt.state()
        require(
            state["mode"] == "running"
            and _effect(self.seed, state) == "model"
            and state["rev"] == binding["revision"]
            and state["pending"]["status"] in ("ready", "issued"),
            "版本不符",
        )
        self.check_budget(binding)
        self.check_material()
        self._bind_claim_turn(binding)
        reserve(self, binding)
        binding.update(phase="claiming", claims=binding["claims"] + 1, lease=secrets.token_hex(16))
        self.log("claiming", generation=binding["generation"], host=host)
        return state

    def _bind_claim_turn(self, binding: dict) -> None:
        """Match a watched Codex claim to the notification in this generation."""
        watch = binding.get("watch", {})
        if binding["host"] != "codex" or watch.get("channel") not in ("hook", "dual"):
            return
        from pull05.codex_stop import bound_turn

        thread = binding["thread"]
        turn = bound_turn(
            Path(watch["path"]),
            thread,
            binding["event"],
            watch["offset"],
            desktop_source=watch.get("desktop_source"),
        )
        require(
            turn and watch["generation"] == binding["generation"] and watch["thread"] == thread,
            "无法在领取前关联唯一原生通知轮次",
        )
        watch["turn"] = turn
        if watch.get("desktop_source"):
            require(binding["notify"] == "desktop_pending", "未登记原生定向消息")
            binding["notify"] = "delivered"
        self.log("turn_bound", generation=binding["generation"], turn=turn)

    def _finish_claim(self, reservation: dict, state: dict) -> dict:
        """Claim the runtime action once. A stop during issuance invalidates this reservation."""
        if state["pending"]["status"] == "ready":
            state = self.rt.claim(state["rev"])
        with self.transaction() as current:
            require(
                current["phase"] == "claiming" and current["lease"] == reservation["lease"],
                "领取已取消",
            )
            require(not self.blocked(), "同一业务已暂停，禁止发放令牌")
            self.check_schedule(current)
            current.update(phase="claimed", revision=state["rev"])
            self.log("claimed", revision=state["rev"], host=reservation["host"])
            return {
                "event": reservation["event"],
                "token": reservation["lease"],
                "view": self.seed["fixed"]["handoff"]["view"],
                "current_status": self.adapter.claim_status,
                "next": self.adapter.claim_next,
            }

    def _handle_lease_command(self, binding: dict, name: str, args: dict) -> dict:
        """Authorize changes under the same write lock as the command itself."""
        lease = binding["lease"]
        key = binding.get("submit_token") if name == "submit" and "correction" in binding else lease
        require(lease and key and secrets.compare_digest(key, args["token"]), "令牌失效")
        if name == "stop":
            require(binding["phase"] in ("claimed", "confirmed"), "当前不可撤销")
            self._hold(binding, "window_request")
            self.log(
                "window_stop_requested", host=binding["host"], generation=binding["generation"]
            )
            return {"status": "paused", "next": "已撤销本次领取，不得继续提交。"}

        if binding["phase"] in ("claimed", "confirmed"):
            require(not self.blocked(), "同一业务已暂停，禁止继续提交")
        if name == "confirm":
            return self._confirm(binding, args)
        if name == "progress":
            return self._record_progress(binding, args)
        require(name == "submit", "不支持的操作")
        return self._submit(binding, args)

    def _confirm(self, binding: dict, args: dict) -> dict:
        """Release material only after matching the handoff and checking the combined budget."""
        require(binding["phase"] in ("claimed", "confirmed"), "不可确认")
        handoff = self.seed["fixed"]["handoff"]
        self.adapter.check_ack(handoff, args["ack"])
        self.check_material()
        response = material.confirmation(
            self.adapter,
            self.seed,
            binding,
            self.rt.state()["facts"]["request"],
            self.resume_info(binding),
            self.read_only(binding),
            preview=False,
        )
        binding.update(phase="confirmed", ack=args["ack"])
        receipt = {}
        if "correction" in binding:
            public = {k: v for k, v in response.items() if k != "submit_token"}
            receipt = dict(
                correction=binding["correction"], material=digest([handoff["view"], public])
            )
        if "skill" in response:
            skill = {k: v for k, v in response["skill"].items() if k != "text"}
            state = self.rt.state()
            require(
                state["stage"] == skill["stage"] and state["pending"]["action"] == skill["action"],
                "Skill 与工作阶段或动作不符",
            )
            binding["skill"] = receipt["skill"] = skill
        self.log("confirmed", ack=digest(args["ack"]), **receipt)
        return response

    def _record_progress(self, binding: dict, args: dict) -> dict:
        """Record each distinct verified excerpt once, without advancing the batch."""
        require(binding["phase"] == "confirmed", "尚未确认工作单")
        detail = dict(
            generation=binding["generation"],
            **self.adapter.progress(self.seed["fixed"]["source"], args),
        )
        self._bind_progress_turn(binding, detail)
        recorded = self.sql.execute(
            "SELECT 1 FROM delivery WHERE kind='review_progress' AND detail=?",
            (encode(detail),),
        ).fetchone()
        if not recorded:
            self.log("review_progress", **detail)
        return {"status": "matched", "next": self.adapter.progress_next}

    def _bind_progress_turn(self, binding: dict, detail: dict) -> None:
        """Associate continuation evidence with the new host turn, keeping the original lease."""
        watch = binding.get("watch", {})
        generation = binding["generation"]
        if watch.get("continuation") == "review" and not watch.get("turn"):
            from pull05.codex_stop import bound_turn

            turn = bound_turn(
                Path(watch["path"]),
                binding["thread"],
                binding["event"],
                watch["offset"],
                continuation="review",
                desktop_source=watch.get("desktop_source"),
            )
            require(turn and turn != watch["previous_turn"], "追加校勘未关联到新轮次")
            watch["turn"] = turn
            self.log("turn_bound", generation=generation, turn=turn)
            self.log("reading_matched", generation=generation, line=detail["line"])

        if watch.get("agy_reread"):
            from pull05.agy_continue import continuation_turn

            turn = continuation_turn(Path(watch["path"]), watch, binding["event"])
            extra = watch.get("agy_alignment", watch["agy_reread"])
            require(turn and turn == extra.get("turn", turn), "追加校勘与原对话不匹配")
            if "turn" not in extra:
                extra["turn"] = turn
                self.log("reading_matched", generation=generation, turn=turn, line=detail["line"])
            detail["turn"] = turn

    def _submit(self, binding: dict, args: dict) -> dict:
        """Store a validated candidate and allow only identical replays."""
        require(not self.read_only(binding), "停止实验禁止提交候选")
        answer = args["answer"]
        if binding["phase"] in ("submitted", "checking", "review", "closed"):
            if "submission_receipt" in binding:
                require(digest(answer) == binding["submission_receipt"]["wire"], "冲突结果")
                answer = binding["answer"]
                self.validate(answer, binding)
            require(digest(answer) == binding["candidate"], "冲突结果")
            return {"status": "duplicate", "candidate": binding["candidate"]}

        require(
            binding["phase"] == "confirmed"
            and len(encode(answer).encode()) <= self.rules["max_response_bytes"],
            "未确认或超出预算",
        )
        request = self.rt.state()["facts"]["request"]
        if "skill" in request:
            skills.authorize(self.seed, binding, request["skill"])
        receiver = getattr(self.adapter, "receive_submission", None)
        if receiver is not None:
            require(self.seed.get("definition05", {}).get("native") is True, "正文接收须绑定原会话")
            self.check_material()
            self.adapter.check_ack(self.seed["fixed"]["handoff"], binding["ack"])
            work = correction.check(binding, request)
            if "skill" in request:
                skills.check_confirmation(self.seed, binding, request, work)
            correction.for_validation(binding, request, answer, self.seed["fixed"]["source"])
            receipt, normalized = receiver(self, binding, answer, work)
            require(receipt["wire"] == digest(answer), "提交摘要不符")
            if "submission_pending" not in binding:
                require(normalized is None, "须先预约提交")
                binding["submission_pending"] = receipt
                self.log("submission_reserved", **receipt)
                return _RESERVED
            require(binding.pop("submission_pending") == receipt, "原提交记录不符")
            binding["submission_receipt"] = receipt
            answer = normalized
            require(len(encode(answer).encode()) <= self.rules["max_response_bytes"], "回执超限")
        self.validate(answer, binding)
        binding.update(phase="submitted", candidate=digest(answer), answer=answer)
        self.log(
            "stored",
            candidate=binding["candidate"],
            host=binding["host"],
            **({"correction": binding["correction"]} if "correction" in binding else {}),
        )
        return {
            "status": "stored",
            "candidate": binding["candidate"],
            "next": "候选已收存，停止，等待独立验收。",
        }

    def check_material(self):
        return self.adapter.check(self.home, self.seed)

    def validate(self, answer, binding=None):
        job = self.check_material()
        source = self.seed["fixed"]["source"]
        binding = self.meta() if binding is None else binding
        request = self.rt.state()["facts"]["request"]
        if "skill" in request:
            skills.check_confirmation(
                self.seed, binding, request, correction.check(binding, request)
            )
        answer = correction.for_validation(binding, request, answer, source)
        self.adapter.validate(job, source, answer)

    def _proof(self, m, evidence):
        source = self.seed["fixed"]["source"]
        return {
            "candidate": m["candidate"],
            "source": digest(source),
            "evidence": digest(evidence),
            **self.adapter.proof(source, m["answer"]),
        }

    def _evidence(self, m):
        if m["host"] == "local-count":
            from pull05.worker import receipt

            require(m["turn"] == receipt(self, m), "本地程序回执不匹配")
            adapter, channel = "local-count", m["worker_mode"]
        else:
            adapter, channel = m["host"] + "-native", "pull"
        return {
            "binding": {"adapter": adapter, "thread": m["thread"]},
            "transport": {"observation": m["turn"], "channel": channel, "event": m["event"]},
            "handoff": m["ack"],
            "instruction": m["instruction"],
            **({"correction": m["correction"]} if "correction" in m else {}),
            "generation": m["generation"],
            **({"skill": m["skill_receipt"]} if "skill_receipt" in m else {}),
        }

    def verify(self, thread, turn, *, skill_observer=None):
        """Require operator evidence on a desktop or a distinct local computation receipt."""
        self.ensure_package()
        with self.transaction() as m:
            require(
                not m.get("transfer05", {}).get("unverified"),
                "迁入候选缺少原机原窗核验，请在原机对账",
            )
            require(m["thread"] == thread and turn.strip() and len(turn) <= 100, "缺少原窗证据")
            if m["phase"] in ("review", "closed"):
                require(m.get("turn") == turn, "验收轮次冲突")
                return self.status()
            require(m["phase"] in ("submitted", "checking"), "尚无可验候选")
            require(not self.blocked(), "同一业务已暂停，保留候选")
            self.validate(m["answer"], m)
            self.adapter.check_ack(self.seed["fixed"]["handoff"], m["ack"])
            require(m["candidate"] == digest(m["answer"]), "候选变化")
            definition = self.seed.get("definition05", {})
            native = definition.get("native")
            if native and (m["phase"] == "submitted" or sequence_pin(definition)):
                from pull05.bridge import check_answer

                self.check_schedule(m)
                require(check_answer(self, m) == turn, "未核对真实轮次和候选回执")
                if m["phase"] == "submitted":
                    self.log("native_receipt_verified", turn=turn, candidate=m["candidate"])
                else:
                    records = self.sql.execute(
                        "SELECT detail FROM delivery WHERE kind='native_receipt_verified'"
                    ).fetchall()
                    expected = encode(dict(turn=turn, candidate=m["candidate"]))
                    require(records == [(expected,)], "原窗核验回执缺失或冲突，须对账")
            if m["phase"] == "submitted":
                if "skill" in self.rt.state()["facts"]["request"]:
                    require(native and "skill" in m, "Skill 未验证加载，离线候选仅收存")
                    m["skill_receipt"] = skills.observation(m, turn, skill_observer)
                    self.log("skill_loaded", **m["skill_receipt"])
                m.update(phase="checking", turn=turn)
                self._evidence(m)
                self.log(
                    "worker_checked" if m["host"] == "local-count" else "window_checked",
                    thread=thread,
                    turn=turn,
                )
            require(m["turn"] == turn, "核对记录冲突")
        evidence = self._evidence(m)
        s = self.rt.state()
        if _effect(self.seed, s) == "model":
            self.rt.observe(s["entry"], {"answer": m["answer"], "evidence": evidence})
            s = self.rt.advance(s["entry"])
        if _effect(self.seed, s) == "local":
            proof = self._proof(m, evidence)
            require(
                s["facts"]["evidence"] == evidence and s["facts"]["answer"] == m["answer"],
                "执行证据不符",
            )
            if s["pending"]["status"] == "issued":
                # This particular local step only records the deterministic
                # proof above. It never dispatches a model or external action.
                self.audit()
                require(
                    s["mode"] == "running"
                    and s["pending"]["token"] == s["entry"]
                    and self.seed["contract"]["actions"][s["pending"]["action"]]["writes"]
                    == ["proof"],
                    "无法确认中断的本地验收动作",
                )
                self.rt.observe(s["entry"], {"proof": proof})
                s = self.rt.advance(s["entry"])
            else:
                s = self.rt.step(lambda *_: {"proof": proof})
        require(
            _effect(self.seed, s) == "decision"
            and s["facts"].get("proof") == self._proof(m, evidence),
            "验收未完成",
        )
        with self.transaction() as m:
            if m["phase"] == "checking":
                if sequence_pin(self.seed.get("definition05", {})):
                    self.check_schedule(m)
                m["phase"] = "review"
                m["notify"] = "delivered"
                self.log("verified", candidate=m["candidate"])
        return self.status()
