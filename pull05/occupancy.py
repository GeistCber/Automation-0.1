"""Persist thread reservations for manual, non-scheduler deliveries."""

import json
import sqlite3
import time
from contextlib import closing
from pathlib import Path

from pull05.broker import dbpath
from pull05.events import Inbox


def reserve_thread(box: Inbox, home: Path, binding: dict) -> bool:
    """Keep another task queued while this prototype has unresolved work on the same thread."""
    if binding["generation"] == 1 and box.get(binding["event"])["due"] > time.time():
        return True  # take() defers future events without occupying the thread
    with box.db:
        box.db.execute("BEGIN IMMEDIATE")
        box.db.execute("CREATE TABLE IF NOT EXISTS occupied(thread TEXT PRIMARY KEY,event TEXT)")
        row = box.db.execute(
            "SELECT event FROM occupied WHERE thread=?", (binding["thread"],)
        ).fetchone()
        if row and row[0] != binding["event"]:
            file = dbpath(home, row[0])
            with closing(sqlite3.connect(file.as_uri() + "?mode=ro", uri=True)) as db:
                prior = json.loads(db.execute("SELECT body FROM binding WHERE one=1").fetchone()[0])
            if prior["thread"] == binding["thread"] and prior["phase"] not in (
                "paused",
                "review",
                "closed",
            ):
                return False
        box.db.execute(
            "INSERT OR REPLACE INTO occupied VALUES(?,?)", (binding["thread"], binding["event"])
        )
        return True
