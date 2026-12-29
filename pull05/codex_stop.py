"""Read a bound Codex rollout without reading its message history into the broker."""

import json
import os
import re
from pathlib import Path

from pull05.delivery import (
    UUID,
    notice,
    probe_notice,
    second_reading,
    desktop_followup,
    desktop_reading,
)


def resolve(thread, root=None):
    """Resolve exactly one rollout under CODEX_HOME; never guess between copies."""
    if not isinstance(thread, str) or not UUID.fullmatch(thread):
        raise ValueError("需要绑定的 Codex 会话 UUID")
    home = Path(
        root if root is not None else os.environ.get("CODEX_HOME") or Path.home() / ".codex"
    )
    home = home.resolve(strict=True)
    matches = []
    for folder in ("sessions", "archived_sessions"):
        for path in (home / folder).rglob("rollout-*-" + thread + ".jsonl"):
            if path.is_file() and path.resolve(strict=True) == path:
                matches.append(path)
    if len(matches) != 1:
        raise ValueError("目标 Codex 会话归档缺失或不唯一")
    return matches[0]


def _record(line):
    record = json.loads(line)
    if (
        not isinstance(record, dict)
        or not isinstance(record.get("type"), str)
        or not isinstance(record.get("payload"), dict)
    ):
        raise ValueError("Codex 事件损坏")
    return record["type"], record["payload"]


def sample(path, thread, event, offset, *, continuation=False):
    """Match only an identified UserMessage on a turn started after the byte fence."""
    _, stopped = _scan(path, thread, event, offset, continuation=continuation)
    if stopped:
        return {"source": "codex.turn_aborted", "turn": stopped, "reason": "interrupted"}
    return None


def bound_turn(path, thread, event, offset, *, continuation=False, desktop_source=None):
    """Identify the unique pending or interrupted notice. This never attests a hook."""
    current, stopped = _scan(
        path, thread, event, offset, continuation=continuation, desktop_source=desktop_source
    )
    if desktop_source is not None:
        return current  # Never claim a desktop message after the turn was stopped.
    return current or stopped


def interrupt(path, thread, event, offset, payload, *, continuation=False):
    """Accept the native Interrupt hook only while its one notified turn is live."""
    if (
        not isinstance(payload, dict)
        or payload.get("hook_event_name") != "Interrupt"
        or payload.get("session_id") != thread
    ):
        return None
    turn = payload.get("turn_id")
    if not isinstance(turn, str) or not turn.strip() or turn != turn.strip():
        return None
    try:
        current, _ = _scan(path, thread, event, offset, continuation=continuation)
        if current == turn:
            return {"source": "codex.Interrupt", "turn": turn, "reason": "interrupted"}
        return None
    except (ValueError, OSError):
        # A hook alone cannot prove a match if its bound archive is unavailable.
        return None


def _matches(data, expected, continuation, desktop_source=None):
    # A response_item alone has no turn id. Check the host's typed event instead.
    item = data.get("item")
    if not isinstance(item, dict):
        raise ValueError("Codex 消息损坏")
    if (
        (continuation or desktop_source is not None)
        and item.get("type") == "FunctionCallOutput"
        and item.get("name") == "send_message_to_thread"
        and item.get("namespace") == "codex_app"
        and item.get("kind") == "delegation"
    ):
        source = UUID.pattern if desktop_source is None else re.escape(desktop_source)
        pattern = (
            r"<codex_delegation>\s+<source_thread_id>"
            + source
            + r"</source_thread_id>\s+<input>"
            + re.escape(expected)
            + r"</input>\s+</codex_delegation>"
        )
        output = item.get("output")
        return isinstance(output, str) and re.fullmatch(pattern, output) is not None
    if desktop_source is not None:
        return False
    content = item.get("content")
    return (
        item.get("type") == "UserMessage"
        and isinstance(content, list)
        and len(content) == 1
        and isinstance(content[0], dict)
        and content[0].get("type") == "text"
        and content[0].get("text") == expected
    )


def _scan(path, thread, event, offset, *, continuation, desktop_source=None):
    """Return (live turn, interrupted turn). Never substitute a later unrelated turn."""
    if not isinstance(thread, str) or not UUID.fullmatch(thread):
        raise ValueError("需要绑定的 Codex 会话 UUID")
    if desktop_source is not None and (
        continuation not in (False, "review")
        or not isinstance(desktop_source, str)
        or not UUID.fullmatch(desktop_source)
        or desktop_source == thread
    ):
        raise ValueError("原生定向消息的来源无效")
    expected = (
        second_reading(event)
        if continuation == "review"
        else probe_notice(event)
        if continuation
        else notice(event)
    )
    if desktop_source and continuation == "review":
        expected = desktop_reading(event)
    with Path(path).open("rb") as stream:
        header, meta = _record(stream.readline())
        if header != "session_meta" or meta.get("id") != thread:
            raise ValueError("归档与绑定会话不符")
        start = stream.tell()
        if type(offset) is not int or not 0 <= offset <= stream.seek(0, os.SEEK_END):
            raise ValueError("Codex 归档字节偏移失效")
        stream.seek(max(start, offset) - 1)
        if stream.read(1) != b"\n":
            stream.readline()  # A row that started before delivery is out of scope.
        active, notified, stopped = None, None, None
        prior = None
        for line in stream:
            if not line.endswith(b"\n"):
                break  # Writer may still be appending a UTF-8 record.
            kind, data = _record(line)
            if kind != "event_msg" or data.get("thread_id", thread) != thread:
                continue
            key, turn = data.get("type"), data.get("turn_id")
            if key == "task_started":
                if desktop_source and active:
                    return None, None
                if notified and not stopped:
                    return None, None  # Superseded live turn, no matched stop.
                active = turn if isinstance(turn, str) and turn and turn.strip() == turn else None
            elif key == "item_completed" and data.get("thread_id") == thread:
                if _matches(data, expected, continuation, desktop_source):
                    if notified or not active or turn != active:
                        return None, None
                    notified = active
            elif key in ("turn_aborted", "task_complete"):
                if notified and not stopped:
                    if (
                        desktop_source
                        and not continuation
                        and key == "task_complete"
                        and turn == notified
                        and prior is None
                        and UUID.fullmatch(turn)
                    ):
                        # The first notification ended without a claim. Only an exact
                        # clarification from that same source on the very next turn can bind.
                        prior, expected = turn, desktop_followup(turn)
                        active, notified = None, None
                        continue
                    if (
                        turn != notified
                        or key != "turn_aborted"
                        or data.get("reason") != "interrupted"
                    ):
                        return None, None
                    # Keep scanning for duplicates, even if a later turn has started.
                    stopped = notified
                if desktop_source and not notified:
                    return None, None
                if turn == active:
                    active = None
        if prior and notified == prior:
            return None, None
        return (None, stopped) if stopped else (notified, None)
