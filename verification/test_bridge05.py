"""Real SQLite, synthetic terminals. Never send an actual message or open any client."""

from contextlib import closing, ExitStack
import json
import os
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch

from kernel03.graph import digest, load
from pull05 import bridge, hook, plan, relay, scheduler
from pull05.broker import Broker
from pull05.exercise import receive, SAMPLES, count
from verification import test_native_proof05 as sim
from verification.edition_chain05 import AG, append
from verification.test_edition05 import material, synthetic_answer


class BridgeTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.cd = self.home / "codex.jsonl"
        self.ag = self.home / AG / ".system_generated" / "logs" / "transcript.jsonl"
        self.ag.parent.mkdir(parents=True)
        append(
            self.cd,
            {
                "type": "session_meta",
                "payload": {
                    "id": sim.TARGET,
                    "originator": "Codex Desktop",
                    "model_provider": "openai",
                },
            },
        )
        append(self.ag, sim.ag_final(9, "历史"))
        for host, thread in (("codex", sim.TARGET), ("antigravity", AG)):
            plan.bind(self.home, host, thread, self.home)
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(patch.object(bridge, "_codex", return_value=self.cd))
        self.stack.enter_context(patch.object(bridge, "_sidecar", return_value=self.ag))
        self.registered = self.stack.enter_context(
            patch.object(hook, "registered_stop", return_value=True)
        )
        self.send = self.stack.enter_context(patch.object(bridge, "signal", return_value="pending"))
        self.inventory = {**load(SAMPLES / "count-plan.json"), "native": True}
        shutil.copyfile(SAMPLES / "inventory.json", self.home / "inventory.json")

    def setup_event(self, d=None, host="codex", target=sim.TARGET):
        d = d or self.inventory
        plan.install(self.home, d)
        e = relay.schedule(self.home, "check", d["name"], host, target, "external")
        with scheduler.Scheduler(self.home) as q:
            q.presence(target, "online")
        return e

    def codex(self):
        res = bridge.pump(self.home, "codex", sim.TARGET, remaining=50, source=sim.SOURCE)
        self.assertEqual(res["status"], "desktop_pending")
        append(self.cd, sim.START, sim.message(res["message"]))

    def test_unconfirmed_busy_wrong_thread_no_dispatch(self):
        e = self.setup_event()
        with scheduler.Scheduler(self.home) as q:
            q.presence(sim.TARGET, "busy")
        self.assertEqual(bridge.pump(self.home, "codex", sim.TARGET)["status"], "no_active_mail")
        with scheduler.Scheduler(self.home) as q:
            self.assertEqual(q.get(e)["state"], "pending")
            q.presence(sim.TARGET, "online")
        scheduler.run_once(self.home)
        relay.deliver(self.home, e, 40)
        with closing(Broker(self.home, e)) as b:
            with self.assertRaises(ValueError):
                receive(b)
            self.assertEqual(b.meta()["claims"], 0)
        with self.assertRaises(ValueError):
            bridge.take(self.home, e, "antigravity", AG)
        self.send.assert_not_called()

    @skipUnless(os.name == "nt" and shutil.which("powershell.exe"), "requires Windows PowerShell")
    def test_packet_powershell_claims_synthetic_event_through_agent_process(self):
        e = self.setup_event()
        res = bridge.pump(self.home, "codex", sim.TARGET, remaining=50, source=sim.SOURCE)
        prompt = res["message"]
        append(self.cd, sim.START, sim.message(prompt))
        cmd = prompt[prompt.index("Set-Location ") : prompt.index(" 。")]
        env = {
            k: os.environ[k]
            for k in (
                "SystemRoot",
                "TEMP",
                "TMP",
                "PATH",
                "USERPROFILE",
                "PSModulePath",
                "PATHEXT",
                "ComSpec",
                "LOCALAPPDATA",
                "APPDATA",
            )
            if k in os.environ
        }
        env["CODEX_THREAD_ID"] = sim.TARGET
        proc = subprocess.run(
            [
                shutil.which("powershell.exe"),
                "-NoLogo",
                "-NoProfile",
                "-NonInteractive",
                "-Command",
                "[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false); " + cmd,
            ],
            env=env,
            cwd=self.home.parent,
            capture_output=True,
            timeout=25,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr.decode("utf-8", "replace"))
        self.assertTrue(
            proc.stdout.strip().startswith(b"{"),
            (proc.stderr.decode("utf-8", "replace"), len(proc.stdout)),
        )
        reply = json.loads(proc.stdout)
        self.assertEqual(reply["event"], e)
        self.assertTrue(reply["token"] and reply["view"])
        self.assertEqual(bridge.trace(self.home, e)["chain"][0]["claims"], 1)

    def test_ended_without_candidate_never_redelivers(self):
        e = self.setup_event()
        self.codex()
        with closing(Broker(self.home, e)) as b:
            receive(b)[1]()
        append(self.cd, sim.DONE)
        for _ in range(2):
            self.assertEqual(
                bridge.pump(self.home, "codex", sim.TARGET)["status"], "ended_without_receipt"
            )
        with closing(Broker(self.home, e)) as b:
            self.assertEqual(b.status()["events"].count("native_result_unknown"), 1)
            self.assertEqual(b.meta()["claims"], 1)
            b.control("pause")
            with self.assertRaisesRegex(ValueError, "对账"):
                b.control("resume")

    def test_codex_interruption_is_not_completion(self):
        e = self.setup_event()
        self.codex()
        with closing(Broker(self.home, e)) as b:
            token, confirm = receive(b)
            answer = count(confirm())
        append(self.cd, sim.STOP)
        self.assertEqual(bridge.reconcile(self.home, e)["status"], "paused")
        self.assertEqual(bridge.reconcile(self.home, e)["status"], "paused")
        with closing(Broker(self.home, e)) as b:
            self.assertEqual(b.status()["events"].count("revoked"), 1)
            with self.assertRaises(ValueError):
                b.handle("submit", dict(event=e, token=token, answer=answer), "codex", sim.TARGET)

    def test_interruption_before_claim_freezes_empty_work_order(self):
        e = self.setup_event()
        self.codex()
        append(self.cd, sim.STOP)
        self.assertEqual(bridge.reconcile(self.home, e)["status"], "paused")
        with closing(Broker(self.home, e)) as b:
            self.assertEqual(b.meta()["claims"], 0)
            self.assertEqual(b.status()["events"].count("interrupted_before_claim"), 1)
            self.assertEqual(b.rt.state()["pending"]["status"], "held")

    def retained(self, proof):
        e = self.setup_event()
        self.codex()
        with closing(Broker(self.home, e)) as b:
            token, confirm = receive(b)
            saved = b.handle(
                "submit", dict(event=e, token=token, answer=count(confirm())), "codex", sim.TARGET
            )
        if proof:
            append(self.cd, sim.execution(sim.receipt(saved["candidate"])))
        append(self.cd, sim.STOP)
        self.assertEqual(bridge.reconcile(self.home, e)["status"], "paused")
        with closing(Broker(self.home, e)) as b:
            self.assertEqual(b.control("resume")["phase"], "submitted")
            self.assertFalse(b.native_stop(sim.TARGET, 1, b.meta()["stop"]["proof"]))
            self.assertEqual(b.meta()["candidate"], saved["candidate"])
            self.assertFalse(b.meta()["lease"])
        return e

    def test_resume_stored_result_only_with_interrupted_turn_receipt(self):
        e = self.retained(True)
        self.assertEqual(bridge.reconcile(self.home, e)["status"], "review")
        with closing(Broker(self.home, e)) as b:
            self.assertEqual(b.status()["events"].count("revoked"), 1)
            self.assertEqual(b.meta()["claims"], 1)

    def test_interrupted_receipt_missing_does_not_revoke_again(self):
        e = self.retained(False)
        for _ in range(2):
            self.assertEqual(bridge.reconcile(self.home, e)["status"], "retained_unverified")
        with closing(Broker(self.home, e)) as b:
            self.assertEqual(b.status()["events"].count("revoked"), 1)
            self.assertEqual(b.meta()["phase"], "submitted")

    def test_submitted_without_matching_native_digest_stays_unverified(self):
        e = self.setup_event()
        self.codex()
        with closing(Broker(self.home, e)) as b:
            token, confirm = receive(b)
            saved = b.handle(
                "submit", dict(event=e, token=token, answer=count(confirm())), "codex", sim.TARGET
            )
            self.assertNotEqual(sim.WRONG, saved["candidate"])
        append(self.cd, sim.execution(sim.receipt(sim.WRONG)), sim.DONE)
        with self.assertRaises(ValueError):
            bridge.reconcile(self.home, e)
        with closing(Broker(self.home, e)) as b:
            with self.assertRaises(ValueError):
                b.verify(sim.TARGET, sim.TURN)
            self.assertEqual(b.meta()["phase"], "submitted")

    def test_confirmed_ag_cancel_reopens_without_new_delivery(self):
        e = self.setup_event(host="antigravity", target=AG)
        bridge.pump(self.home, "antigravity", AG, remaining=90)
        key = "native/" + e + "/1"
        text = bridge.consume(self.home, AG, key)
        with self.assertRaises(ValueError):
            bridge.consume(self.home, AG, key)
        append(self.ag, sim.ag_message(prompt=text), sim.ag_call())
        with closing(Broker(self.home, e)) as b:
            token, confirm = receive(b)
            answer = count(confirm())
        data = dict(
            hookEventName="Stop",
            conversationId=AG,
            rootConversationId=AG,
            fullyIdle=False,
            transcriptPath=str(self.ag),
            terminationReason="USER_CANCELED",
        )
        for _ in range(2):
            hook.process(self.home, "antigravity", AG, e, 1, data, 11.0)
        with closing(Broker(self.home, e)) as b:
            self.assertEqual(b.meta()["stop"]["proof"]["source"], "antigravity.Stop")
            self.assertEqual(b.meta()["stop"]["proof"]["turn"], "step-10")
            self.assertEqual(b.status()["events"].count("revoked"), 1)
            with self.assertRaises(ValueError):
                b.handle("submit", dict(event=e, token=token, answer=answer), "antigravity", AG)
        self.assertEqual(bridge.pump(self.home, "antigravity", AG)["status"], "paused")
        self.send.assert_called_once()

    def test_resume_original_slot_with_new_generation_after_cancel(self):
        e = self.setup_event(host="antigravity", target=AG)
        bridge.pump(self.home, "antigravity", AG, remaining=90)
        text = bridge.consume(self.home, AG, "native/" + e + "/1")
        append(self.ag, sim.ag_message(prompt=text), sim.ag_call())
        data = dict(
            hookEventName="Stop",
            conversationId=AG,
            rootConversationId=AG,
            fullyIdle=True,
            transcriptPath=str(self.ag),
            terminationReason="USER_CANCELED",
        )
        with closing(Broker(self.home, e)) as b:
            token, confirm = receive(b)
            old = count(confirm())
            hook.process(self.home, "antigravity", AG, e, 1, data, 11.0)
            with self.assertRaisesRegex(ValueError, "不能改派"):
                b.control("resume", host="codex", thread=sim.TARGET)
            self.assertEqual(b.meta()["phase"], "paused")
            self.assertEqual(b.control("resume")["generation"], 2)
        bridge.supervise(self.home, e, seconds=0.05, remaining=90)
        self.assertEqual(self.send.call_count, 2)
        self.send.assert_called_with(self.home, "native/" + e + "/2")
        text2 = bridge.consume(self.home, AG, "native/" + e + "/2")
        self.assertNotEqual(text, text2)
        append(self.ag, sim.ag_message(12, text2), sim.ag_call(13))
        with closing(Broker(self.home, e)) as b:
            new, confirm = receive(b)
            request = confirm()
            self.assertEqual(request["resume"]["last_stop"], "native_interrupt")
            self.assertNotEqual(new, token)
            with self.assertRaises(ValueError):
                b.handle("submit", dict(event=e, token=token, answer=old), "antigravity", AG)
            hook.process(self.home, "antigravity", AG, e, 1, data, 14.0)
            self.assertEqual(b.meta()["phase"], "confirmed")
            saved = b.handle(
                "submit", dict(event=e, token=new, answer=count(request)), "antigravity", AG
            )
        append(
            self.ag,
            sim.step(14, "GENERIC", content=sim.receipt(saved["candidate"]), exit_code=0),
            sim.ag_final(15),
        )
        self.assertEqual(bridge.reconcile(self.home, e)["status"], "review")

    def test_restart_after_mailbox_and_hook_preparation_sends_once(self):
        e = self.setup_event(host="antigravity", target=AG)
        scheduler.run_once(self.home)
        relay.deliver(self.home, e, 90)
        with closing(Broker(self.home, e)) as b:
            self.assertTrue(hook.specification(self.home, b.meta()))
        self.send.assert_not_called()
        for _ in range(2):
            bridge.supervise(self.home, e, seconds=0.05, remaining=90)
        self.send.assert_called_once_with(self.home, "native/" + e + "/1")
        with patch("sys.executable", "different/pythonw.exe"):
            text = bridge.consume(self.home, AG, "native/" + e + "/1")
        self.assertNotIn("different/pythonw.exe", text)
        self.assertIn('"event":"' + e + '"', text)

    def test_became_busy_during_sidecar_delivery(self):
        e = self.setup_event(host="antigravity", target=AG)
        bridge.pump(self.home, "antigravity", AG, remaining=90)
        with scheduler.Scheduler(self.home) as q:
            q.presence(AG, "busy")
        with self.assertRaisesRegex(ValueError, "忙碌"):
            bridge.consume(self.home, AG, "native/" + e + "/1")
        self.assertEqual(bridge.trace(self.home, e)["chain"][0]["claims"], 0)

    def test_hook_absent_then_registered_and_removed_before_send(self):
        e = self.setup_event(host="antigravity", target=AG)
        self.registered.return_value = False
        self.assertEqual(
            bridge.supervise(self.home, e, seconds=0.05, remaining=90)["status"], "stop_hook_needed"
        )
        self.send.assert_not_called()
        with closing(Broker(self.home, e)) as b:
            self.assertNotIn("native_link", b.meta())
            self.assertTrue(hook.specification(self.home, b.meta()))
        self.registered.return_value = True
        bridge.supervise(self.home, e, seconds=0.05, remaining=90)
        self.send.assert_called_once()
        self.registered.return_value = False
        with self.assertRaises(ValueError):
            bridge.consume(self.home, AG, "native/" + e + "/1")

    def test_early_ag_cancel_needs_reconciliation_not_a_verified_claim(self):
        e = self.setup_event(host="antigravity", target=AG)
        bridge.pump(self.home, "antigravity", AG, remaining=90)
        text = bridge.consume(self.home, AG, "native/" + e + "/1")
        append(self.ag, sim.ag_message(prompt=text))
        data = dict(
            hookEventName="Stop",
            conversationId=AG,
            rootConversationId=AG,
            fullyIdle=True,
            transcriptPath=str(self.ag),
            terminationReason="USER_CANCELED",
        )
        hook.process(self.home, "antigravity", AG, e, 1, data, 11.0)
        with closing(Broker(self.home, e)) as b:
            self.assertEqual(b.meta()["stop"]["reason"], "reconcile_cancel")
            self.assertNotIn("native_stop", b.status()["events"])
            self.assertEqual(b.meta()["claims"], 0)

    def test_sequence_requires_business_order_and_cannot_skip_first_stage(self):
        d = load(SAMPLES / "edition-plan.json")
        steps = list(reversed(d["sequence"]))
        with self.assertRaisesRegex(ValueError, "段序"):
            plan.check({**d, "sequence": steps, "scope": steps[0]["scope"]})
        with self.assertRaises(ValueError):
            plan.check({**self.inventory, "sequence": steps})

    def test_approved_result_drives_only_bound_successor(self):
        d = load(SAMPLES / "edition-plan.json")
        self.stack.enter_context(patch("jobs.edition.adapter._read", return_value=material()))
        self.stack.enter_context(
            patch(
                "jobs.edition.memory.compare_candidate",
                return_value={
                    "summary": {},
                    "baseline": {"reference_hash": "a" * 64},
                    "next": {"paragraph": 86},
                },
            )
        )
        e = self.setup_event(d)
        self.codex()
        with closing(Broker(self.home, e)) as b:
            token, confirm = receive(b)
            confirm()
            answer = synthetic_answer(b.seed["fixed"]["source"])
            b.handle("submit", dict(event=e, token=token, answer=answer), "codex", sim.TARGET)
        append(self.cd, sim.execution(sim.receipt(digest(answer))), sim.DONE)
        self.assertEqual(bridge.supervise(self.home, e, seconds=0.1)["status"], "review")
        self.send.assert_not_called()
        with closing(Broker(self.home, e)) as b:
            b.decide(b.rt.state()["entry"], "approve")
        result = bridge.supervise(self.home, e, seconds=0.1)
        self.assertEqual(result["status"], "offline_or_busy")
        with scheduler.Scheduler(self.home) as q:
            child = q.get(e)["child"]
            self.assertEqual(q.get(child)["trigger"], "result")
            self.assertEqual(q.get(child)["target"], AG)
            q.presence(AG, "online")
        bridge.supervise(self.home, e, seconds=0.1)
        self.send.assert_called_once_with(self.home, "native/" + child + "/1")
        with closing(Broker(self.home, child)) as b:
            self.assertEqual(b.seed["predecessor"]["candidate"], digest(answer))
            self.assertEqual(b.seed["base"]["batch"]["paragraphs"], [86, 87])
        self.assertEqual(bridge.close_batch(self.home, e, digest(answer))["next"], child)
        trail = bridge.trace(self.home, e)["chain"]
        self.assertEqual(trail[0]["successor"], trail[1]["event"])
        self.assertEqual(trail[1]["parent"], trail[0]["event"])
        self.assertEqual(trail[0]["decision"], "approve")
        self.assertEqual(trail[1]["claims"], 0)
        self.assertNotIn(sim.TARGET, str(trail))
        self.assertNotIn(str(self.home), str(trail))


class StopRegistration(TestCase):
    def test_registration_matches_only_the_bound_generation(self):
        with TemporaryDirectory() as tmp:
            h = Path(tmp).resolve()
            config = h / ".gemini" / "config" / "hooks.json"
            config.parent.mkdir(parents=True)
            m = dict(
                host="antigravity",
                thread=AG,
                notify="mailbox",
                schedule_attempt="a" * 32,
                event="b" * 32,
                phase="ready",
                claims=0,
                generation=1,
            )
            with patch.object(Path, "home", return_value=h):
                self.assertFalse(hook.registered_stop(h, m))
                spec = hook.specification(h, m)
                with (
                    patch.object(Path, "is_file", return_value=True),
                    patch.object(Path, "stat", return_value=type("Stat", (), {"st_nlink": 1})()),
                    patch.object(Path, "read_text", return_value=json.dumps(spec)) as load_spec,
                ):
                    self.assertTrue(hook.registered_stop(h, m))
                    self.assertFalse(hook.registered_stop(h, {**m, "generation": 2}))
                    self.assertFalse(hook.registered_stop(h, {**m, "thread": sim.TARGET}))
                    load_spec.return_value = '{"broken"'
                    self.assertFalse(hook.registered_stop(h, m))
