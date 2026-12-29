"""One independent copy-only acceptance. No access to the original dispatch queue."""

from jobs.review03 import ReviewCopy
from jobs.handoff04 import ACP_PACKAGES, check_evidence, handoff_from_copy
from kernel03.graph import digest, require, encode
import json
from copy import deepcopy
from kernel03.runtime import uid


def make_request(job, source):
    request = deepcopy(job.request(source["batch"], source["attempt"]))
    if source.get("limits") == "quotes-v1":
        fields = request["schema"]["properties"]["rows"]["items"]["properties"]
        for k in ("latin", "chinese"):
            fields[k] = {"type": "string", "minLength": 5, "maxLength": 45}
        fields["note"] = {"type": "string", "minLength": 15, "maxLength": 100}
        request["prompt"] = (
            "引文尽量只摘 8–22 个字符，空格和标点也计入长度。不要复制长句。" + request["prompt"]
        )
    return request


def seed_from_copy(home):
    job = ReviewCopy(home)
    base = job.seed()
    batch = base["batch"]
    source = {
        "mode": "live",
        "attempt": uid(),
        "batch": batch,
        "limits": "quotes-v1",
        "rows": [job.job.pairs[n] for n in batch["lines"]],
    }
    return {
        "base": base,
        "mode": "live",
        "last_stop": base["last_stop"],
        "model_limit": 1,
        "fixed": {"source": source},
        "required": ["answer", "evidence", "proof", "decision", "reviewed_hash"],
        "grants": {
            "text.prepare": "local",
            "codex.review": "model",
            "text.verify": "local",
            "human.review": "decision",
        },
    }


def check_copy(home, seed):
    job = ReviewCopy(home)
    base, source = seed["base"], seed["fixed"]["source"]
    job.check(base)
    if seed.get("providers"):
        require(
            seed["providers"] == ACP_PACKAGES
            and job.seed() == base
            and seed["fixed"]["handoff"] == handoff_from_copy(home, base),
            "反重力接手基线或执行者发生变化",
        )
    require(
        source["batch"] == base["batch"]
        and source["mode"] == seed["mode"] == "live"
        and source["rows"] == [job.job.pairs[n] for n in base["batch"]["lines"]],
        "材料不符",
    )
    return job


def audit_copy(home, db):
    audit = db.audit()
    s = db.state()
    seed = db.inputs(s)
    job = check_copy(home, seed)
    source, facts = seed["fixed"]["source"], s["facts"]
    if "request" in facts:
        # The adapter receives canonical JSON. Reconstruct its exact key order before
        # serializing the embedded prompt, while checking against the independent source.
        job.job.pairs = {k: json.loads(encode(v)) for k, v in job.job.pairs.items()}
        require(facts["request"] == make_request(job.job, source), "工作单不符")
    if "answer" in facts:
        binding = facts["evidence"]["binding"]
        transport = facts["evidence"]["transport"]
        if seed.get("providers"):
            check_evidence(seed["fixed"]["handoff"], facts["evidence"])
            audit.update(handoff=facts["evidence"]["handoff"], adapter=binding["adapter"])
        else:
            require(
                binding["adapter"] == "codex-app-server"
                and binding["ephemeral"] is True
                and binding["thread"]
                and transport["turn"]
                and transport["status"] == "completed"
                and transport["observed"][-1] == "turn/completed",
                "真实会话回执不符",
            )
        for row in facts["answer"]["rows"]:
            for field in ("latin", "chinese"):
                length = len(row[field].strip())
                require(
                    5 <= length <= 45, f"第 {row['line']} 行 {field} 引文长 {length}，要求 5–45"
                )
        job.job.validate(source["batch"], source["attempt"], facts["answer"])
        audit.update(
            model=binding["model"], turn=transport["turn"], candidate=digest(facts["answer"])
        )
    if "proof" in facts:
        require(
            facts["proof"]
            == {
                "candidate": digest(facts["answer"]),
                "source": digest(source),
                "evidence": digest(facts["evidence"]),
                "lines": source["batch"]["lines"],
                "matched_quotes": 2 * len(source["rows"]),
            },
            "引文证据不符",
        )
    if s["mode"] == "closed":
        require(
            facts["actor"] == "operator"
            and facts["reviewed_hash"] == digest(facts["answer"])
            and s["stage"] == {"approve": "accepted", "reject": "rejected"}[facts["decision"]],
            "决定不符",
        )
    events = db.history()
    calls = [e["detail"]["action"] for e in events if e["kind"] == "issued"]
    require(calls.count("codex.review") <= 1, "模型重复派发")
    pauses = [e["state"] for e in events if e["kind"] == "pause"]
    for p in pauses:
        for key, value in p["facts"].items():
            require(facts.get(key) == value, "暂停前已保存的内容被改变")
    audit["paused_at"] = [p["rev"] for p in pauses]
    audit["resumed_at"] = [
        e["state"]["rev"]
        for e in events
        if e["kind"] == "resume" and e["state"]["last_stop"] and e["state"]["last_stop"].get("rev")
    ]
    if s["mode"] == "closed":
        require(
            calls == ["text.prepare", "codex.review", "text.verify", "human.review"]
            and audit["received"] == len(calls),
            "副本执行记录不完整",
        )
    prior = seed["base"]["legacy"]
    providers = seed.get("providers", {})
    commands = [providers.get(slot, slot) for slot in calls]
    return {
        **audit,
        "commands": commands,
        "flow": s["flow"],
        "old_events": len(prior["events"]),
        "old_receipts": len(prior["receipts"]),
        "old_stop": prior["state"]["reason"],
        "copy_only": True,
    }
