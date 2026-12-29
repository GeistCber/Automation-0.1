"""Verified, single-batch transfer. Do not change the recorded plan or copy receipts."""

from .engine import current, digest, verify_memory


def checkpoint(mem):
    with mem.db:
        mem.db.execute("BEGIN")
        s = mem.state()
        return describe(mem, s)


def describe(mem, s):
    receipts, events = verify_memory(mem, s)
    if (
        s["mode"] != "paused"
        or s["reason"] != "manual_hold"
        or s["active"]
        or not current(s)
        or not receipts
        or next((e["kind"] for e in reversed(events) if e["kind"] != "extension_changed"), None)
        != "manual_pause"
    ):
        raise ValueError("接手需要人工暂停、有已结报告、有待办且无在途尝试")
    if s["reserve"] is not None:
        raise ValueError("尚未实现新宿主的预留额度换算，保持暂停")
    plan = s["plan"]
    if plan["effect"] != "review_report":
        raise ValueError("仅可接手核校报告")
    previous = receipts[-1]["binding"].get("adapter", plan["adapter"])
    view = dict(
        instance=s["instance_id"],
        revision=s["revision"],
        previous_executor=previous,
        mode=s["mode"],
        last_stop=s["last_stop"],
        task=plan["task"],
        batches=plan["batches"],
        receipts=[{"batch_id": r["batch_id"], "effect_id": r["effect_id"]} for r in receipts],
    )
    expected = dict(
        instance=s["instance_id"],
        revision=s["revision"],
        previous_executor=previous,
        last_batch=receipts[-1]["batch_id"],
        stop_reason=s["reason"],
        next_batch=current(s)["id"],
        last_effect=receipts[-1]["effect_id"],
    )
    return view, expected


def confirm_transfer(mem, s, executor, proof):
    # Called inside the same write transaction that claims the selected batch.
    view, expected = describe(mem, s)
    if (
        proof["ack"] != expected
        or proof["view_digest"] != digest(view)
        or proof["executor"] != executor
        or not proof["session"]
    ):
        raise ValueError("只读确认后记忆已改变，拒绝旧接手请求")
    mem.event(s, "handoff_confirmed", proof)
    s.update(mode="enabled", reason="ready")
    mem.event(s, "resume", {"scope": "one_batch", "executor": executor})


def handoff(engine, job, host, resume, *, expected_view=None, before_resume=None):
    mem = engine.mem
    view, expected = checkpoint(mem)
    from .rules import evaluate

    s = mem.state()
    if s.get("extension") and (
        not current(s) or evaluate(s["extension"], "before_claim", s, current(s), host.name)
    ):
        raise ValueError("当前批次或执行者不在扩展允许的范围内")
    if expected_view is not None and digest(view) != expected_view:
        raise ValueError("接手断点与本次授权不一致")
    if mem.state()["plan"] != job.plan():
        raise ValueError("副本输入与原先记忆不一致")
    answer = host.read_memory(view)
    if answer != expected or type(answer["revision"]) is not int:
        raise ValueError("接手方未正确识别断点、原因或回执，保持暂停")
    proof = dict(
        ack=answer,
        session=host.bind()["thread"],
        request=host.request_id(),
        view_digest=digest(view),
        executor=host.name,
    )
    if not resume:
        if checkpoint(mem)[0] != view:
            raise ValueError("只读确认期间记忆已改变，请重新核对")
        return {"result": "read_confirmed", **proof}

    if before_resume:
        before_resume()
    result = engine.wake(job, host, transfer=proof)
    return {"result": result, **proof}
