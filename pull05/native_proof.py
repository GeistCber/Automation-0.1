"""Read-only evidence from an explicitly bound desktop transcript. Never start a client."""

import hashlib
import json
import os
from pathlib import Path
import re
from xml.sax.saxutils import escape

from kernel03.graph import digest, require
from pull05.codex_stop import _matches
from pull05.delivery import UUID


_SHA = re.compile(r"[0-9a-f]{64}")
_DIGEST = re.compile(r"(?<![a-zA-Z0-9_-])[a-f0-9]{64}(?![a-zA-Z0-9_-])")
_MAX_TAIL = 32 * 1024 * 1024


def _unique(items):
    require(len(items) == len(dict(items)), "原生记录字段不唯一")
    return dict(items)


def _record(raw):
    data = json.loads(raw, object_pairs_hook=_unique)
    require(type(data) is dict and isinstance(data.get("type"), str), "原生记录格式错误")
    return data


def _path(path):
    p = Path(path)
    require(
        p.is_absolute() and p.resolve(strict=True) == p and p.is_file() and p.stat().st_nlink == 1,
        "需要已绑定的独立原生记录",
    )
    return p


def _stamp(p, f, offset):
    stat = os.fstat(f.fileno())
    require(
        stat.st_nlink == 1
        and os.path.samestat(stat, p.stat())
        and type(offset) is int
        and 0 <= offset <= stat.st_size,
        "原生记录游标已失效",
    )
    h = hashlib.sha256()
    f.seek(0)
    left = offset
    while left:
        chunk = f.read(min(left, 1024 * 1024))
        require(chunk, "投递前记录已截断")
        h.update(chunk)
        left -= len(chunk)
    if offset:
        require(chunk.endswith(b"\n"), "投递前游标不在记录边界")
    key = f"{p}:{stat.st_dev}:{stat.st_ino}"
    return {
        "offset": offset,
        "file_id": hashlib.sha256(key.encode()).hexdigest(),
        "prefix_digest": h.hexdigest(),
    }


def pin(path):
    """Capture immediately before dispatch. Persist the returned fields in the local binding."""
    try:
        p = _path(path)
        with p.open("rb") as f:
            stamp = _stamp(p, f, os.fstat(f.fileno()).st_size)
            require(not f.read(1), "正在写入原生记录，请重新核对")
            return stamp
    except (OSError, RuntimeError, TypeError, ValueError):
        raise ValueError("无法固定投递前的原生记录") from None


def _fresh(f, offset, host, records):
    """An old, completed delivery appended again cannot acquire a new lease."""
    if not offset:
        return
    if host == "antigravity":
        f.seek(max(0, offset - _MAX_TAIL))
        previous = _record(f.read(offset - f.tell()).splitlines()[-1])
        prior = previous["step_index"]
        current = records[0]["step_index"]
        require(type(prior) is int and type(current) is int and current > prior, "通知步骤已存在")
        return
    turn = next(
        (
            r["payload"].get("turn_id")
            for r in records
            if r["type"] == "event_msg" and r["payload"].get("type") == "task_started"
        ),
        None,
    )
    require(isinstance(turn, str) and UUID.fullmatch(turn), "没有新轮次")
    f.seek(0)
    target = turn.lower().encode()
    overlap = b""
    while f.tell() < offset:
        chunk = f.read(min(1024 * 1024, offset - f.tell()))
        require(chunk, "投递前记录已截断")
        block = overlap + chunk.lower()
        require(target not in block, "当前轮次在投递前已存在")
        overlap = block[-len(target) :]


def _read(binding):
    p = _path(binding["path"])
    offset = binding["offset"]
    thread = binding["thread"]
    with p.open("rb") as f:
        stamp = _stamp(p, f, offset)
        if {"file_id", "prefix_digest", "prompt_hash"}.intersection(binding):
            require(all(stamp[k] == binding.get(k) for k in stamp), "投递前记录或文件身份变化")
        if binding["host"] == "codex":
            f.seek(0)
            line = f.readline(_MAX_TAIL)
            require(line.endswith(b"\n") and (offset == 0 or offset >= len(line)), "归档头损坏")
            header = _record(line)
            meta = header["payload"]
            require(
                header["type"] == "session_meta"
                and meta["id"] == thread
                and meta.get("session_id", thread) == thread
                and meta.get("originator", "Codex Desktop") == "Codex Desktop"
                and meta.get("model_provider", "openai") == "openai",
                "目标桌面会话不匹配",
            )
            f.seek(max(offset, len(line)))
        else:
            require(
                p.parts[-4:] == (thread, ".system_generated", "logs", "transcript.jsonl"),
                "反重力记录与目标会话不符",
            )
        raw = f.read(_MAX_TAIL + 1)
        require(len(raw) <= _MAX_TAIL and raw.endswith(b"\n"), "投递后记录缺失、超限或截断")
        end = f.tell()
        records = [_record(line) for line in raw.splitlines()]
        _fresh(f, offset, binding["host"], records)
        require(
            records
            and os.path.samestat(os.fstat(f.fileno()), p.stat())
            and end == p.stat().st_size,
            "投递后记录仍在变化",
        )
    return records


def _receipt(value):
    """Only parse bounded successful tool replies. Never search arguments or intermediate text."""
    if not isinstance(value, str):
        return set()
    # Antigravity run_command puts execution metadata before the JSON output.
    value = value.replace("\r\n", "\n").strip()
    if not value.startswith("{"):
        pos = re.search(r"(?m)^Command output[^\n]*\n(?=\s*\{)", value)
        if not pos:
            return set()
        value = value[pos.end() :]
    try:
        obj = json.loads(value, object_pairs_hook=_unique)
    except json.JSONDecodeError:
        return set()
    if type(obj) is not dict or obj.get("status") not in ("stored", "duplicate"):
        return set()
    candidate = obj.get("candidate")
    require(isinstance(candidate, str) and _SHA.fullmatch(candidate), "工具候选摘要无效")
    return {candidate}


def _codex(binding, prompt, records, *, interrupt=False):
    thread, source = binding["thread"], binding["source"]
    require(
        isinstance(source, str)
        and UUID.fullmatch(source)
        and source.casefold() != thread.casefold(),
        "必须指定独立的委派来源",
    )
    turn = final = None
    notified = ended = False
    proofs = set()
    for row in records:
        kind, data = row["type"], row["payload"]
        require(
            kind != "session_meta"
            and type(data) is dict
            and data.get("thread_id", thread) == thread,
            "归档会话变化",
        )
        if kind == "turn_context":
            require(turn and data.get("turn_id") == turn and not ended, "轮次上下文不一致")
        if kind != "event_msg":
            continue
        key = data["type"]
        if key == "task_started":
            value = data.get("turn_id")
            require(
                turn is None and isinstance(value, str) and UUID.fullmatch(value), "通知轮次不唯一"
            )
            turn = value
            continue
        require("turn_id" not in data or (turn and data["turn_id"] == turn), "事件轮次不匹配")
        if key == "turn_aborted":
            require(
                interrupt
                and notified
                and not ended
                and data.get("turn_id") == turn
                and data.get("reason") == "interrupted",
                "未收到本轮原生中断",
            )
            ended = True
            continue
        require(key not in ("error", "stream_error"), "原生轮次报错")
        if key == "task_complete":
            require(
                not interrupt
                and notified
                and not ended
                and data.get("turn_id") == turn
                and data.get("error") is None,
                "原生轮次未正常结束",
            )
            last = data.get("last_agent_message")
            if last is not None:
                require(
                    isinstance(last, str) and (final is None or last == final), "原窗末条回复冲突"
                )
                final = last
            ended = True
            continue
        if key != "item_completed":
            continue
        require(
            turn and data.get("thread_id") == thread and data.get("turn_id") == turn and not ended,
            "工具记录与投递轮次不符",
        )
        item = data["item"]
        name = item["type"]
        require(name != "UserMessage", "通知轮次夹有其他用户输入")
        if name == "FunctionCallOutput" and item.get("kind") == "delegation":
            require(
                not notified
                and (
                    _matches(data, prompt, False, source)
                    or _matches(data, escape(prompt), False, source)
                ),
                "投递内容、来源或次数不符",
            )
            notified = True
        elif name == "CommandExecution":
            require(notified and final is None, "工具不属于本次通知")
            if (
                item.get("status") == "completed"
                and type(item.get("exit_code")) is int
                and item["exit_code"] == 0
            ):
                proofs.update(_receipt(item.get("aggregated_output")))
        elif name == "AgentMessage":
            require(notified and final is None, "回复与通知次序不符")
            if item.get("phase") == "final_answer":
                require(
                    all(part.get("type") in ("Text", "text") for part in item["content"]),
                    "模型结束消息格式未知",
                )
                final = "".join(part["text"] for part in item["content"])
    require(notified, "未见当前源向指定会话投递")
    return turn, ended, proofs, final


def _antigravity(binding, prompt, records):
    from pull05.agy_continue import _PREAMBLE, _restart_notice

    pattern = (
        r"(?:" + re.escape(_PREAMBLE) + r")?<SYSTEM_MESSAGE>\n"
        r"\[Message\] timestamp=\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ sender=system "
        r"priority=MESSAGE_PRIORITY_HIGH content=" + re.escape(prompt) + r"\n</SYSTEM_MESSAGE>"
    )
    delivered = previous = final = None
    proofs = set()
    pending = []
    for r in records:
        i, kind = r["step_index"], r["type"]
        require(
            all(
                r.get(k, binding["thread"]) == binding["thread"]
                for k in (
                    "conversationId",
                    "rootConversationId",
                    "conversation_id",
                    "root_conversation_id",
                )
            ),
            "系统消息来自其他对话",
        )
        require(
            type(i) is int
            and i >= 0
            and (previous is None or i == previous + 1)
            and final is None
            and r.get("status") == "DONE",
            "步骤中断、缺失或存在其他轮次",
        )
        previous = i
        if kind == "SYSTEM_MESSAGE":
            text = r["content"]
            require(r["source"] == "SYSTEM" and isinstance(text, str), "反重力系统消息来源无效")
            if _restart_notice(r, text, delivered):
                continue
            require(
                delivered is None
                and text.count("[Message]") == 1
                and re.fullmatch(pattern, text.rstrip()),
                "系统通知来源、优先级或内容不符",
            )
            delivered = i
            continue
        # The host may separately truncate thinking. We never use it as evidence.
        require(
            delivered is not None
            and r.get("source") == "MODEL"
            and r.get("truncated_fields", []) in ([], ["thinking"]),
            "存在非本轮模型步骤或截断记录",
        )
        if kind == "PLANNER_RESPONSE":
            require(not pending, "上一条工具调用未结束")
            calls = r.get("tool_calls", [])
            require(type(calls) is list, "模型工具记录无效")
            pending = [c["name"] for c in calls]
            if not calls:
                final = r.get("content")
                require(isinstance(final, str) and final.strip(), "原生轮次缺少结束答复")
        elif kind == "GENERIC":
            require(pending, "工具结果无对应调用")
            call = pending.pop(0)
            if call == "run_command" and type(r.get("exit_code")) is int and r["exit_code"] == 0:
                proofs.update(_receipt(r.get("content")))
        else:
            raise ValueError("存在其他输入或不明的反重力步骤")
    require(delivered is not None, "未见指定反重力系统通知")
    return "step-" + str(delivered), final is not None, proofs, final


def _check(binding, prompt, candidate, *, complete, interrupt=False):
    try:
        require(
            type(binding) is dict
            and binding["host"] in ("codex", "antigravity")
            and isinstance(binding["thread"], str)
            and UUID.fullmatch(binding["thread"])
            and isinstance(prompt, str)
            and prompt
            and prompt == prompt.strip(),
            "绑定或通知无效",
        )
        if "prompt_hash" in binding:
            require(binding["prompt_hash"] == digest(prompt), "通知与本地固定内容不一致")
        if candidate is not None:
            require(
                isinstance(candidate, str)
                and _SHA.fullmatch(candidate)
                and candidate not in prompt,
                "候选摘要无效",
            )
        records = _read(binding)
        if binding["host"] == "codex":
            turn, ended, proofs, final = _codex(binding, prompt, records, interrupt=interrupt)
        else:
            turn, ended, proofs, final = _antigravity(binding, prompt, records)
        require(
            binding.get("turn", turn) == turn and ended == complete, "轮次不一致或未处于所需状态"
        )
        if candidate is not None:
            hashes = set(_DIGEST.findall(final or ""))
            require((proofs | hashes) == {candidate}, "原生工具回执和最终答复未证明唯一候选")
        return turn
    except (OSError, KeyError, IndexError, TypeError, AttributeError, RuntimeError, ValueError):
        raise ValueError("原生记录不足或冲突，保留状态待对账") from None


def observe(binding, prompt, candidate=None):
    """Return the active notification, or the normally finished candidate-bearing turn."""
    return _check(binding, prompt, candidate, complete=candidate is not None)


def completed(binding, prompt):
    """Diagnostic only: uniquely notified and ended. Never proves a candidate."""
    return _check(binding, prompt, None, complete=True)


def interrupted_receipt(binding, prompt, candidate):
    """A resumed, already stored candidate must have its own original tool receipt."""
    codex = binding["host"] == "codex"
    return _check(binding, prompt, candidate, complete=codex, interrupt=codex)


def interruption(binding, prompt):
    """Codex requires an actual interruption. AG requires a scoped USER_CANCELED hook first.

    For Antigravity this is only the caller's attribution check. Lack of activity
    or a still-open step is never itself a cancellation signal.
    """
    try:
        codex = binding.get("host") == "codex"
        return _check(binding, prompt, None, complete=codex, interrupt=True)
    except (AttributeError, ValueError):
        return None
