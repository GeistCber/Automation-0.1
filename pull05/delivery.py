"""Durable notifications. Only opaque event ids may leave the outbox."""

import json
import re
import socket
import sqlite3
import subprocess
import sys
import time
from pathlib import Path
from contextlib import closing

# The dedicated Sidecar can be launched by absolute script path from a copy.
if __name__ == "__main__" and not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

# Re-export the historical message helpers used by older host bindings.
from pull05.messages import (
    UUID,
    TITLE,
    desktop_followup as desktop_followup,
    desktop_reading as desktop_reading,
    notice,
    primer,
    probe_notice as probe_notice,
    second_reading,
    stop_primer,
)


def codex_queue(thread, event, cwd, exe="codex", *, reading=False):
    if not UUID.fullmatch(thread):
        raise ValueError("必须使用已绑定的线程 UUID")
    message = second_reading(event) if reading else notice(event)
    proc = subprocess.run(
        [exe, "queue", "--thread", thread, "--message", message, "--resume"],
        cwd=cwd,
        capture_output=True,
        timeout=40,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    return {
        "exit": proc.returncode,
        "warning": bool(proc.stderr.strip()),
        "status": "queued_unconfirmed" if not proc.returncode else "failed",
    }


def channel(home):
    db = sqlite3.connect(home / "sidecar05.sqlite3", timeout=5)
    db.execute(
        "CREATE TABLE IF NOT EXISTS app (id INTEGER PRIMARY KEY CHECK(id=1),"
        "thread TEXT,port INT,phase TEXT)"
    )
    db.execute("CREATE TABLE IF NOT EXISTS notices (event TEXT PRIMARY KEY,status TEXT)")
    return db


def bind_existing(home, thread):
    """A new test directory needs only the existing channel identity, never its old outbox."""
    if not UUID.fullmatch(thread):
        raise ValueError("会话无效")
    with closing(channel(home)) as db, db:
        db.execute("INSERT INTO app VALUES(1,?,0,'stopped')", (thread,))


def require_listener(home: Path, thread: str) -> None:
    """Fail closed if the read-only Sidecar binding is absent or no longer listening."""
    from kernel03.graph import require

    with closing(
        sqlite3.connect((home / "sidecar05.sqlite3").as_uri() + "?mode=ro", uri=True)
    ) as db:
        require(
            db.execute("SELECT thread,phase FROM app").fetchone() == (thread, "listening"),
            "专用会话未绑定",
        )


def signal(home, event, *, generation=1):
    if event.startswith("native/"):
        if not re.fullmatch(r"native/[a-f0-9]{32}/[1-9][0-9]*", event) or generation != 1:
            raise ValueError("原生通知标识无效")
    elif event.startswith(("continue/", "reread/", "alignment/")):
        notice(event.split("/", 1)[1])
        if generation != 1:
            raise ValueError("原单补充不能重投")
    elif event not in ("quit", "inspect", "stop-primer"):
        notice(event)
    with closing(channel(home)) as db:
        thread, port, phase = db.execute("SELECT thread,port,phase FROM app").fetchone()
        if not thread or phase != "listening":
            raise ValueError("专用 Sidecar 未就绪")
        with db:
            if generation > 1:
                # Only the operator can rearm a previous, resolved notification.
                db.execute(
                    "UPDATE notices SET status='pending' WHERE event=? "
                    "AND status IN ('sent_unconfirmed','failed')",
                    (event,),
                )
            db.execute("INSERT OR IGNORE INTO notices VALUES(?, 'pending')", (event,))
        with closing(socket.socket(socket.AF_INET, socket.SOCK_DGRAM)) as sock:
            sock.sendto(b"wake", ("127.0.0.1", port))
        return db.execute("SELECT status FROM notices WHERE event=?", (event,)).fetchone()[0]


def clarification(home, thread, event):
    """A single test clarification. Don't wake a stale outbox after a later restart."""
    from pull05.agy_continue import continuation_prompt
    from pull05.broker import Broker
    from kernel03.graph import require

    with closing(Broker(home, event)) as b, b.transaction() as m:
        proof = m.get("watch", {}).get("agy_continuation", {})
        stamp = b.sql.execute(
            "SELECT at FROM delivery WHERE kind='agy_continue_prepared'"
        ).fetchone()
        require(
            stamp
            and 0 <= time.time() - stamp[0] < 120
            and not b.blocked()
            and m["phase"] == "ready"
            and m["claims"] == 0
            and not m["lease"]
            and m["host"] == "antigravity"
            and m["thread"] == thread == proof.get("thread")
            and m["generation"] == proof.get("generation")
            and event == proof.get("event")
            and not m.get("clarification_attempted"),
            "原单已变化或补充指令过期，须核对",
        )
        require(Path(m["watch"]["path"]).stat().st_size == proof["offset"], "原会话出现新活动")
        m["clarification_attempted"] = True
        b.log("clarification_sending", generation=m["generation"])
        return continuation_prompt(event)


def sidecar(home, exe):
    """Started only by the dedicated app Sidecar, never reuses another project's ids."""

    def invoke(*args):
        r = subprocess.run(
            [exe, "agentapi", *args],
            cwd=home,
            capture_output=True,
            timeout=50,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return r.returncode, r.stdout.decode("utf-8", "replace")

    with (
        closing(channel(home)) as db,
        closing(socket.socket(socket.AF_INET, socket.SOCK_DGRAM)) as sock,
    ):
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        with db:
            row = db.execute("SELECT thread,phase FROM app").fetchone()
            if row and (not row[0] or row[1] == "listening"):
                return
            db.execute(
                "INSERT OR REPLACE INTO app VALUES(1,?,?,?)",
                (row[0] if row else None, port, "starting"),
            )
            db.execute("DELETE FROM notices WHERE event='quit'")
        if not row:
            app = Path(__file__).resolve().parents[1] / "automation05.py"
            code, text = invoke(
                "new-conversation", "--title=" + TITLE, primer(home, app, "antigravity")
            )
            ids = set(UUID.findall(text))
            if code or len(ids) != 1:
                with db:
                    db.execute(
                        "UPDATE app SET phase=?",
                        ("unconfirmed:" + str(code) + ":ids=" + str(len(ids)),),
                    )
                return
            thread = ids.pop()
        else:
            thread = row[0]
        with db:
            db.execute("UPDATE app SET phase='listening',thread=?", (thread,))
        end = time.monotonic() + 2400
        try:
            while time.monotonic() < end:
                for (event,) in db.execute(
                    "SELECT event FROM notices WHERE status='pending'"
                ).fetchall():
                    with db:
                        if not db.execute(
                            "UPDATE notices SET status='sending' "
                            "WHERE event=? AND status='pending'",
                            (event,),
                        ).rowcount:
                            continue
                    if event == "quit":
                        with db:
                            db.execute("UPDATE notices SET status='stopped' WHERE event='quit'")
                        return
                    if event.startswith("native/"):
                        from pull05.bridge import consume

                        try:
                            prompt = consume(home, thread, event)
                        except (ValueError, RuntimeError, OSError, sqlite3.Error, KeyError):
                            status = "reconcile"
                        else:
                            code, _ = invoke("send-message", thread, prompt)
                            status = "sent_unconfirmed" if code == 0 else "failed"
                    elif event.startswith(("continue/", "reread/", "alignment/")):
                        try:
                            from pull05.agy_continue import take_reread

                            mode, target = event.split("/", 1)
                            prompt = (
                                clarification(home, thread, target)
                                if mode == "continue"
                                else take_reread(
                                    home, thread, target, alignment=mode == "alignment"
                                )
                            )
                        except (ValueError, RuntimeError, OSError, sqlite3.Error):
                            status = "reconcile"
                        else:
                            code, _ = invoke("send-message", thread, prompt)
                            status = "sent_unconfirmed" if code == 0 else "failed"
                    elif event == "stop-primer":
                        code, _ = invoke("send-message", thread, stop_primer(home))
                        status = "sent_unconfirmed" if code == 0 else "failed"
                    elif event == "inspect":
                        code, raw = invoke("get-conversation-metadata", thread)
                        try:
                            fields = json.loads(raw)
                            status = json.dumps(
                                {
                                    k: v
                                    for k, v in fields.items()
                                    if k
                                    in (
                                        "title",
                                        "status",
                                        "conversationId",
                                        "conversation_id",
                                        "state",
                                        "stepCount",
                                        "step_count",
                                    )
                                },
                                ensure_ascii=False,
                            )
                        except (ValueError, AttributeError):
                            status = "unavailable"
                    else:
                        code, _ = invoke("send-message", thread, notice(event))
                        status = "sent_unconfirmed" if code == 0 else "failed"
                    with db:
                        db.execute("UPDATE notices SET status=? WHERE event=?", (status, event))
                sock.settimeout(max(0.1, end - time.monotonic()))
                try:
                    sock.recvfrom(32)
                except socket.timeout:
                    break
        finally:
            with db:
                db.execute("UPDATE app SET phase='stopped'")


if __name__ == "__main__":
    sidecar(Path(sys.argv[1]).resolve(strict=True), sys.argv[2])
