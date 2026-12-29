"""Read a bound Codex rollout without reading its message history into the broker."""
import json
import os
import re
from pathlib import Path

from pull05.delivery import UUID, notice, probe_notice


def resolve(thread, root=None):
    """Resolve exactly one rollout under CODEX_HOME; never guess between copies."""
    if not isinstance(thread, str) or not UUID.fullmatch(thread):
        raise ValueError("需要绑定的 Codex 会话 UUID")
    home = Path(root if root is not None else os.environ.get("CODEX_HOME") or Path.home()/".codex")
    home = home.resolve(strict=True)
    matches = []
    for folder in ("sessions", "archived_sessions"):
        for path in (home/folder).rglob("rollout-*-"+thread+".jsonl"):
            if path.is_file() and path.resolve(strict=True) == path:
                matches.append(path)
    if len(matches) != 1:
        raise ValueError("目标 Codex 会话归档缺失或不唯一")
    return matches[0]


def _record(line):
    record = json.loads(line)
    if (not isinstance(record, dict) or not isinstance(record.get("type"), str)
            or not isinstance(record.get("payload"), dict)):
        raise ValueError("Codex 事件损坏")
    return record["type"], record["payload"]


def sample(path, thread, event, offset, *, continuation=False):
    """Match only an identified UserMessage on a turn started after the byte fence."""
    return _probe(path, thread, event, offset, hook_turn=None, continuation=continuation)


def interrupt(path, thread, event, offset, payload, *, continuation=False):
    """Accept the native Interrupt hook only while its one notified turn is live."""
    if (not isinstance(payload, dict) or payload.get("hook_event_name") != "Interrupt"
            or payload.get("session_id") != thread):
        return None
    turn = payload.get("turn_id")
    if not isinstance(turn, str) or not turn.strip() or turn != turn.strip():
        return None
    try:
        return _probe(path, thread, event, offset, hook_turn=turn, continuation=continuation)
    except (ValueError, OSError):
        # A hook alone cannot prove a match if its bound archive is unavailable.
        return None


def _probe(path, thread, event, offset, *, hook_turn, continuation=False):
    if not isinstance(thread, str) or not UUID.fullmatch(thread):
        raise ValueError("需要绑定的 Codex 会话 UUID")
    expected = probe_notice(event) if continuation else notice(event)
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
        active, notified, matches = None, False, 0
        for line in stream:
            if not line.endswith(b"\n"):
                break  # Writer may still be appending a UTF-8 record.
            kind, data = _record(line)
            if kind != "event_msg" or data.get("thread_id", thread) != thread:
                continue
            key, turn = data.get("type"), data.get("turn_id")
            if (hook_turn is not None and key in ("turn_aborted", "task_complete")
                    and (turn == hook_turn or not turn)):
                return None  # The hook is stale or the terminal record is ambiguous.
            if key == "task_started":
                active = turn if isinstance(turn, str) and turn.strip() else None
                notified = False
            elif active and turn == active:
                if key == "item_completed":
                    # Codex 0.180 also writes a response_item without a turn id.
                    # Only this typed, thread- and turn-bound record identifies the sender.
                    item = data.get("item")
                    if not isinstance(item, dict):
                        raise ValueError("Codex 消息损坏")
                    if (continuation and item.get("type")=="FunctionCallOutput" and
                            item.get("name")=="send_message_to_thread" and item.get("namespace")=="codex_app"
                            and item.get("kind")=="delegation" and data.get("thread_id")==thread):
                        pattern=(r"<codex_delegation>\s+<source_thread_id>"+UUID.pattern+
                                 r"</source_thread_id>\s+<input>"+re.escape(expected)+r"</input>\s+</codex_delegation>")
                        if re.fullmatch(pattern,item.get("output","")):
                            notified=True
                            matches+=1
                    elif item.get("type") == "UserMessage" and data.get("thread_id") == thread:
                        content = item.get("content")
                        if (isinstance(content, list) and len(content) == 1
                                and isinstance(content[0], dict) and content[0].get("type") == "text"
                                and content[0].get("text") == expected):
                            notified = True
                            matches += 1
                elif key in ("turn_aborted", "task_complete"):
                    if notified and key == "turn_aborted" and data.get("reason") == "interrupted":
                        return {"source":"codex.turn_aborted", "turn":turn, "reason":"interrupted"}
                    active, notified = None, False
        if hook_turn is not None and active == hook_turn and notified and matches == 1:
            return {"source":"codex.Interrupt", "turn":active, "reason":"interrupted"}
    return None
