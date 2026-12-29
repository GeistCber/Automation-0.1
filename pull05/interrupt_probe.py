"""Isolated Codex Interrupt experiment. No rollout scanning or task delivery."""

import os
import sys
import time


def require(ok, code):
    if not ok:
        raise ValueError(code)


def pinned(path, *, directory=False):
    from pathlib import Path

    path = Path(path)
    require(path.is_absolute() and path.resolve() == path, "path")
    if directory:
        require(path.is_dir(), "directory")
    elif path.exists():
        require(path.is_file() and path.stat().st_nlink == 1, "file")
    return path


def registry(root, create=False):
    import sqlite3

    file = pinned(pinned(root, directory=True) / "binding.sqlite3")
    mode = "rwc" if create else "rw"
    return sqlite3.connect(file.as_uri() + "?mode=" + mode, uri=True, timeout=0.4)


def instance(root, slot, event):
    import re

    require(slot in ("fresh", "reopened", "dual"), "slot")
    require(isinstance(event, str) and re.fullmatch("[0-9a-f]{32}", event), "event")
    home = pinned(root / slot, directory=True)
    file = pinned(home / ("native05-" + event + ".sqlite3"))
    require(file.exists(), "missing")
    return file


def metadata(file):
    import sqlite3
    import json
    from contextlib import closing

    with closing(sqlite3.connect(file.as_uri() + "?mode=ro", uri=True, timeout=0.4)) as db:
        return json.loads(db.execute("SELECT body FROM binding WHERE one=1").fetchone()[0])


def bind(root, slot, project, thread, event, generation):
    from contextlib import closing
    from pull05.delivery import UUID

    root = pinned(root, directory=True)
    project = pinned(project, directory=True)
    profile = pinned(os.environ["CODEX_HOME"], directory=True)
    require(UUID.fullmatch(thread) and type(generation) is int and generation > 0, "identity")
    with closing(registry(root, True)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("""CREATE TABLE IF NOT EXISTS active(
            id INTEGER PRIMARY KEY CHECK(id=1), slot TEXT, project TEXT, profile TEXT,
            thread TEXT, event TEXT, generation INTEGER, expires REAL)""")
        require(not db.execute("SELECT 1 FROM active").fetchone(), "already_bound")
        m = metadata(instance(root, slot, event))
        require(
            (m["host"], m["thread"], m["event"], m["generation"])
            == ("codex", thread, event, generation),
            "identity",
        )
        require(
            m["phase"] == "ready"
            and m["notify"] == "pending"
            and not m["claims"]
            and not m["lease"],
            "not_ready",
        )
        db.execute(
            "INSERT INTO active VALUES(1,?,?,?,?,?,?,?)",
            (slot, str(project), str(profile), thread, event, generation, time.time() + 1800),
        )


def unbind(root, event):
    from contextlib import closing

    with closing(registry(root)) as db, db:
        require(
            db.execute("DELETE FROM active WHERE id=1 AND event=?", (event,)).rowcount == 1,
            "different_binding",
        )


def same_transcript(value, expected):
    """Accept the exact pinned file, including its Windows extended drive spelling."""
    from pathlib import Path

    if not isinstance(value, str) or not value:
        return False
    candidate = Path(value)
    if not candidate.is_absolute():
        return False
    # Check spelling before touching an untrusted path. Do not follow arbitrary aliases.
    spelling = candidate
    if os.name == "nt" and str(candidate).startswith("\\\\?\\"):
        spelling = Path(str(candidate)[4:])
        if not spelling.is_absolute() or len(spelling.drive) != 2 or spelling.drive[1] != ":":
            return False
    if spelling != expected:
        return False
    try:
        return (
            expected.resolve(strict=True) == expected
            and expected.is_file()
            and expected.stat().st_nlink == 1
            and expected.samefile(candidate)
        )
    except (OSError, ValueError):
        return False


def dispatch(root, data, received, mark):
    from contextlib import closing
    from hashlib import sha256
    from pathlib import Path

    require(isinstance(data, dict) and data.get("hook_event_name") == "Interrupt", "event_kind")
    turn = data.get("turn_id")
    require(isinstance(turn, str) and turn.strip() and turn == turn.strip(), "turn_empty")
    if not (root / "binding.sqlite3").exists():
        raise ValueError("unbound")
    with closing(registry(root)) as db, db:
        # Serialize bind/unbind through the broker commit. No receipt can switch cases.
        db.execute("BEGIN IMMEDIATE")
        rows = db.execute(
            "SELECT slot,project,profile,thread,event,generation,expires FROM active"
        ).fetchall()
        require(len(rows) == 1, "unbound")
        slot, project, profile, thread, event, generation, expires = rows[0]
        require(received <= expires, "expired")
        require(data.get("session_id") == thread, "session")
        require(
            isinstance(data.get("cwd"), str)
            and Path(data["cwd"]).is_absolute()
            and Path(data["cwd"]).resolve() == Path(project),
            "project",
        )
        profile = pinned(profile, directory=True)
        require(
            os.environ.get("CODEX_HOME") and Path(os.environ["CODEX_HOME"]).resolve() == profile,
            "profile",
        )
        file = instance(root, slot, event)
        m = metadata(file)
        w = m.get("watch", {})
        require(
            m["host"] == w.get("host") == "codex"
            and m["thread"] == w.get("thread") == thread
            and m["event"] == event,
            "binding",
        )
        require(m["generation"] == w.get("generation") == generation, "generation")
        require(
            w.get("review_only") is True
            and w.get("channel") == ("dual" if slot == "dual" else "hook"),
            "channel",
        )
        require(w.get("turn") == turn, "turn")
        # Check the path stored during arm; never read a terminal event from that file.
        path = Path(w["path"])
        require(
            path.is_relative_to(profile / "sessions")
            and path.resolve() == path
            and path.name.endswith("-" + thread + ".jsonl"),
            "archive",
        )
        transcript_form = "not_provided"
        if data.get("transcript_path") is not None:
            require(same_transcript(data["transcript_path"], path), "transcript")
            # Only record which form passed. Never log a path or the input object.
            transcript_form = (
                "extended_drive"
                if os.name == "nt" and str(Path(data["transcript_path"])).startswith("\\\\?\\")
                else "ordinary"
            )
        previous = m.get("stop", {}).get("proof", {})
        replay = (
            m["phase"] == "paused"
            and previous.get("turn") == turn
            and previous.get("source") in ("codex.Interrupt", "codex.turn_aborted")
        )
        require(replay or (m["phase"] in ("claimed", "confirmed") and m["lease"]), "phase")

        def tag(value: str) -> str:
            return sha256(value.encode()).hexdigest()[:12]

        mark(
            "matched",
            thread=tag(thread),
            event=tag(event),
            turn=tag(turn),
            generation=generation,
            transcript_form=transcript_form,
        )
        from automation.stop_binding import stop_broker

        with stop_broker(file.parent, event) as b:
            mark("committing")
            changed = b.native_stop(
                thread,
                generation,
                dict(source="codex.Interrupt", turn=turn, reason="interrupted", received=received),
            )
            mark("committed" if changed else "duplicate")


def listen(root):
    received = time.time()
    import json
    from pathlib import Path

    run = os.urandom(8).hex()
    root = pinned(root, directory=True)
    dest = pinned(root / "entry.jsonl")

    def mark(stage, **fields):
        line = json.dumps(dict(at=time.time(), run=run, stage=stage, **fields)) + "\n"
        with dest.open("ab") as f:
            f.write(line.encode("ascii"))
            f.flush()
            os.fsync(f.fileno())

    mark("entry")
    code = 0
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
        raw = sys.stdin.buffer.read(1024 * 1024 + 1)
        require(len(raw) <= 1024 * 1024, "too_large")
        data = json.loads(raw)
        mark("parsed")
        dispatch(root, data, received, mark)
    except json.JSONDecodeError:
        mark("rejected", reason="json")
    except ValueError as e:
        # Never include exception text from the OS, SQLite, broker or input.
        allowed = (
            "path",
            "directory",
            "file",
            "slot",
            "event",
            "missing",
            "event_kind",
            "turn_empty",
            "unbound",
            "expired",
            "session",
            "project",
            "profile",
            "binding",
            "generation",
            "channel",
            "turn",
            "archive",
            "transcript",
            "phase",
            "too_large",
        )
        if str(e) in allowed:
            mark("rejected", reason=str(e))
        else:
            mark("error", reason="validation")
            code = 1
    except Exception:
        mark("error", reason="runtime")
        code = 1
    mark("exit", code=code)
    return code


if __name__ == "__main__":
    try:
        action, root, *args = sys.argv[1:]
        if action == "listen" and not args:
            sys.exit(listen(root))
        if action == "bind":
            from pathlib import Path

            sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
            slot, project, thread, event, generation = args
            bind(root, slot, project, thread, event, int(generation))
        elif action == "unbind":
            unbind(root, *args)
        else:
            sys.exit(2)
    except Exception:
        sys.exit(1)
