"""No desktop, network settings, model provider, or production instance is required."""

from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import socket
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch

from pull05.scheduler import Scheduler, attached_online, is_online, main, run_once


ROOT = Path(__file__).resolve().parents[1]


def child(*args):
    return subprocess.Popen(
        [sys.executable, "-B", "-X", "utf8", *args],
        cwd=ROOT,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )


class ScheduleTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.q = Scheduler(self.home)
        self.addCleanup(self.q.box.close)

    def add(self, key="scan", target="A", scope="17", trigger="external", due=None):
        return self.q.enqueue(
            key, trigger, target=target, scope=scope, payload={"units": 4}, due=due
        )

    def up(self, target="A", state="online"):
        self.q.presence(target, state, ttl=60, now=10)

    def tick(self, now=10, **kwargs):
        return run_once(self.home, now=now, **kwargs)

    def deliver(self):
        event = self.add()
        self.up()
        sent = self.tick(deliver=lambda m: ("delivered", "received"))[0]
        self.assertEqual(sent["status"], "delivered")
        return event, sent["attempt"]

    def test_local_slot_is_not_the_unread_mailbox(self):
        event = self.add()
        self.up()
        self.assertIsNone(self.q.local_event("A"))
        attempt = self.tick()[0]["attempt"]
        self.assertEqual(self.q.local_event("A"), event)
        self.assertIsNone(self.q.local_event("other"))
        self.q.reconcile(event, attempt, "delivered", "received")
        self.assertEqual(self.q.mail("A"), [])
        self.q.hold("17", "stop", "operator")
        with Scheduler(self.home) as reopened:
            self.assertEqual(reopened.local_event("A"), event)
            self.assertEqual(reopened.get(event)["hold"], "stop")
        self.q.resume("17", "operator")
        self.q.finish(event, attempt, "accepted", "receipt")
        self.assertIsNone(self.q.local_event("A"))

    def test_transport_slot_does_not_become_local_after_delivery(self):
        event, _ = self.deliver()
        self.assertEqual(self.q.get(event)["state"], "delivered")
        self.assertIsNone(self.q.local_event("A"))

    def test_expiry_is_checked_when_sending_not_when_reading(self):
        self.assertFalse(is_online(self.q.read_presence("missing")))
        for state in ("busy", "offline", "online"):
            self.up(state=state)
            snapshot = self.q.read_presence("A")
            with patch("pull05.scheduler.time.time", return_value=69):
                self.assertEqual(is_online(snapshot), state == "online")
            with patch("pull05.scheduler.time.time", return_value=70):
                self.assertFalse(is_online(snapshot))

    def test_attached_read_uses_owners_connection_and_preserves_rollback(self):
        self.up(state="offline")
        with sqlite3.connect(":memory:") as owner:
            self.addCleanup(owner.close)
            owner.execute(
                "ATTACH DATABASE ? AS schedule", (str(self.home / "scheduler05.sqlite3"),)
            )
            owner.execute("CREATE TABLE presence(target,state,expires)")
            owner.execute("UPDATE schedule.presence SET state='online' WHERE target='A'")
            with patch("pull05.scheduler.time.time", return_value=69):
                self.assertTrue(attached_online(owner, "A"))
                self.assertTrue(owner.in_transaction)
                self.assertFalse(is_online(self.q.read_presence("A")))
                owner.rollback()
                self.assertFalse(attached_online(owner, "A"))

    def test_event_identity_covers_destination_scope_and_original_due(self):
        event = self.add(trigger="timer", due=20)
        self.up()
        self.assertEqual(self.tick(19), [])
        self.assertEqual(self.tick(20)[0]["event"], event)
        self.assertEqual(self.add(trigger="timer", due=20), event)
        self.assertEqual(self.tick(22), [])
        for target, scope, due in [("B", "17", 20), ("A", "18", 20), ("A", "17", 21)]:
            with self.assertRaises(ValueError):
                self.add(target=target, scope=scope, trigger="timer", due=due)
        for key, trigger in [("forged", "result"), ("result/forged", "external")]:
            with self.assertRaises(ValueError):
                self.add(key, trigger=trigger)

    def test_refuses_existing_memory_and_hardlinked_database(self):
        legacy = self.home / "source"
        legacy.mkdir()
        (legacy / "memory.sqlite3").touch()
        with self.assertRaises(ValueError):
            Scheduler(legacy)
        self.assertFalse((legacy / "scheduler05.sqlite3").exists())
        other = self.home / "alias"
        other.mkdir()
        (other / "scheduler05.sqlite3").hardlink_to(legacy / "memory.sqlite3")
        with self.assertRaises(ValueError):
            Scheduler(other)
        self.assertEqual((legacy / "memory.sqlite3").stat().st_size, 0)

    def test_busy_offline_and_expiration_do_not_burn_an_attempt(self):
        first = self.add()
        self.assertEqual(self.tick()[0]["status"], "offline")
        self.up(state="busy")
        self.assertEqual(self.tick()[0]["status"], "busy")
        self.up()
        self.assertEqual(self.tick(70)[0]["status"], "offline")
        self.assertEqual(self.q.box.attempts(first), [])
        self.q.presence("A", "online", now=80)
        self.assertEqual(self.tick(80)[0]["status"], "uncertain")
        self.assertEqual(self.tick(800), [])
        self.assertEqual(len(self.q.box.attempts(first)), 1)

    def test_one_outstanding_per_target_and_scope_across_restart(self):
        event, attempt = self.deliver()
        same_target = self.add("second", scope="42", trigger="manual")
        self.up("B")
        same_scope = self.add("third", target="B")
        self.assertEqual(
            [(x["event"], x["status"]) for x in self.tick()],
            [(same_target, "busy"), (same_scope, "busy")],
        )
        with Scheduler(self.home) as reopened:
            self.assertIsNone(reopened.get(event)["decision"])
            reopened.finish(event, attempt, "accepted", "count valid")
        self.assertEqual([x["event"] for x in self.tick()], [same_target, same_scope])

    def test_unavailable_target_does_not_starve_other_targets(self):
        self.add("offline")
        self.add("ready", "B", "18")
        self.up("B")
        self.assertEqual([m["status"] for m in self.tick(limit=1)], ["offline", "uncertain"])
        self.assertEqual(set(self.q.mail("B")[0]), {"target", "event", "attempt"})

    def test_racing_workers_reserve_only_one_attempt(self):
        event = self.add()
        self.up()
        sent = []

        def deliver(msg):
            sent.append(msg)
            return "delivered", "one"

        with ThreadPoolExecutor(max_workers=6) as pool:
            results = list(pool.map(lambda _: self.tick(deliver=deliver), range(6)))
        self.assertEqual(sum(map(len, results)), 1)
        self.assertEqual(len(sent), 1)
        self.assertEqual(self.q.get(event)["attempt"], sent[0]["attempt"])
        self.assertEqual(self.q.mail("A"), [])

    def test_only_positive_non_send_releases_slot_and_stale_replays_do_not_unlock(self):
        event = self.add()
        self.up()
        denied = self.tick(deliver=lambda m: ("not_sent", "preflight refused"))[0]
        self.assertEqual(denied["status"], "not_sent")
        second = self.tick()[0]
        self.assertNotEqual(denied["attempt"], second["attempt"])
        self.q.reconcile(event, denied["attempt"], "not_sent", "preflight refused")
        self.assertEqual(self.q.mail("A")[0]["attempt"], second["attempt"])
        with self.assertRaises(ValueError):
            self.q.reconcile(event, denied["attempt"], "delivered", "conflict")
        with self.assertRaises(ValueError):
            self.q.finish(event, second["attempt"], "accepted", "premature")

    def test_loopback_disconnect_after_receive_requires_reconciliation(self):
        event = self.add()
        self.up()
        observed = []
        sender, receiver = socket.socketpair()
        with sender, receiver:
            sender.settimeout(2)
            receiver.settimeout(2)

            def broken(msg):
                sender.sendall(json.dumps(msg).encode() + b"\n")
                with receiver.makefile("rb") as reader:
                    observed.append(json.loads(reader.readline()))
                receiver.close()
                if not sender.recv(1):
                    raise ConnectionError("receiver closed before acknowledgement")

            first = self.tick(deliver=broken)[0]
        self.assertEqual(first["status"], "uncertain")
        self.assertEqual(self.tick(deliver=broken), [])
        self.assertEqual(self.q.mail("A"), [])
        with Scheduler(self.home) as restarted:
            self.assertEqual(restarted.get(event)["attempt"], observed[0]["attempt"])
            restarted.reconcile(event, observed[0]["attempt"], "delivered", "receiver record")
        self.assertEqual(self.tick(), [])
        self.assertEqual(len(self.q.box.attempts(event)), 1)

    def test_worker_exits_in_delivery_and_resume_does_not_redeliver(self):
        event = self.add()
        self.up()
        script = (
            "from pull05.scheduler import run_once\n"
            "import os,sys\n"
            "run_once(sys.argv[1],now=10,deliver=lambda msg: os._exit(27))"
        )
        with child("-c", script, str(self.home)) as worker:
            _, err = worker.communicate(timeout=15)
            self.assertEqual(worker.returncode, 27, err)
        with Scheduler(self.home) as restarted:
            job = restarted.get(event)
            self.assertEqual(job["state"], "uncertain")
            self.assertEqual(self.tick(), [])
            restarted.reconcile(event, job["attempt"], "not_sent", "receiver confirmed no entry")
            self.assertNotEqual(self.tick()[0]["attempt"], job["attempt"])

    def test_receipt_decision_and_result_are_separate_and_replay_safe(self):
        event, attempt = self.deliver()
        self.up("B")

        def finish():
            with Scheduler(self.home) as worker:
                return worker.finish(
                    event,
                    attempt,
                    "accepted",
                    "verification-id",
                    next_target="B",
                    payload={"verified": 4},
                    due=14,
                )

        with ThreadPoolExecutor(max_workers=4) as pool:
            successors = list(pool.map(lambda _: finish(), range(4)))
        self.assertEqual(len(set(successors)), 1)
        nxt = self.q.get(successors[0])
        self.assertEqual((nxt["trigger"], nxt["scope"], nxt["parent"]), ("result", "17", event))
        self.assertEqual(nxt["payload"], {"verified": 4})
        self.assertEqual(self.tick(13), [])
        self.assertEqual(self.tick(14)[0]["event"], nxt["event"])
        with self.assertRaises(ValueError):
            self.q.finish(event, attempt, "stop", "late")

    def test_successor_and_decision_rollback_together(self):
        event, attempt = self.deliver()
        self.q.db.execute("""CREATE TEMP TRIGGER abort_decision BEFORE INSERT ON decisions
                              BEGIN SELECT RAISE(ABORT,'forced'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            self.q.finish(event, attempt, "wait", "hold")
        self.assertIsNone(self.q.get(event)["decision"])
        self.assertIsNone(self.q.get(event)["hold"])
        self.assertEqual(self.q.box.due(), [])
        self.assertEqual(self.q.db.execute("SELECT count(*) FROM slots").fetchone()[0], 1)

    def test_rework_then_wait_requires_explicit_resume_even_with_new_host(self):
        event, attempt = self.deliver()
        new = self.q.finish(event, attempt, "rework", "missing count")
        msg = self.tick()[0]
        self.assertEqual(msg["event"], new)
        self.q.reconcile(new, msg["attempt"], "delivered", "received")
        waiting = self.q.finish(new, msg["attempt"], "wait", "reviewer away", next_target="B")
        self.up("B")
        self.assertEqual(self.tick()[0]["status"], "held")
        with Scheduler(self.home) as restarted:
            self.assertEqual(restarted.get(waiting)["hold"], "wait")
            restarted.resume("17", "operator confirmed")
        self.assertEqual(self.tick()[0]["event"], waiting)

    def test_stop_blocks_new_events_and_other_targets_after_restart(self):
        event, attempt = self.deliver()
        self.q.finish(event, attempt, "stop", "operator stop")
        other = self.add("manual", "B", trigger="manual")
        self.up("B")
        with Scheduler(self.home) as restarted:
            restarted.hold("17", "wait", "later wait")
            self.assertEqual(restarted.get(other)["hold"], "stop")
        self.assertEqual(self.tick()[0]["status"], "held")
        self.assertEqual(self.q.box.attempts(other), [])
        self.q.resume("17", "operator restart")
        self.assertEqual(self.tick()[0]["event"], other)

    def test_hold_hides_pending_mail_and_blocks_late_business_decision(self):
        event = self.add()
        self.up()
        msg = self.tick()[0]
        self.q.hold("17", "stop", "operator")
        self.assertEqual(self.q.mail("A"), [])
        self.q.reconcile(event, msg["attempt"], "delivered", "in flight")
        with self.assertRaises(ValueError):
            self.q.finish(event, msg["attempt"], "accepted", "late")
        self.assertIsNone(self.q.get(event)["decision"])
        self.assertEqual(self.q.get(event)["state"], "delivered")

    def test_standalone_service_detects_new_deadline_and_host_reconnect(self):
        args = ("-m", "pull05.scheduler", "serve", "--home", str(self.home), "--poll", "0.03")
        with child(*args) as service:
            try:
                due = time.time() + 0.2
                event = self.add(trigger="timer", due=due)
                self.q.presence("A", "offline")
                time.sleep(0.4)
                self.assertIsNone(service.poll())
                self.assertEqual(self.q.get(event)["state"], "pending")
                self.q.presence("A", "online")
                deadline = time.monotonic() + 8
                while not self.q.mail("A") and time.monotonic() < deadline:
                    time.sleep(0.02)
                notice = self.q.mail("A")[0]
                self.assertEqual(notice["event"], event)
                self.assertGreaterEqual(self.q.box.attempts(event)[0]["started"], due)
            finally:
                service.terminate()
                service.communicate(timeout=10)
        with child(*args, "--duration", "0.12") as service:
            out, err = service.communicate(timeout=10)
            self.assertEqual(service.returncode, 0, err)
            self.assertEqual(json.loads(out)["local_attempts"], 0)
        self.assertEqual(self.q.mail("A"), [notice])

    def test_entry_points_and_offline_defaults(self):
        def run(op, *options):
            return main([op, "--home", str(self.home), *options])

        event = run("enqueue", "--key", "a", "--target", "one", "--scope", "batch")["event"]
        self.assertEqual(run("run")[0]["status"], "offline")
        run("presence", "--target", "one", "--state", "online")
        msg = run("run")[0]
        self.assertEqual(run("mail", "--target", "one")[0]["event"], event)
        args = ("--event", event, "--attempt", msg["attempt"], "--evidence", "ref1")
        run("reconcile", *args, "--outcome", "delivered")
        run("finish", *args, "--outcome", "accepted")
        self.assertEqual(run("show", "--event", event)["decision"]["outcome"], "accepted")
        self.assertEqual(len(run("list")), 1)
        self.assertEqual(main(["demo"])["final"], "accepted")


if __name__ == "__main__":
    unittest.main()
