"""Offline raw queue boundary and passive stop hooks under disabled or missing code."""

from contextlib import ExitStack, closing
import json
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from automation import catalog, plugins, stop_binding
from jobs.registry import JOBS
from kernel03.graph import load
from pull05 import broker, interrupt_probe, monitor, packages, plan, scheduler
from pull05.delivery import notice
from pull05.exercise import SAMPLES, receive
from verification import test_native_proof05 as sim
from verification.compare_release05 import copy_checkout
from verification.edition_chain05 import append
from verification.test_stock_plugin05 import EXPECTED, NAME, SAMPLE, VERSION


class RawQueueTests(TestCase):
    def test_raw_enqueue_and_successor_cannot_impersonate_relay(self):
        with TemporaryDirectory() as tmp:

            def cli(*args):
                return scheduler.main([*args, "--home", tmp])

            enqueue = ("enqueue", "--key", "count", "--scope", "stock", "--target", "A")
            bad = ({"kind": "pull"}, {"package05": None}, {"package05": {"version": "1.0.0"}})
            for data in bad:
                with self.assertRaisesRegex(ValueError, "保留字段"):
                    cli(*enqueue, "--payload", json.dumps(data))
            self.assertEqual(cli("list"), [])

            data = {"kind": "receipt", "note": {"kind": "pull", "package05": "reference"}}
            event = cli(*enqueue, "--payload", json.dumps(data))["event"]
            self.assertEqual(cli("show", "--event", event)["payload"], data)
            cli("presence", "--target", "A", "--state", "online")
            attempt = cli("run")[0]["attempt"]
            ticket = ("--event", event, "--attempt", attempt, "--evidence", "offline")
            cli("reconcile", *ticket, "--outcome", "delivered")
            finish = ("finish", *ticket, "--outcome", "accepted", "--next-target", "B")
            for payload in bad:
                with self.assertRaisesRegex(ValueError, "保留字段"):
                    cli(*finish, "--payload", json.dumps(payload))
            self.assertIsNone(cli("show", "--event", event)["decision"])
            child = cli(*finish)["child"]
            self.assertEqual(cli("show", "--event", child)["payload"], data)

    def test_old_raw_pin_cannot_be_inherited_by_a_new_work_order(self):
        with TemporaryDirectory() as tmp, scheduler.Scheduler(tmp) as queue:
            event = queue.enqueue(
                "legacy", "manual", target="A", scope="stock", payload={"package05": {}}
            )
            queue.presence("A", "online")
            attempt = scheduler.run_once(tmp)[0]["attempt"]
            queue.reconcile(event, attempt, "delivered", "offline")
            with self.assertRaisesRegex(ValueError, "保留字段"):
                queue.finish(event, attempt, "rework", "review")
            self.assertIsNone(queue.get(event)["decision"])
            self.assertIsNone(queue.finish(event, attempt, "stop", "manual stop"))


class ExternalHookTests(TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(TemporaryDirectory())).resolve()
        self.app = self.root / "checkout"
        self.home = self.root / "fresh"
        self.home.mkdir()
        self.env = {"CODEX_HOME": str(self.home), "TEMP": str(self.root), "TMP": str(self.root)}
        copy_checkout(self.app)
        shutil.copyfile(SAMPLES / "inventory.json", self.home / "inventory.json")
        stack.enter_context(patch.object(packages, "CODE_ROOT", self.app))
        stack.enter_context(patch.object(packages, "PACKAGE_ROOT", self.app / "extensions"))
        catalog.install(SAMPLE / NAME / VERSION, EXPECTED)
        plugins.validate(NAME, VERSION, EXPECTED)
        catalog.select(NAME, VERSION, EXPECTED)

    def claim(self, host="codex", *, missing=False, probe=False):
        self.host = host
        with plugins.registered():
            definition = load(SAMPLE / "stock-check-plan.json")
            definition["allowed_hosts"] = [host]
            self.event = event = broker.create(
                self.home, host, sim.TARGET, **plan.options(definition)
            )
            if host == "codex":
                self.path = self.home / "sessions" / f"rollout-test-{sim.TARGET}.jsonl"
                self.path.parent.mkdir()
                append(self.path, {"type": "session_meta", "payload": {"id": sim.TARGET}})
                if probe:
                    with patch("os.environ", self.env):
                        interrupt_probe.bind(self.root, "fresh", self.home, sim.TARGET, event, 1)
                monitor.arm(
                    self.home, event, codex_home=self.home, channel="hook", review_only=probe
                )
                rows = [
                    sim.event("task_started"),
                    sim.item("UserMessage", content=[{"type": "text", "text": notice(event)}]),
                ]
                self.data = dict(
                    hook_event_name="Interrupt",
                    session_id=sim.TARGET,
                    turn_id=sim.TURN,
                    cwd=str(self.home),
                    transcript_path=str(self.path),
                )
            else:
                self.path = self.home / sim.TARGET / ".system_generated/logs/transcript.jsonl"
                self.path.parent.mkdir(parents=True)
                append(self.path, {"type": "USER_INPUT"})
                monitor.arm(self.home, event, brain=self.home)
                rows = [sim.ag_message(prompt=notice(event))]
                self.data = dict(
                    hookEventName="Stop",
                    conversationId=sim.TARGET,
                    rootConversationId=sim.TARGET,
                    terminationReason="USER_CANCELED",
                    fullyIdle=False,
                    transcriptPath=str(self.path),
                )
            with closing(broker.Broker(self.home, event)) as b:
                b.notify(lambda *_: {"status": "mailbox"})
                append(self.path, *rows)
                _, confirm = receive(b)
                # The dedicated review-only probe may stop a claim. This count
                # plugin intentionally has no quotation-only confirmation mode.
                if not probe:
                    confirm()
                self.seed = b.seed
                self.before = b.status()
                self.assertEqual(self.before["phase"], "claimed" if probe else "confirmed")
        catalog.select(NAME, None, None)
        if missing:
            entry = self.app / "extensions" / NAME / VERSION / "plugin.py"
            self.assertEqual(entry.resolve(strict=True), entry)
            self.assertTrue(entry.is_relative_to(self.root))
            entry.rename(entry.with_suffix(".missing"))

    def invoke(self, *, probe=False, generation=1, **overrides):
        handler = self.app / "pull05"
        if probe:
            args = [handler / "interrupt_probe.py", "listen", self.root]
        else:
            args = [
                handler / "hook.py",
                self.host,
                sim.TARGET,
                self.home,
                self.event,
                str(generation),
            ]
        result = subprocess.run(
            [sys.executable, "-I", "-S", "-B", "-X", "utf8", *args],
            cwd=self.home,
            env=self.env,
            timeout=15,
            capture_output=True,
            input=json.dumps({**self.data, **overrides}).encode(),
        )
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, b"", b""))

    def check(self, *, stopped):
        with stop_binding.stop_broker(self.home, self.event) as b:
            self.assertNotIn(NAME, JOBS)
            state = b.status()
            if not stopped:
                self.assertEqual(state, self.before)
                return
            self.assertEqual(state["phase"], "paused")
            self.assertTrue(state["blocked"])
            self.assertIsNone(b.meta()["lease"])
            self.assertEqual(b.rt.state()["pending"]["status"], "held")
            self.assertEqual(state["revision"], self.before["revision"] + 1)
            self.assertEqual(state["events"].count("native_stop"), 1)
            self.assertEqual(state["events"].count("revoked"), 1)
            proof = state["stop"]["proof"]
            self.assertEqual(
                proof["source"], self.host + (".Interrupt" if self.host == "codex" else ".Stop")
            )
            self.assertEqual(proof["turn"], sim.TURN if self.host == "codex" else "step-10")

    def test_disabled_release_stops_only_for_bound_codex_generation_and_turn(self):
        self.claim()
        self.invoke(generation=2)
        self.invoke(turn_id="old")
        self.check(stopped=False)
        self.invoke()
        self.invoke()
        self.check(stopped=True)

    def test_probe_still_checks_identity_without_the_release_files(self):
        self.claim(missing=True, probe=True)
        self.invoke(probe=True, session_id=sim.SOURCE)
        self.check(stopped=False)
        self.invoke(probe=True)
        self.invoke(probe=True)
        self.check(stopped=True)

    def test_antigravity_stop_after_code_loss_requires_root_cancel(self):
        self.claim("antigravity", missing=True)
        self.invoke(rootConversationId=sim.SOURCE)
        self.invoke(terminationReason="NO_TOOL_CALL")
        with stop_binding.stop_broker(self.home, self.event) as b:
            self.assertEqual(b.status()["phase"], "confirmed")
            self.assertTrue(b.status()["lease_active"])
        self.invoke()
        self.invoke()
        self.check(stopped=True)

    def test_stop_lookup_requires_retention_scope_and_original_policy_without_importing_code(self):
        self.claim()
        with patch.object(plugins, "_external_job", side_effect=AssertionError("no release load")):
            self.check(stopped=False)
        with patch.object(catalog, "history", return_value=[]), self.assertRaises(ValueError):
            self.check(stopped=False)
        pin = self.seed["package05"]
        for delta in (
            {"scope05": ""},
            {"package05": {**pin, "policy": "wrong"}},
            {"package05": None},
        ):
            with self.assertRaises(ValueError):
                stop_binding._check_external({**self.seed, **delta}, NAME)
        self.assertNotIn(NAME, JOBS)
