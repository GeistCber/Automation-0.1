"""Independently compare synthetic P6 traces with the retained, closed SQLite files."""

from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from kernel03.graph import digest, load
from verification import host_triggers05 as checks


def _open(path):
    db = sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)
    db.row_factory = sqlite3.Row
    return closing(db)


class HostTriggerTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory(prefix="project05-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve() / "triggers"
        self.root.mkdir()

    def test_both_hosts_synthetic_receipts_and_preserved_unknown(self):
        result = checks.run(self.root)
        self.assertEqual(result, load(self.root / "trace.json"))
        self.assertEqual(result["mode"], "offline")
        self.assertEqual(set(result["hosts"]), {"codex", "antigravity"})
        used = set()
        for host, trace in result["hosts"].items():
            with self.subTest(host=host):
                self.assertEqual(trace["exits"], [76, 0])
                self.assertEqual(trace["thread"], checks.THREADS[host])
                self.assertEqual(trace["host"], host)
                local = load(self.root / host / "trace.json")
                self.assertEqual(local, {k: trace[k] for k in trace if k not in ("exits", "files")})
                self.assertEqual(len(trace["files"]), 5)
                for path, pin in trace["files"].items():
                    self.assertEqual(sha256((self.root / path).read_bytes()).hexdigest(), pin)
                before = trace["preflight"]
                self.assertEqual(
                    [x["status"] for x in before["presence"]],
                    ["offline", "offline", "busy", "offline"],
                )
                self.assertEqual(before["presence"][-1]["presence"]["expires"], 5)
                self.assertEqual(
                    set(before["checks"]),
                    {
                        "unbound",
                        "wrong_host",
                        "wrong_thread",
                        "workspace",
                        "conflict",
                        "forged_result",
                        "late_decision",
                        "late_receipt",
                        "old_attempt",
                    },
                )
                self._check_sql(host, trace)
                events = {r["event"] for r in trace["events"]}
                self.assertEqual(len(events), 5)
                self.assertTrue(used.isdisjoint(events))
                used.update(events)

    def _check_sql(self, host, trace):
        home = self.root / host / "work"
        thread = checks.THREADS[host]
        with _open(home / "definitions05.sqlite3") as db:
            rows = db.execute("SELECT host,thread,workspace FROM routes")
            self.assertEqual([tuple(r) for r in rows], [(host, thread, str(home))])
        with _open(home / "scheduler05.sqlite3") as db:
            self.assertEqual(db.execute("PRAGMA quick_check").fetchone()[0], "ok")
            events = list(db.execute("SELECT * FROM wake_events ORDER BY rowid"))
            expected = ["manual", "result", "timer", "external", "external"]
            self.assertEqual([e["trigger"] for e in events], expected)
            self.assertEqual([e["due"] for e in events], [1, 12, 20, 30, 102])
            for event, row in zip(events, trace["events"], strict=True):
                payload = json.loads(event["payload"])
                self.assertEqual(payload["target"], thread)
                self.assertEqual(payload["data"]["host"], host)
                self.assertEqual(payload["parent"], row["parent"])
                for key in ("event", "key", "attempt", "state", "trigger"):
                    self.assertEqual(row[key], event[key])
            main, child, timer, interrupted, unknown = trace["events"]
            self.assertEqual(child["parent"], main["event"])
            self.assertEqual(child["key"], "result/" + main["event"])
            decisions = list(db.execute("SELECT event,request,child FROM decisions ORDER BY rowid"))
            self.assertEqual(len(decisions), 4)
            for d, row in zip(decisions, trace["events"][:-1], strict=True):
                self.assertEqual(d["event"], row["event"])
                self.assertEqual(json.loads(d["request"]), row["decision"])
                self.assertEqual(row["decision"]["attempt"], row["attempt"])
                self.assertEqual(d["child"], child["event"] if row == main else None)
            actions = db.execute("SELECT action FROM control_history ORDER BY rowid")
            self.assertEqual([r[0] for r in actions], ["wait", "resume"])
            slots = db.execute("SELECT event,target,local FROM slots")
            self.assertEqual([tuple(s) for s in slots], [(unknown["event"], thread, 0)])
            attempts = list(db.execute("SELECT * FROM wake_attempts ORDER BY rowid"))
            self.assertEqual(
                [dict(x) for x in attempts], [a for r in trace["events"] for a in r["attempts"]]
            )
            self.assertEqual([a["started"] for a in attempts], [7, 12, 20, 21, 30, 102])
            self.assertEqual(
                [a["outcome"] for a in attempts],
                ["delivered", "delivered", "not_sent", "delivered", "delivered", None],
            )
            self.assertNotEqual(timer["attempts"][0]["attempt"], timer["attempt"])
            receipt = load(home.parent / "receiver.json")
            self.assertEqual(receipt["target"], thread)
            self.assertEqual(receipt["event"], interrupted["event"])
            self.assertEqual(receipt["attempt"], interrupted["attempt"])
            self.assertEqual(trace["interrupted"]["state"], "uncertain")
            self.assertEqual(attempts[4]["evidence"], "synthetic receiver " + digest(receipt))
            self.assertEqual(unknown["state"], "uncertain")
            self.assertEqual(trace["unresolved"]["observed"]["attempt"], unknown["attempt"])
            self.assertFalse(list(home.glob("native05-*")))

    def test_existing_evidence_and_wrong_lab_path_are_untouched(self):
        path = self.root / "trace.json"
        path.write_bytes(b"old receipt")
        wrong = self.root.parent / "other"
        wrong.mkdir()
        for target in (self.root, wrong):
            with self.assertRaisesRegex(ValueError, "空目录"):
                checks.run(target)
        self.assertEqual(path.read_bytes(), b"old receipt")
        self.assertEqual(list(self.root.iterdir()), [path])
        self.assertEqual(list(wrong.iterdir()), [])
