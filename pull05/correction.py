"""A correction revises one issued request, never the frozen job or its workflow."""

import json
import re
import secrets

from kernel03.graph import digest, require


def _render(request, attempt):
    # Preserve even the original JSON whitespace. Only the envelope id may change.
    prefix, sep, payload = request["prompt"].rpartition("\n")
    data = json.loads(payload)
    revised, n = re.subn(
        r'("attempt"\s*:\s*")' + re.escape(data["attempt"]) + '"',
        lambda match: match[1] + attempt + '"',
        payload,
    )
    require(
        sep and n == 1 and json.loads(revised) == {**data, "attempt": attempt},
        "无法唯一绑定纠正后的材料",
    )
    return prefix + sep + revised, data["attempt"]


def check(binding, request):
    change = binding.get("correction")
    if not change:
        return request["prompt"]
    work, original = _render(request, change["attempt"])
    require(
        original != change["attempt"]
        and digest(work) == change["work_hash"]
        and digest(binding["instruction"]) == change["instruction_hash"],
        "纠正指令或工作材料与签发版本不符",
    )
    return work


def revise(binding, request, text):
    previous = binding.get("correction", {})
    check(binding, request)
    attempt = secrets.token_hex(16)
    work, original = _render(request, attempt)
    prior_key = binding.pop("submit_token", None) if previous else binding["lease"]
    # Retain only envelope ids across generations. A retired key can identify a
    # late draft during this claim, but can never authorize a submission.
    binding.setdefault("retired", {})[previous.get("attempt", original)] = (
        digest(prior_key) if prior_key else None
    )
    binding.pop("ack", None)
    binding["instruction"] = text
    binding["correction"] = {
        "revision": previous.get("revision", 0) + 1,
        "attempt": attempt,
        "work_hash": digest(work),
        "instruction_hash": digest(text),
    }


def issue(binding, read_only):
    if "correction" not in binding:
        return {}
    extra = {"correction": binding["correction"]}
    if not read_only:
        if "submit_token" not in binding:
            binding["submit_token"] = secrets.token_hex(16)
        extra.update(
            submit_token=binding["submit_token"],
            submit_usage="按本次纠正重新核对。submit 的 token 用本次 submit_token，"
            "answer.attempt 取本次 work。其他操作仍用领取 token。",
        )
    return extra


def _draft(rows):
    # Ignore padding only for replay detection. Validation, storage and approval
    # still use the exact submitted bytes, including significant quotation spaces.
    return digest(
        [
            {k: value.strip() if isinstance(value, str) else value for k, value in row.items()}
            if isinstance(row, dict)
            else row
            for row in rows
        ]
    )


def obsolete(binding, args, batch):
    """Remember only the content digest of a recognizable superseded draft."""
    answer = args["answer"]
    if not isinstance(answer, dict) or not isinstance(answer.get("attempt"), str):
        return False
    history = binding.get("retired", {})
    retired = history.get(answer["attempt"])
    if (
        answer["attempt"] not in history
        or answer.get("batch") != batch
        or not isinstance(answer.get("rows"), list)
        or not (
            (retired and secrets.compare_digest(retired, digest(args["token"])))
            or (
                binding.get("submit_token")
                and secrets.compare_digest(binding["submit_token"], args["token"])
            )
        )
    ):
        return False
    drafts = binding.setdefault("obsolete_rows", [])
    fingerprint = _draft(answer["rows"])
    if fingerprint not in drafts:
        drafts.append(fingerprint)
    return True


def for_validation(binding, request, answer, source):
    """Check the wire id first, then use the original id for the frozen source validator."""
    if "correction" not in binding:
        return answer
    check(binding, request)
    require(
        type(answer) is dict and answer.get("attempt") == binding["correction"]["attempt"],
        "纠正前的答复不可提交，请按最新材料重新核对",
    )
    require(
        isinstance(answer.get("rows"), list)
        and _draft(answer["rows"]) not in binding.get("obsolete_rows", []),
        "纠正前的旧稿不可换号提交",
    )
    return {**answer, "attempt": source["attempt"]}
