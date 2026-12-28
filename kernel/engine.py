"""A single wake, one owner and one report at most. No polling daemon or implicit retries."""
import hashlib
import os
from contextlib import nullcontext

from .memory import encode, stamp, uid


def digest(data):
    return hashlib.sha256(encode(data).encode()).hexdigest()


def current(s):
    batches = s["plan"]["batches"]
    return batches[s["done"]] if s["done"] < len(batches) else None


def verify_memory(mem, s):
    """Run under the same transaction as the claim. Never advance on a cursor alone."""
    receipts, events = mem.records("receipts"), mem.records("events")
    ids = [b["id"] for b in s["plan"]["batches"]]
    if not (len(receipts) == s["done"] <= len(ids) and [r["batch_id"] for r in receipts] == ids[:len(receipts)]):
        raise ValueError("游标与连续回执不一致")
    if len(events) != s["revision"] or any(
            (e["instance_id"], e["seq"], e["expected_revision"]) != (s["instance_id"], i, i-1)
            for i, e in enumerate(events, 1)):
        raise ValueError("事件缺失或版本不连续")
    closed = [e for e in events if e["kind"] == "close_confirmed"]
    if len(closed) != len(receipts):
        raise ValueError("结案与回执数不符")
    for rec, event in zip(receipts, closed):
        if (rec["input_revision"] != s["plan"]["input_revision"]
                or digest(rec["answer"]) != rec["result_revision"]
                or rec["attempt_id"] != event["attempt_id"] or rec["batch_id"] != event["batch_id"]
                or rec["effect_id"] != event["data"]["effect_id"]):
            raise ValueError("回执无法核对")
    return receipts, events


def summary(s):
    return {"instance": s["instance_id"], "revision": s["revision"], "mode": s["mode"],
            "reason": s["reason"], "last_stop": s["last_stop"], "reserve_percent": s["reserve"],
            "task": s["plan"]["task"], "done": s["done"], "total": len(s["plan"]["batches"]),
            "last": s["plan"]["batches"][s["done"]-1] if s["done"] else None,
            "active": s["active"], "next": current(s)}


def hold(mem, s, reason):
    s.update(mode="paused", reason=reason,
             last_stop={"at": stamp(), "reason": reason, "closed_at_request": s["done"]})
    mem.event(s, "manual_pause" if reason == "manual_hold" else "hold", s["last_stop"])


def control(mem, command, attempt=None):
    with mem.edit() as s:
        if command == "stop":
            hold(mem, s, "manual_hold")
        elif command == "reconcile":
            # Only for this kernel's report-only effects. An uncommitted response may have cost quota.
            a = s["active"]
            if s["mode"] != "paused" or not a or a["id"] != attempt:
                raise ValueError("先停止，再核对未结尝试编号")
            receipts, _ = verify_memory(mem, s)
            saved = any(r["batch_id"] == a["batch"] and r["attempt_id"] == attempt for r in receipts)
            if s["plan"]["effect"] != "review_report" or saved != (a["phase"] == "closed"):
                raise ValueError("回执冲突或不属于只读报告，不能重置")
            mem.event(s, "evidence_reconciled", {"to": "closed" if saved else "ready",
                      "no_local_receipt": not saved, "previous_phase": a["phase"],
                      "operator_confirmed_exit": True}, ["reconciliation_receipt"])
            s.update(active=None, reason="reconciled_waiting_for_resume")
        elif command in ("enable", "resume"):
            required = {"enable": "preview", "resume": "paused"}[command]
            if s["mode"] != required or s["active"] or not current(s):
                raise ValueError("当前状态不能启用或恢复，请先检查未结批次和剩余工作")
            s.update(mode="enabled", reason="ready")
            mem.event(s, command, {})
        else:
            raise ValueError("未知命令")
        return summary(s)


class Engine:
    def __init__(self, mem, policy, lifecycle):
        self.mem = mem
        self.rules = policy["protocol_rules"]
        if (policy["protocol"] != "0.1" or lifecycle["protocol"] != "0.1"
                or policy["wake"]["per_wake_max_batches"] != 1):
            raise ValueError("此内核仅支持 0.1 单次单批")
        self.gates = self.rules["dispatch_checks"]
        self.life = lifecycle
        self.routes = {(a, e): (b, proof) for a, e, b, proof in lifecycle["normal"]}

    def gate(self, *flags):
        return next((action for flag, action in self.gates if flag in flags), self.rules["no_match"])

    def step(self, s, event, data):
        a = s["active"]
        phase, proof = self.routes[a["phase"], event]
        if not data:
            raise ValueError("缺少阶段证据")
        self.mem.event(s, event, {"from": a["phase"], "to": phase, **data}, [proof])
        a["phase"] = phase

    @staticmethod
    def owner(s, attempt):
        if (s["active"] or {}).get("id") != attempt:
            raise ValueError("本次尝试已失效")

    def quota(self, s, remaining, when):
        if s["reserve"] is None:
            return None
        self.mem.event(s, "quota_changed", {"point": when, "remaining": remaining})
        if remaining is None:
            return "quota_unconfirmed"
        return "quota_low" if remaining <= s["reserve"] else None

    def wake(self, job, adapter, transfer=None):
        mem = self.mem
        with mem.edit() as s:
            if transfer:
                from .transfer import confirm_transfer
                confirm_transfer(mem, s, adapter.name, transfer)
            if s["mode"] != "enabled":
                if s["mode"] == "preview":
                    return "preview"
                return "wait_for_user" if s["reason"] == "reconciled_waiting_for_resume" else self.gate(s["reason"])
            if s["active"]:
                return self.gate("busy")
            verify_memory(mem, s)
            if not current(s):
                return self.gate("all_accepted")
            plan, reserve, batch = s["plan"], s["reserve"], current(s)
            if plan["effect"] != "review_report" or (not transfer and plan["adapter"] != adapter.name):
                raise ValueError("宿主或产物类型与绑定不一致")
            if self.gate(plan["flag"]) != plan["action"]:
                raise ValueError("派发规则不匹配")
            attempt = uid()
            s["active"] = {"id": attempt, "batch": batch["id"], "pid": os.getpid(),
                           "phase": self.life["initial"]}
            if transfer:
                s["active"]["scope"] = "one_batch"
            self.step(s, "claim_confirmed", {"input_revision": plan["input_revision"]})
        stage = "untrusted_snapshot"
        try:
            if job.plan() != plan:
                raise ValueError("输入指纹变化")
            request = job.request(batch, attempt)
            stage = "unbound"
            with (nullcontext(adapter) if transfer else adapter()) as host:
                try:
                    before = host.quota() if reserve is not None else None
                except Exception:
                    before = None
                with mem.edit() as s:
                    self.owner(s, attempt)
                    reason = self.quota(s, before, "before_dispatch")
                    if reason or s["mode"] != "enabled":
                        return self.release(s, reason or "manual_hold")
                binding = host.bind()
                if transfer and (binding["thread"] != transfer["session"]
                                 or binding.get("adapter") != transfer["executor"]):
                    raise ValueError("接手会话在恢复时发生变化")
                with mem.edit() as s:
                    self.owner(s, attempt)
                    if s["mode"] != "enabled":
                        return self.release(s, "manual_hold")
                    self.step(s, "execution_started", {**binding, "request_digest": digest(request)})
                stage = "unknown_outcome"

                def started(turn):
                    with mem.edit() as s:
                        self.owner(s, attempt)
                        s["active"]["turn"] = turn
                        mem.event(s, "turn_accepted", {"turn": turn})

                answer, evidence = host.execute(request, started)
                job.validate(batch, attempt, answer)
                if job.plan() != plan:
                    raise ValueError("执行期间输入发生变化")
                self.finish(attempt, binding, answer, evidence)
                if reserve is not None:
                    try:
                        after = host.quota()
                    except Exception:
                        after = None
                    with mem.edit() as s:
                        self.owner(s, attempt)
                        reason = self.quota(s, after, "after_checkpoint")
                        if reason and s["mode"] == "enabled":
                            hold(mem, s, reason)
                        s["active"] = None
            return "closed"
        except BaseException as exc:
            with mem.edit() as s:
                a = s["active"]
                if a and a["id"] == attempt:
                    if a["phase"] == "closed":
                        s["active"] = None
                        if s["mode"] == "enabled":
                            hold(mem, s, "quota_unconfirmed")
                    elif stage == "unknown_outcome":
                        rule = self.life["lost_outcome"]
                        mem.event(s, rule["event"], {"from": a["phase"], "to": rule["to"],
                                  "error": type(exc).__name__, "code": getattr(exc, "code", None)},
                                  [rule["required_evidence"]])
                        a["phase"] = rule["to"]
                        if s["mode"] == "enabled":
                            hold(mem, s, stage)
                    else:
                        self.release(s, stage)
            raise

    def release(self, s, reason):
        self.mem.event(s, "released_without_turn", {"reason": reason})
        s["active"] = None
        if s["mode"] == "enabled":
            hold(self.mem, s, reason)
        return self.gate(s["reason"])

    def finish(self, attempt, binding, answer, evidence):
        with self.mem.edit() as s:
            self.owner(s, attempt)
            a, plan = s["active"], s["plan"]
            if not a.get("turn") or evidence["turn"] != a["turn"] or evidence["status"] != "completed":
                raise ValueError("宿主回执与请求不一致")
            result = digest(answer)
            self.step(s, "candidate_located", {"result_revision": result, **evidence})
            self.step(s, "review_passed", {"validator": plan["validator"]})
            receipt = dict(effect_id=uid(), batch_id=a["batch"], attempt_id=attempt,
                           input_revision=plan["input_revision"], result_revision=result,
                           kind=plan["effect"], evidence_refs=[binding["thread"], a["turn"]],
                           verified_at=stamp(), binding=binding, transport=evidence, answer=answer)
            self.mem.receipt(receipt)
            for event in self.life["branch_per_effect"][plan["effect"]]:
                self.step(s, event, {"effect_id": receipt["effect_id"]})
            self.step(s, "close_confirmed", {"effect_id": receipt["effect_id"]})
            s["done"] += 1
            if s["mode"] == "enabled":
                s["reason"] = "ready" if current(s) else "all_accepted"
                if current(s) and a.get("scope") == "one_batch":
                    hold(self.mem, s, "manual_hold")
            if s["reserve"] is None:
                s["active"] = None
