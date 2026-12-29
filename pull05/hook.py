"""One scoped, passive command hook. No stdout, no stored input, no model calls."""

import json
from pathlib import Path
import sys
import time


def specification(home, meta, *, executable=None):
    """Print a single host-specific snippet for review, never install it."""
    import subprocess
    from kernel03.graph import require

    host = meta["host"]
    w = meta.get("watch", {})
    unchanged = (
        host == "antigravity"
        and meta["notify"] == "sidecar_queued"
        and meta["claims"] == 0
        and not meta.get("lease")
        and w.get("probe_seconds") == 180
        and w.get("thread") == meta["thread"]
        and w.get("generation") == meta["generation"]
    )
    reread = (
        host == "antigravity"
        and meta["phase"] == "confirmed"
        and meta["claims"] == 1
        and meta.get("lease")
        and meta.get("clarification_attempted")
        and w.get("agy_continuation")
        and w.get("thread") == meta["thread"]
        and w.get("generation") == meta["generation"]
        and (
            "agy_reread" not in w
            or (w["agy_reread"].get("turn") and not w.get("agy_alignment", {}).get("sent_at"))
        )
        and not meta.get("stop")
        and not meta.get("candidate")
    )
    queue_ready = (
        meta.get("schedule_attempt")
        and meta["notify"] == "mailbox"
        and not meta.get("native_link")
        and not meta.get("lease")
    )
    require(
        (meta["phase"] == "ready" and (meta["notify"] == "pending" or unchanged or queue_ready))
        or reread,
        "仅允许投递前绑定或重印原反重力测试单的专用配置",
    )
    cmd = subprocess.list2cmdline(
        [
            executable or sys.executable,
            "-I",
            "-S",
            "-B",
            "-X",
            "utf8",
            str(Path(__file__).resolve()),
            host,
            meta["thread"],
            str(home),
            meta["event"],
            str(meta["generation"]),
        ]
    )
    handler = {"type": "command", "command": cmd, "timeout": 3 if host == "codex" else 5}
    if host == "codex":
        return {"hooks": {"Interrupt": [{"hooks": [handler]}]}}
    return {"automation05-stop-" + meta["event"][:8]: {"Stop": [handler]}}


def registered_stop(home, meta):
    """Check the exact user-level entry for the workspace-less test conversation only."""
    from pull05.mcp import _unique

    path = Path.home() / ".gemini" / "config" / "hooks.json"
    if meta["host"] != "antigravity" or not path.is_file():
        return False
    try:
        if path.resolve() != path or path.stat().st_nlink != 1:
            return False
        entries = json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=_unique)
        snap = dict(meta)
        link = snap.pop("native_link", {})
        spec = specification(home, snap, executable=link.get("hook_python"))
        name, expected = next(iter(spec.items()))
        return type(entries) is dict and entries.get(name) == expected
    except (OSError, ValueError, RuntimeError):
        return False


def scoped(data, host, thread):
    if not isinstance(data, dict):
        return False
    if host == "antigravity":
        return (
            data.get("conversationId") == thread == data.get("rootConversationId")
            and data.get("hookEventName") == "Stop"
        )
    return (
        host == "codex"
        and data.get("session_id") == thread
        and data.get("hook_event_name") == "Interrupt"
    )


def ag_turn(path, offset, event):
    """One new Sidecar message on a pinned transcript, no other user turn."""
    from pull05.delivery import notice

    expected = (
        " sender=system priority=MESSAGE_PRIORITY_HIGH content="
        + notice(event)
        + "\n</SYSTEM_MESSAGE>"
    )
    match = None
    with path.open("rb") as f:
        if not 0 <= offset <= f.seek(0, 2):
            return None
        if offset:
            f.seek(offset - 1)
            if f.read(1) != b"\n":
                return None
        for line in f:
            if not line.endswith(b"\n"):
                return None
            step = json.loads(line)
            if step.get("type") == "USER_INPUT":
                return None
            if step.get("type") != "SYSTEM_MESSAGE":
                continue
            body = step.get("content", "")
            if "\n[Message] " not in body:
                continue
            idx = step.get("step_index")
            if match is not None or not body.rstrip().endswith(expected) or type(idx) is not int:
                return None
            match = "step-" + str(idx)
    return match


def process(home, host, thread, event, generation, data, received):
    if not scoped(data, host, thread):
        return
    from contextlib import closing
    from pull05.broker import Broker
    from pull05.codex_stop import interrupt

    with closing(Broker(home, event)) as b:
        m = b.meta()
        if (m["host"], m["thread"], m["generation"]) != (host, thread, generation):
            return
        w = m.get("watch", {})
        if host == "antigravity":
            reason = data.get("terminationReason")
            idle = data.get("fullyIdle")
            if type(idle) is not bool:
                return
            if (
                reason != "USER_CANCELED"
                and m["phase"] == "ready"
                and m["notify"] == "pending"
                and not w
            ):
                # A preflight on this test conversation proves the hook was loaded.
                with b.transaction() as current:
                    if current == m:
                        b.log("hook_control", normal=reason == "NO_TOOL_CALL", fully_idle=idle)
                return
        if (w.get("host"), w.get("thread"), w.get("generation")) != (host, thread, generation):
            return
        duplicate = (
            host == "codex"
            and m["phase"] == "paused"
            and w.get("channel") in ("dual", "bridge")
            and m["stop"]["proof"].get("source") == "codex.turn_aborted"
        )
        early = (
            host == "antigravity"
            and w.get("channel") == "bridge"
            and m["phase"] == "ready"
            and m.get("native_link", {}).get("attempted")
            and reason == "USER_CANCELED"
        )
        if not (duplicate or early) and m["phase"] not in (
            "claiming",
            "claimed",
            "confirmed",
            "submitted",
        ):
            return
        path = Path(w["path"])
        if host == "codex":
            if w.get("channel") in ("hook", "dual", "bridge"):
                # The turn was bound during claim. Never read a terminal event on the hook path.
                if not w.get("turn") or data.get("turn_id") != w["turn"]:
                    return
                proof = {"source": "codex.Interrupt", "turn": w["turn"], "reason": "interrupted"}
            else:
                proof = interrupt(
                    path,
                    thread,
                    event,
                    w["offset"],
                    data,
                    continuation=w.get("continuation", False),
                )
        else:
            if Path(data.get("transcriptPath", "")).expanduser().resolve() != path:
                return
            if w.get("channel") == "bridge":
                from pull05.bridge import _bound
                from pull05.native_proof import interruption, completed

                try:
                    link, prompt = _bound(b, m)
                    turn = (
                        interruption(link, prompt)
                        if reason == "USER_CANCELED"
                        else completed(link, prompt)
                    )
                    if turn != w.get("turn"):
                        turn = None
                except ValueError:
                    turn = None
            elif w.get("agy_continuation"):
                from pull05.agy_continue import continuation_turn

                turn = continuation_turn(path, w, event)
            else:
                turn = ag_turn(path, w["offset"], event)
            if reason != "USER_CANCELED":
                # Distinguish a normal callback from a missing hook. Do not retain arbitrary text.
                if turn and reason in ("NO_TOOL_CALL", "ERROR", "MAX_TOKEN_BUDGET_EXCEEDED"):
                    with b.transaction() as current:
                        if current == m:
                            b.log(
                                "hook_observed",
                                source="antigravity.Stop",
                                received=received,
                                turn=turn,
                                generation=generation,
                                fully_idle=idle,
                                reason=reason,
                            )
                return
            extra = w.get("agy_alignment", w.get("agy_reread"))
            if extra and extra.get("turn") != turn:
                turn = None
            if not turn:
                # A scoped cancellation with ambiguous attribution cannot authorize redispatch.
                with b.transaction() as current:
                    if current.get("watch") == w and (
                        current["phase"] in ("claiming", "claimed", "confirmed", "submitted")
                        or (early and current == m)
                    ):
                        b._hold(current, "reconcile_cancel")
                        b.log(
                            "needs_reconciliation", source="antigravity.Stop", generation=generation
                        )
                return
            proof = {
                "source": "antigravity.Stop",
                "turn": turn,
                "reason": "USER_CANCELED",
                "fully_idle": idle,
            }
        if proof:
            proof["received"] = received
            return b.native_stop(thread, generation, proof)


def main():
    received = time.time()
    host, thread, *cases = sys.argv[1:]
    data = json.load(sys.stdin)
    if not scoped(data, host, thread):
        return
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    if len(cases) != 3 and not (host == "codex" and len(cases) == 6):
        raise ValueError("invalid case binding")
    for i in range(0, len(cases), 3):
        home, event, generation = cases[i : i + 3]
        process(Path(home), host, thread, event, int(generation), data, received)


if __name__ == "__main__":
    try:
        main()
    except Exception:
        # Never emit input, exception details or an instruction to continue.
        sys.exit(1)
