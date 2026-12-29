"""Persistent wake events. No scheduler, network calls or business claims.

The caller supplies an idempotency key and a JSON payload. Times are Unix
seconds. A host callback calls take() *before* sending a notification. A
successful enqueue alone is not proof of delivery.
"""

from contextlib import contextmanager
import json
import math
from pathlib import Path
import re
import sqlite3
import tempfile
import time
from uuid import uuid4


def _seconds(value):
    if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
        raise ValueError("时间须为非负 Unix 秒")
    return float(value)


def _record(row):
    if row is None:
        return None
    return {**dict(row), "payload": json.loads(row["payload"])}


class Inbox:
    def __init__(self, path):
        self.db = sqlite3.connect(path, timeout=5)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
            PRAGMA synchronous=FULL;
            CREATE TABLE IF NOT EXISTS wake_events(
                event TEXT PRIMARY KEY, key TEXT UNIQUE NOT NULL, trigger TEXT NOT NULL,
                payload TEXT NOT NULL, original_due REAL NOT NULL, due REAL NOT NULL,
                state TEXT NOT NULL CHECK(state IN ('pending','uncertain','delivered')),
                attempt TEXT);
            CREATE INDEX IF NOT EXISTS wake_due ON wake_events(state, due);
            CREATE TABLE IF NOT EXISTS wake_attempts(
                attempt TEXT PRIMARY KEY, event TEXT NOT NULL, started REAL NOT NULL,
                outcome TEXT, evidence TEXT);
        """)

    def __enter__(self):
        return self

    def close(self):
        self.db.close()

    def __exit__(self, *_):
        self.close()

    @contextmanager
    def atomic(self):
        """Compose inbox writes with local scheduling decisions on the same connection."""
        if not self.db.in_transaction:
            with self.db:
                self.db.execute("BEGIN IMMEDIATE")
                yield self.db
            return
        # Releasing a nested savepoint never commits the caller's transaction.
        name = "inbox_" + uuid4().hex
        self.db.execute("SAVEPOINT " + name)
        try:
            yield self.db
        except BaseException:
            self.db.execute("ROLLBACK TO " + name)
            raise
        finally:
            self.db.execute("RELEASE " + name)

    def put(self, key, trigger, payload, *, event=None, due=None):
        """Create once. Replays must match the original request, even after deferral."""
        if (
            not isinstance(key, str)
            or not key.strip()
            or type(payload) is not dict
            or trigger not in ("external", "manual", "timer", "result")
            or (trigger == "timer" and due is None)
            or (event is not None and not re.fullmatch("[0-9a-f]{32}", event))
        ):
            raise ValueError("事件来源、幂等键、参数或时间无效")
        original = 0.0 if due is None else _seconds(due)
        body = json.dumps(payload, sort_keys=True, ensure_ascii=False, allow_nan=False)
        with self.atomic():
            self.db.execute(
                """INSERT INTO wake_events VALUES(?,?,?,?,?,?,'pending',NULL)
                               ON CONFLICT(key) DO NOTHING""",
                (event or uuid4().hex, key, trigger, body, original, original),
            )
            row = self.db.execute("SELECT * FROM wake_events WHERE key=?", (key,)).fetchone()
            if (row["trigger"], row["payload"], row["original_due"]) != (
                trigger,
                body,
                original,
            ) or (event is not None and event != row["event"]):
                raise ValueError("同一幂等键的事件内容冲突")
            return row["event"]

    def get(self, event):
        return _record(
            self.db.execute("SELECT * FROM wake_events WHERE event=?", (event,)).fetchone()
        )

    def due(self, now=None):
        at = time.time() if now is None else _seconds(now)
        return [
            _record(row)
            for row in self.db.execute(
                "SELECT * FROM wake_events WHERE state='pending' AND due<=? ORDER BY due,rowid",
                (at,),
            )
        ]

    def defer(self, event, until):
        """Only defer a still-unsent event, e.g. after an offline preflight."""
        with self.atomic():
            if not self.db.execute(
                """UPDATE wake_events SET due=?
                    WHERE event=? AND state='pending' AND due<=?""",
                (_seconds(until), event, until),
            ).rowcount:
                raise ValueError("只能延期尚未发出的通知")

    def take(self, event=None, *, now=None):
        """Reserve exactly one notification. Crashes leave it held for reconciliation."""
        at = time.time() if now is None else _seconds(now)
        with self.atomic():
            row = self.db.execute(
                """SELECT event FROM wake_events WHERE state='pending'
                    AND due<=? AND (? IS NULL OR event=?) ORDER BY due,rowid LIMIT 1""",
                (at, event, event),
            ).fetchone()
            if not row:
                return None
            event, attempt = row["event"], uuid4().hex
            self.db.execute(
                "UPDATE wake_events SET state='uncertain',attempt=? WHERE event=?", (attempt, event)
            )
            self.db.execute(
                "INSERT INTO wake_attempts(attempt,event,started) VALUES(?,?,?)",
                (attempt, event, at),
            )
            return self.get(event)

    def reconcile(self, event, attempt, outcome, evidence):
        """Only a confirmed non-send releases a notification for another attempt."""
        if (
            outcome not in ("delivered", "not_sent")
            or not isinstance(evidence, str)
            or not evidence.strip()
        ):
            raise ValueError("对账需要明确结论和证据")
        with self.atomic():
            prior = self.db.execute(
                "SELECT outcome,evidence FROM wake_attempts WHERE event=? AND attempt=?",
                (event, attempt),
            ).fetchone()
            if not prior:
                raise ValueError("未知通知或尝试")
            if prior["outcome"] is not None:
                if tuple(prior) != (outcome, evidence):
                    raise ValueError("不能覆盖原对账结论")
                return self.get(event)
            state = "delivered" if outcome == "delivered" else "pending"
            if not self.db.execute(
                """UPDATE wake_events SET state=?, attempt=?
                      WHERE event=? AND attempt=? AND state='uncertain'""",
                (state, attempt if state == "delivered" else None, event, attempt),
            ).rowcount:
                raise ValueError("通知尝试已过期")
            self.db.execute(
                "UPDATE wake_attempts SET outcome=?,evidence=? WHERE attempt=?",
                (outcome, evidence, attempt),
            )
            return self.get(event)

    def attempts(self, event):
        return [
            dict(row)
            for row in self.db.execute(
                "SELECT * FROM wake_attempts WHERE event=? ORDER BY rowid", (event,)
            )
        ]


def demo():
    """An offline stock-count demo with a synthetic clock and no actual notifications."""
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "events.sqlite3"
        with Inbox(path) as box:
            scan = box.put("scan:17", "external", {"shelf": "A", "units": 4})
            duplicate = box.put("scan:17", "external", {"units": 4, "shelf": "A"})
            box.put("reminder:17", "timer", {"task": "盘点提醒"}, due=30)
            box.defer(scan, 10)
            early = box.due(9)
            sent = box.take(now=10)
        with Inbox(path) as box:
            blocked = box.take(scan, now=11) is None
            box.reconcile(scan, sent["attempt"], "delivered", "模拟盘点端已收件")
            box.put("count:17", "result", {"scan": scan, "task": "核对库存"})
            box.put("check:17", "manual", {"task": "人工复点"})
            return {
                "示例": "货架盘点，离线模拟通知",
                "重复事件合并": scan == duplicate,
                "延期前到期数": len(early),
                "重启后未重发": blocked,
                "对账状态": box.get(scan)["state"],
                "按时到期的来源": [r["trigger"] for r in box.due(30)],
            }
