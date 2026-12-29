"""Serialize wakeups and persist the result of a caller-selected lifecycle policy."""

import json
import os
import re
import sqlite3
import sys
from contextlib import closing
from datetime import datetime, timezone

from .memory import encode, stamp

TERMINAL = ("completed", "needs_review")


def now():
    return datetime.now(timezone.utc)


def report_error(exc):
    # Never persist raw program output, prompts, environment variables or account details.
    code = getattr(exc, "code", None) or str(exc)
    return code if re.fullmatch(r"[a-z_][a-z_0-9]{0,60}", code) else type(exc).__name__


def run_once(journal, binding, factory, quota, census, clock=now, *, controller=None):
    """A write reservation on a SEPARATE journal serializes manual and scheduled wakeups.
    SQLite rollback releases the reservation after a crash. Claims live in the task database.
    """
    if controller is None:
        # Existing 0.2 clients supply no policy. Keep the original trial for them only.
        from extensions import select

        controller = select()
    with closing(sqlite3.connect(journal, timeout=0.5, isolation_level=None)) as db:
        db.execute("CREATE TABLE IF NOT EXISTS wakes (seq INTEGER PRIMARY KEY, body TEXT NOT NULL)")
        try:
            db.execute("BEGIN IMMEDIATE")
        except sqlite3.OperationalError as exc:
            if "locked" in str(exc):
                return {"decision": "busy"}
            raise
        last = db.execute("SELECT seq,body FROM wakes ORDER BY seq DESC LIMIT 1").fetchone()
        prior = json.loads(last[1]) if last else {}
        if prior.get("decision") in TERMINAL:
            return prior
        row = dict(
            seq=last[0] + 1 if last else 1,
            at=stamp(),
            pid=os.getpid(),
            python=sys.executable,
            binding=binding,
            next_read=prior.get("next_read"),
        )
        job = None
        try:
            if prior and prior["binding"] != binding:
                raise ValueError("changed_binding")
            row["controller"] = getattr(controller, "__name__", type(controller).__name__).split(
                "."
            )[-1]
            job = factory()
            row["decision"] = controller.tick(row, prior, job, quota, census, clock)
        except Exception as exc:
            error = row["error"] = report_error(exc)
            if job is not None:
                try:
                    controller.on_error(row, exc, error, job, clock)
                except Exception as nested:
                    row.update(decision="needs_review", recovery_error=report_error(nested))
            row.setdefault("decision", "needs_review")
        row["finished"] = stamp()
        db.execute("INSERT INTO wakes VALUES(?,?)", (row["seq"], encode(row)))
        db.commit()
        return row


def status(journal):
    with closing(sqlite3.connect(journal.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        latest = db.execute("SELECT body FROM wakes ORDER BY seq DESC LIMIT 1").fetchone()
        if not latest:
            return {"decision": "starting"}
        latest = json.loads(latest[0])
        for (body,) in db.execute("SELECT body FROM wakes ORDER BY seq DESC"):
            item = json.loads(body)
            if "quota" in item:
                latest["last_read"] = {
                    k: item[k] for k in ("seq", "checked_at", "quota", "after_usage") if k in item
                }
                break
        return latest
