"""One local SQLite file per instance. Control and receipts share a transaction."""

import json
import os
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone


def stamp():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def uid():
    return uuid.uuid4().hex


def encode(value):
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    )


class Memory:
    def __init__(self, path, create=False, readonly=False):
        if create:
            # Never initialize over an existing run, even when two commands race.
            path.touch(exist_ok=False)
        mode = "ro" if readonly else "rw"
        self.db = sqlite3.connect(
            path.resolve().as_uri() + "?mode=" + mode, uri=True, isolation_level=None
        )
        self.db.execute("PRAGMA synchronous=FULL")

    def close(self):
        self.db.close()

    def initialize(self, plan, reserve):
        if reserve is not None and not 0 <= reserve <= 100:
            raise ValueError("额度预留应为 0–100")
        ids = [b["id"] for b in plan["batches"]]
        if not ids or len(ids) != len(set(ids)):
            raise ValueError("批次必须非空且唯一")
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            self.db.execute(
                "CREATE TABLE memory(singleton INTEGER PRIMARY KEY CHECK(singleton=1), "
                "body TEXT NOT NULL)"
            )
            self.db.execute("CREATE TABLE events(seq INTEGER PRIMARY KEY, body TEXT NOT NULL)")
            self.db.execute("CREATE TABLE receipts(batch_id TEXT PRIMARY KEY, body TEXT NOT NULL)")
            s = dict(
                instance_id=uid(),
                revision=0,
                plan=plan,
                reserve=reserve,
                mode="preview",
                reason="needs_enable",
                last_stop=None,
                done=0,
                active=None,
            )
            self.event(s, "initialized", {"input_revision": plan["input_revision"]})
            self.db.execute("INSERT INTO memory VALUES(1,?)", (encode(s),))

    def state(self):
        return json.loads(
            self.db.execute("SELECT body FROM memory WHERE singleton=1").fetchone()[0]
        )

    def records(self, table):
        order = {"events": "seq", "receipts": "rowid"}[table]
        return [
            json.loads(row[0])
            for row in self.db.execute(f"SELECT body FROM {table} ORDER BY {order}")
        ]

    @contextmanager
    def edit(self):
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            s = self.state()
            original = encode(s)
            yield s
            updated = encode(s)
            if updated != original:
                self.db.execute("UPDATE memory SET body=? WHERE singleton=1", (updated,))

    def event(self, s, kind, data, evidence=()):
        active = s["active"] or {}
        row = dict(
            event_id=uid(),
            instance_id=s["instance_id"],
            seq=s["revision"] + 1,
            at=stamp(),
            actor="kernel",
            kind=kind,
            expected_revision=s["revision"],
            task_id=s["plan"]["task"],
            batch_id=active.get("batch"),
            attempt_id=active.get("id"),
            evidence_refs=list(evidence),
            data={"pid": os.getpid(), **data},
        )
        self.db.execute("INSERT INTO events VALUES(?,?)", (row["seq"], encode(row)))
        s["revision"] = row["seq"]

    def receipt(self, record):
        self.db.execute("INSERT INTO receipts VALUES(?,?)", (record["batch_id"], encode(record)))
