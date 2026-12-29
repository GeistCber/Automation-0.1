"""Competing creators, abrupt exit, and pre-publication failure on local inventory copies."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
import os
from pathlib import Path
from shutil import copyfile
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
from unittest import TestCase
from unittest.mock import patch

from automation.commands import list_jobs
from jobs.inventory.adapter import Inventory
from kernel03.graph import load
from kernel03.runtime import Runtime
from pull05 import broker, plan, relay, scheduler
from verification.test_business05 import SAMPLES, THREAD


EVENT = "a" * 32


def _create(home, instruction=""):
    return broker.create(
        home,
        "codex",
        THREAD,
        event=EVENT,
        instruction=instruction,
        **plan.options(load(SAMPLES / "count-plan.json")),
    )


def _child():
    home, slot, argument = sys.argv[1:]
    home = Path(home)
    if slot.startswith("crash"):
        after_publish = slot == "crash-published"
        operation = relay.create if after_publish else Inventory.prepare

        def crash(*args, **kwargs):
            operation(*args, **kwargs)
            # Skip Python cleanup and SQLite transaction exit at a real commit boundary.
            os._exit(73)

        target = (
            (relay, "create", crash)
            if after_publish
            else (Inventory, "prepare", staticmethod(crash))
        )
        with patch.object(*target):
            if slot == "crash":
                _create(home)
            else:
                relay.deliver(home, argument, 90)
        raise AssertionError("did not reach crash boundary")

    seed = Inventory.seed

    def rendezvous(folder):
        # Neither contender can publish before both have passed the existing-file check.
        result = seed(folder)
        (home / slot).touch()
        end = time.monotonic() + 10
        while not all((home / name).is_file() for name in ("first", "second")):
            if time.monotonic() >= end:
                raise AssertionError("second creator did not reach the barrier")
            time.sleep(0.01)
        return result

    with patch.object(Inventory, "seed", staticmethod(rendezvous)):
        try:
            event = _create(home, argument)
        except ValueError as exc:
            print(json.dumps({"error": str(exc)}))
        else:
            print(json.dumps({"event": event}))


class AtomicCreationTests(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        copyfile(SAMPLES / "inventory.json", self.home / "inventory.json")
        self.path = broker.dbpath(self.home, EVENT)

    def child(self, slot, argument):
        keep = {"SYSTEMROOT", "WINDIR", "TEMP", "TMP", "PATH", "COMSPEC", "PATHEXT"}
        result = subprocess.run(
            [
                sys.executable,
                "-B",
                "-S",
                "-X",
                "utf8",
                "-c",
                "from verification.test_atomic_creation05 import _child; _child()",
                self.home,
                slot,
                argument,
            ],
            cwd=Path(__file__).resolve().parents[1],
            env={k: v for k, v in os.environ.items() if k.upper() in keep},
            capture_output=True,
            timeout=25,
        )
        self.assertEqual(result.returncode, 73 if slot.startswith("crash") else 0, result.stderr)
        if not slot.startswith("crash"):
            return json.loads(result.stdout)

    def assert_ready(self, instruction=""):
        self.assertEqual([row["event"] for row in list_jobs(self.home)], [EVENT])
        with closing(broker.Broker(self.home, EVENT)) as order:
            order.audit()
            self.assertEqual(order.meta()["instruction"], instruction)
            self.assertEqual(order.status()["events"], ["ready"])
            self.assertEqual(order.status()["claims"], 0)
            self.assertIsNone(order.meta()["lease"])

    def race(self, first, second):
        with ThreadPoolExecutor(2) as pool:
            return list(pool.map(self.child, ("first", "second"), (first, second)))

    def test_concurrent_identical_creation_reuses_one_published_order(self):
        self.assertEqual(self.race("", ""), [{"event": EVENT}, {"event": EVENT}])
        self.assert_ready()

    def test_concurrent_conflict_cannot_replace_the_winner(self):
        instructions = ("first instruction", "second instruction")
        replies = self.race(*instructions)
        self.assertEqual(replies.count({"event": EVENT}), 1)
        winner = replies.index({"event": EVENT})
        self.assertIn("冲突", replies[1 - winner]["error"])
        self.assert_ready(instructions[winner])
        original = self.path.read_bytes()
        with self.assertRaisesRegex(ValueError, "冲突"):
            _create(self.home, instructions[1 - winner])
        self.assertEqual(self.path.read_bytes(), original)

    def test_process_exit_after_prepare_leaves_no_order_and_retry_succeeds(self):
        self.child("crash", "")
        self.assertFalse(self.path.exists())
        self.assertEqual(list_jobs(self.home), [])
        self.assertEqual(_create(self.home), EVENT)
        self.assert_ready()

    def test_failed_prepare_does_not_publish_or_leave_a_new_file(self):
        before = set(self.home.iterdir())
        with patch.object(Inventory, "prepare", side_effect=OSError("interrupted")):
            with self.assertRaisesRegex(OSError, "interrupted"):
                _create(self.home)
        self.assertEqual(set(self.home.iterdir()), before)
        self.assertEqual(_create(self.home), EVENT)
        self.assert_ready()

    def test_orphaned_sidecars_block_publication_without_losing_evidence(self):
        for number, suffix in enumerate(("-journal", "-wal", "-shm")):
            with self.subTest(suffix=suffix):
                event = f"{number:032x}"
                path = broker.dbpath(self.home, event)
                orphan = path.with_name(path.name + suffix)
                orphan.write_bytes(b"simulated recovery evidence")
                with self.assertRaisesRegex(ValueError, "对账"):
                    broker.create(self.home, "codex", THREAD, event=event, business="inventory")
                self.assertFalse(path.exists())
                self.assertEqual(orphan.read_bytes(), b"simulated recovery evidence")

    def enqueue(self):
        definition = load(SAMPLES / "count-plan.json")
        plan.install(self.home, definition)
        plan.bind(self.home, "codex", THREAD, self.home)
        event = relay.schedule(self.home, "old", definition["name"], "codex", THREAD, "external")
        with scheduler.Scheduler(self.home) as queue:
            queue.presence(THREAD, "online")
        scheduler.run_once(self.home)
        return event, definition

    def check_mailbox_recovery(self, published):
        event, _ = self.enqueue()
        with scheduler.Scheduler(self.home) as queue:
            attempt = queue.get(event)["attempt"]
        self.child("crash-published" if published else "crash-prepared", event)
        self.assertEqual(broker.dbpath(self.home, event).exists(), published)
        if published:
            with closing(broker.Broker(self.home, event)) as order:
                original = order.seed
                self.assertEqual(order.status()["events"], ["ready"])
        self.assertEqual(relay.deliver(self.home, event, 90)["delivery"]["status"], "mailbox")
        with scheduler.Scheduler(self.home) as queue:
            self.assertEqual(len(queue.box.attempts(event)), 1)
            self.assertEqual(queue.get(event)["state"], "delivered")
        with closing(broker.Broker(self.home, event)) as order:
            order.audit()
            if published:
                self.assertEqual(order.seed, original)
            self.assertEqual(order.meta()["schedule_attempt"], attempt)
            self.assertEqual(order.status()["claims"], 0)
            self.assertEqual(order.status()["events"].count("notification"), 1)

    def test_relay_reuses_original_attempt_after_exit_before_publication(self):
        self.check_mailbox_recovery(False)

    def test_relay_recovers_published_order_after_exit_before_inbox_commit(self):
        self.check_mailbox_recovery(True)

    def test_old_prepared_database_without_binding_requires_reconciliation(self):
        event, definition = self.enqueue()
        # Reproduce a committed legacy request with no binding or delivery tables.
        path = broker.dbpath(self.home, event)
        graph = load(Inventory.flow_path)
        seed = Inventory.seed(self.home)
        seed.update(
            delivery05=plan.rules_for(definition),
            definition05=definition,
            scope05=Inventory.scope(seed),
            business05="inventory",
        )
        with closing(Runtime(path, create=True)) as rt:
            rt.initialize(Inventory.bind(seed, graph), graph)
            rt.control("resume")
            Inventory.prepare(rt)
        original = path.read_bytes()
        with self.assertRaisesRegex(ValueError, "对账"):
            broker.create(self.home, "codex", THREAD, event=event, **plan.options(definition))
        with self.assertRaisesRegex(ValueError, "对账"):
            relay.deliver(self.home, event, 90)
        self.assertEqual(path.read_bytes(), original)
        with scheduler.Scheduler(self.home) as queue:
            self.assertEqual(len(queue.box.attempts(event)), 1)
            self.assertIsNone(queue.get(event)["decision"])
