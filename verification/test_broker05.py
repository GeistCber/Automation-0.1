"""Offline delivery tests. Real SQLite, 0.4 graph and validator, synthetic copy only."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from copy import deepcopy
import json
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
from unittest import TestCase
from unittest.mock import Mock, patch

from actions04.demo import demo_seed
from jobs.descartes import Review
from jobs.translation import Translation
from kernel03.graph import digest
from pull05 import broker
from pull05.events import Inbox
from pull05 import hook, monitor, plan, relay, scheduler
from pull05.exercise import SAMPLES
from pull05.delivery import notice, second_reading
from pull05.dispatch import issue, follow
from pull05.session import tools


CODEX = "codex"
AGY = "antigravity"
THREAD = "11111111-1111-4111-8111-111111111111"
OTHER = "22222222-2222-4222-8222-222222222222"


class BrokerTest(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        seed = demo_seed()
        del seed["grants"]["sample.review"]
        seed["grants"]["codex.review"] = "model"
        seed.update(mode="live", model_limit=1)
        source = seed["fixed"]["source"]
        source["mode"] = "live"
        seed["base"] = {"batch": source["batch"]}
        job = Review(None)
        job.pairs = {r["line"]: r for r in source["rows"]}
        self.ack = dict(
            instance="example",
            revision=26,
            previous_executor="codex-app-server",
            last_batch="earlier",
            stop_reason="manual_hold",
            next_batch="sample",
            last_effect="last",
        )
        self.view = dict(
            instance="example",
            revision=26,
            previous_executor="codex-app-server",
            batches=[{"id": "earlier"}, source["batch"]],
            last_stop={"reason": "manual_hold"},
            receipts=[{"batch_id": "earlier", "effect_id": "last"}],
        )
        self.answer = {
            "attempt": source["attempt"],
            "batch": source["batch"]["id"],
            "rows": [
                {
                    **source["rows"][0],
                    "verdict": "证据不足",
                    "note": "离线样例文字过短，缺少语境，不能确认译文的准确性。",
                }
            ],
        }
        for stub in (
            patch.object(broker, "seed_from_copy", return_value=seed),
            patch.object(
                broker, "handoff_from_copy", return_value={"view": self.view, "expected": self.ack}
            ),
            patch.object(broker.Broker, "check_material", return_value=job),
        ):
            stub.start()
            self.addCleanup(stub.stop)
        self.event = broker.create(self.home, CODEX, THREAD)
        self.b = self.open_broker()

    def open_broker(self):
        obj = broker.Broker(self.home, self.event)
        self.addCleanup(obj.close)
        return obj

    def call(self, name, host=CODEX, thread=THREAD, **args):
        return self.b.handle(name, {"event": self.event, **args}, host, thread)

    def confirmed(self):
        token = self.call("claim")["token"]
        self.call("confirm", token=token, ack=self.ack)
        return token

    def synthetic_watch(self):
        # Exercise only the broker. No rollout, host configuration or desktop is accessed.
        with self.b.transaction() as m:
            m["watch"] = {k: m[k] for k in ("host", "thread", "generation")}
        self.b.notify(Mock(return_value={"status": "queued"}))
        return {"source": "codex.turn_aborted", "reason": "interrupted", "turn": "synthetic-turn"}

    def test_notification_is_not_a_claim_and_replay_is_suppressed(self):
        send = Mock(return_value={"status": "queued"})
        self.assertEqual(self.b.notify(send)["status"], "queued")
        self.assertEqual(broker.create(self.home, CODEX, THREAD, event=self.event), self.event)
        with self.assertRaises(ValueError):
            broker.create(self.home, CODEX, OTHER, event=self.event)
        reopened = self.open_broker()
        self.assertEqual(reopened.notify(send)["status"], "suppressed")
        send.assert_called_once_with(CODEX, THREAD, self.event)
        self.assertEqual(reopened.status()["claims"], 0)
        self.assertEqual(reopened.rt.state()["pending"]["status"], "ready")

    def test_uncertain_delivery_never_retries_automatically(self):
        send = Mock(side_effect=TimeoutError("no reply"))
        with self.assertRaises(TimeoutError):
            self.b.notify(send)
        reopened = self.open_broker()
        self.assertEqual(reopened.status()["notify"], "unknown")
        self.assertEqual(reopened.notify(send)["status"], "suppressed")
        self.assertEqual(send.call_count, 1)
        self.assertEqual(reopened.status()["claims"], 0)

    def test_concurrent_claim_has_one_winner_and_one_issued_event(self):
        gate = Barrier(2, timeout=10)

        def compete():
            with closing(broker.Broker(self.home, self.event)) as obj:
                gate.wait()
                try:
                    return obj.handle("claim", {"event": self.event}, CODEX, THREAD)["token"]
                except ValueError:
                    return None

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(compete) for _ in range(2)]
            winners = [f.result(timeout=15) for f in futures]
        self.assertEqual(winners.count(None), 1)
        self.assertEqual(self.b.status()["claims"], 1)
        self.assertEqual(self.b.status()["events"].count("claimed"), 1)
        self.assertEqual(self.b.rt.audit()["issued"], 2)  # prepare and one model action

    def test_crash_after_issue_does_not_issue_another_model_action(self):
        original = self.b.rt.claim

        def interrupted(rev):
            original(rev)
            raise RuntimeError("stopped between durable writes")

        with (
            patch.object(self.b.rt, "claim", side_effect=interrupted),
            self.assertRaises(RuntimeError),
        ):
            self.call("claim")
        self.b = self.open_broker()
        with self.assertRaises(ValueError):
            self.call("claim")
        self.assertEqual(self.b.rt.audit()["issued"], 2)
        self.assertEqual(self.b.status()["claims"], 1)
        self.assertEqual(self.b.notify(Mock())["status"], "suppressed")
        self.b.control("pause")
        with self.assertRaises(ValueError):
            self.b.control("resume")
        self.assertEqual(self.b.rt.state()["mode"], "paused")
        self.assertTrue(self.b.blocked())
        self.b.control("resume", text="已核对领取中断且未交付工作单")
        self.assertTrue(self.confirmed())
        self.assertEqual(self.b.audit()["issued"], 2)

    def test_wrong_host_thread_event_token_and_ack_are_refused(self):
        for host, thread in ((AGY, THREAD), (CODEX, OTHER)):
            with self.assertRaises(ValueError):
                self.call("claim", host, thread)
        with self.assertRaises(ValueError):
            self.call("claim", event="0" * 32)
        self.assertEqual(self.b.status()["claims"], 0)
        first = self.call("claim")
        self.assertEqual(first["view"], self.view)
        self.assertNotIn("work", first)
        self.assertNotIn("expected", first)
        token = first["token"]
        for supplied, ack in (
            ("wrong", self.ack),
            (token, {**self.ack, "stop_reason": "quota"}),
            (token, {**self.ack, "revision": 26.0}),
        ):
            with self.assertRaises(ValueError):
                self.call("confirm", token=supplied, ack=ack)
        with self.assertRaises(ValueError):
            self.call("submit", token=token, answer=self.answer)
        self.assertEqual(self.b.status()["phase"], "claimed")

    def test_paused_lease_rejected_after_restart_and_explicit_rebinding(self):
        token = self.confirmed()
        self.b.control("pause")
        self.b = self.open_broker()
        self.assertEqual(self.b.notify(Mock())["status"], "suppressed")
        with self.assertRaises(ValueError):
            self.call("submit", token=token, answer=self.answer)
        with self.assertRaises(ValueError):
            self.call("claim")
        self.b.control("resume", host=AGY, thread=OTHER)
        with self.assertRaises(ValueError):
            self.call("claim")
        fresh = self.call("claim", AGY, OTHER)["token"]
        self.assertNotEqual(fresh, token)
        self.call("confirm", AGY, OTHER, token=fresh, ack=self.ack)
        with self.assertRaises(ValueError):
            self.call("submit", AGY, OTHER, token=token, answer=self.answer)
        self.call("submit", AGY, OTHER, token=fresh, answer=self.answer)
        self.assertEqual(self.b.status()["generation"], 2)
        self.assertEqual(self.b.rt.audit()["issued"], 2)

    def test_correction_requires_reconfirmation_and_reaches_the_review(self):
        token = self.confirmed()
        self.b.control("correct", text="保留原拼写")
        with self.assertRaises(ValueError):
            self.call("submit", token=token, answer=self.answer)
        order = self.call("confirm", token=token, ack=self.ack)
        self.assertEqual(order["instruction"], "保留原拼写")
        permit = order["submit_token"]
        with self.assertRaisesRegex(ValueError, "失效"):
            self.call("submit", token=token, answer=self.answer)
        with self.assertRaisesRegex(ValueError, "纠正"):
            self.call("submit", token=permit, answer=self.answer)
        revised = {**self.answer, "attempt": order["correction"]["attempt"]}
        with self.assertRaisesRegex(ValueError, "旧稿"):
            self.call("submit", token=permit, answer=revised)
        revised["rows"][0]["note"] += " "
        with self.assertRaisesRegex(ValueError, "旧稿"):
            self.call("submit", token=permit, answer=revised)
        revised["rows"][0]["note"] = "已按新要求重新核对原拼写，证据仍然不足。"
        self.call("submit", token=permit, answer=revised)
        self.b.verify(THREAD, "observed-turn")
        self.assertEqual(self.b.rt.state()["facts"]["evidence"]["correction"], order["correction"])
        self.assertEqual(self.b.rt.state()["facts"]["evidence"]["instruction"], "保留原拼写")

    def test_pre_upgrade_correction_cannot_revive_a_confirmed_permit(self):
        token = self.confirmed()
        # Earlier databases kept the same ack and lease after a second confirm.
        with self.b.transaction() as m:
            m["instruction"] = "复查拼写。"
            self.b.log("correct", generation=1, instruction=m["instruction"])
            self.b.log("confirmed", ack=digest(self.ack))
        with self.assertRaisesRegex(ValueError, "失效"):
            self.call("submit", token=token, answer=self.answer)
        self.b = self.open_broker()
        self.assertEqual(self.b.status()["phase"], "claimed")
        self.assertNotIn("ack", self.b.meta())
        reply = self.call("confirm", token=token, ack=self.ack)
        self.assertEqual(reply["correction"]["revision"], 1)
        self.assertNotEqual(reply["submit_token"], token)
        self.assertNotIn(reply["submit_token"], repr(self.b.status()))
        self.assertNotIn(reply["submit_token"], repr(self.b.audit()))
        self.assertNotIn(
            reply["submit_token"], repr(self.b.sql.execute("SELECT * FROM delivery").fetchall())
        )

    def test_prior_generation_cannot_edit_replay_history(self):
        token = self.confirmed()
        self.b.control("correct", text="保留异文")
        prior = self.call("confirm", token=token, ack=self.ack)
        self.b.control("pause")
        self.b.control("resume", text="重查异文来源")
        grant = self.call("claim")["token"]
        fresh = self.call("confirm", token=grant, ack=self.ack)
        self.assertEqual(fresh["correction"]["revision"], 2)
        before = self.b.meta()
        with self.assertRaisesRegex(ValueError, "失效"):
            self.call("submit", token=token, answer=self.answer)
        self.assertEqual(self.b.meta(), before)
        stale = {**self.answer, "attempt": prior["correction"]["attempt"]}
        with self.assertRaisesRegex(ValueError, "纠正"):
            self.call("submit", token=fresh["submit_token"], answer=stale)
        rewrapped = {**self.answer, "attempt": fresh["correction"]["attempt"]}
        with self.assertRaisesRegex(ValueError, "旧稿"):
            self.call("submit", token=fresh["submit_token"], answer=rewrapped)

    def test_correction_and_old_submit_cannot_both_commit(self):
        token = self.confirmed()
        gate = Barrier(2, timeout=10)

        def race(correct):
            with closing(broker.Broker(self.home, self.event)) as b:
                gate.wait()
                try:
                    if correct:
                        b.control("correct", text="复查拼写")
                    else:
                        args = {"event": self.event, "token": token, "answer": self.answer}
                        b.handle("submit", args, CODEX, THREAD)
                    return True
                except ValueError:
                    return False

        with ThreadPoolExecutor(max_workers=2) as pool:
            corrected, stored = pool.map(race, [True, False])
        self.assertNotEqual(corrected, stored)
        m = self.b.meta()
        self.assertEqual("candidate" in m, stored)
        self.assertEqual("correction" in m, corrected)
        self.assertEqual(m["phase"], "claimed" if corrected else "submitted")

    def test_correction_rollback_and_retry_cannot_restore_first_permit(self):
        token = self.confirmed()
        self.b.control("correct", text="核对原拼写")
        first = self.call("confirm", token=token, ack=self.ack)
        self.b.control("correct", text="核对原拼写")
        with self.assertRaises(ValueError):
            self.call("confirm", token=token, ack={**self.ack, "revision": 0})
        self.assertNotIn("submit_token", self.b.meta())
        self.assertNotIn("ack", self.b.meta())
        second = self.call("confirm", token=token, ack=self.ack)
        self.assertNotEqual(first["submit_token"], second["submit_token"])
        self.assertNotEqual(first["work"], second["work"])
        with self.b.transaction() as m:
            m["instruction"] = "擅自改写"
        with self.assertRaisesRegex(ValueError, "签发版本"):
            self.b.audit()
        with self.assertRaisesRegex(ValueError, "签发版本"):
            self.call("confirm", token=token, ack=self.ack)

    def test_duplicate_conflict_and_human_review_boundary(self):
        token = self.confirmed()
        row = self.answer["rows"][0]
        wrong = {**self.answer, "rows": [{**row, "latin": "invalid quotation"}]}
        with self.assertRaises((ValueError, AssertionError, RuntimeError)):
            self.call("submit", token=token, answer=wrong)
        self.assertEqual(self.b.status()["phase"], "confirmed")
        self.assertEqual(self.call("submit", token=token, answer=self.answer)["status"], "stored")
        self.assertEqual(
            self.call("submit", token=token, answer=self.answer)["status"], "duplicate"
        )
        other = {**self.answer, "rows": [{**row, "verdict": "疑有出入"}]}
        with self.assertRaises(ValueError):
            self.call("submit", token=token, answer=other)
        self.b.control("pause")
        self.b = self.open_broker()
        with self.assertRaises(ValueError):
            self.b.control("resume", host=AGY, thread=OTHER)
        self.assertEqual(self.b.control("resume")["phase"], "submitted")
        with self.assertRaises(ValueError):
            self.call("claim")
        for thread, turn in ((OTHER, "record"), (THREAD, "")):
            with self.assertRaises(ValueError):
                self.b.verify(thread, turn)
        state = self.b.verify(THREAD, "observed-turn")
        self.assertEqual((state["phase"], state["stage"]), ("review", "human"))
        self.assertEqual(self.b.verify(THREAD, "observed-turn"), state)
        # Pausing a stored result revoked the lease even though verification resumed.
        with self.assertRaises(ValueError):
            self.call("submit", token=token, answer=self.answer)
        self.assertEqual(self.b.status()["events"].count("stored"), 1)
        facts = self.b.rt.state()["facts"]
        self.assertNotIn("decision", facts)
        self.assertEqual(facts["proof"]["candidate"], digest(self.answer))
        self.assertEqual(facts["proof"]["matched_quotes"], 2)
        self.assertEqual(self.b.rt.audit()["received"], 3)

    def test_stop_from_window_invalidates_token_and_blocks_replay(self):
        token = self.confirmed()
        self.assertEqual(self.call("stop", token=token)["status"], "paused")
        self.assertEqual(self.open_broker().notify(Mock())["status"], "suppressed")
        with self.assertRaises(ValueError):
            self.call("submit", token=token, answer=self.answer)
        self.b.control("resume", host=AGY, thread=OTHER)
        with self.assertRaises(ValueError):
            self.call("stop", token=token)
        self.assertNotEqual(self.call("claim", AGY, OTHER)["token"], token)

    def test_native_stop_requires_current_watch_and_exact_interruption(self):
        proof = self.synthetic_watch()
        token = self.confirmed()
        before = self.b.rt.state()
        watch = self.b.meta()["watch"]
        for wrong in (
            None,
            {**watch, "host": AGY},
            {**watch, "thread": OTHER},
            {**watch, "generation": 2},
        ):
            with self.subTest(watch=wrong):
                with self.b.transaction() as m:
                    if wrong is None:
                        m.pop("watch")
                    else:
                        m["watch"] = wrong
                with self.assertRaises(ValueError):
                    self.b.native_stop(THREAD, 1, proof)
        with self.b.transaction() as m:
            m["watch"] = watch
        for thread, generation, record in (
            (OTHER, 1, proof),
            (THREAD, 2, proof),
            (THREAD, 1, {**proof, "turn": " "}),
            (THREAD, 1, {**proof, "reason": "timeout"}),
            (THREAD, 1, {**proof, "source": "antigravity.Stop", "reason": "USER_CANCELED"}),
        ):
            with (
                self.subTest(thread=thread, generation=generation, record=record),
                self.assertRaises(ValueError),
            ):
                self.b.native_stop(thread, generation, record)
        self.assertEqual(self.b.rt.state(), before)
        self.assertEqual(self.b.meta()["lease"], token)
        self.assertFalse(self.b.blocked())

    def test_native_pause_survives_reopen_and_rejects_old_token_on_same_thread(self):
        proof = self.synthetic_watch()
        old = self.confirmed()
        before = self.b.rt.state()
        self.assertTrue(self.b.native_stop(THREAD, 1, proof))
        self.b.close()
        self.b = self.open_broker()
        self.assertFalse(self.b.native_stop(THREAD, 1, proof))
        paused = self.b.status()
        self.assertEqual((paused["phase"], paused["runtime_mode"]), ("paused", "paused"))
        self.assertEqual(paused["revision"], before["rev"] + 1)
        self.assertEqual(paused["events"].count("native_stop"), 1)
        self.assertEqual(self.b.rt.state()["last_stop"]["proof"], proof)
        self.assertEqual(self.b.rt.state()["pending"]["status"], "held")
        self.assertIsNone(self.b.meta()["lease"])
        self.assertTrue(paused["blocked"])
        self.assertEqual(self.b.audit()["issued"], 2)
        for name, args in (
            ("claim", {}),
            ("confirm", {"token": old, "ack": self.ack}),
            ("submit", {"token": old, "answer": self.answer}),
        ):
            with self.subTest(action=name), self.assertRaises(ValueError):
                self.call(name, **args)
        self.assertEqual(self.b.status(), paused)
        self.assertNotIn("answer", self.b.meta())
        self.b.control("resume")
        self.assertFalse(self.b.blocked())
        self.assertEqual(self.b.rt.state()["entry"], before["entry"])
        self.assertEqual(self.b.rt.state()["facts"], before["facts"])
        fresh = self.confirmed()
        self.assertNotEqual(fresh, old)
        with self.assertRaises(ValueError):
            self.b.native_stop(THREAD, 1, proof)
        with self.assertRaises(ValueError):
            self.call("stop", token=old)
        with self.assertRaises(ValueError):
            self.call("submit", token=old, answer=self.answer)
        self.call("submit", token=fresh, answer=self.answer)
        self.b.verify(THREAD, "next-turn")
        self.assertEqual(self.b.rt.state()["facts"]["evidence"]["generation"], 2)
        self.assertEqual(self.b.audit()["issued"], 3)  # prepare, one model action, verify

    def test_native_stop_rolls_back_runtime_lease_and_scope_together(self):
        proof = self.synthetic_watch()
        token = self.confirmed()
        before = self.b.status()
        with (
            patch.object(self.b, "log", side_effect=RuntimeError("interrupted")),
            self.assertRaises(RuntimeError),
        ):
            self.b.native_stop(THREAD, 1, proof)
        self.b = self.open_broker()
        self.assertEqual(self.b.status(), before)
        self.assertEqual(self.b.meta()["lease"], token)
        self.assertTrue(self.b.native_stop(THREAD, 1, proof))
        self.assertEqual(self.b.audit()["events"], before["revision"] + 1)

    def ag_fixture(self):
        event = broker.create(self.home, AGY, OTHER)
        obj = broker.Broker(self.home, event)
        self.addCleanup(obj.close)
        path = self.home / OTHER / ".system_generated/logs/transcript.jsonl"
        path.parent.mkdir(parents=True)
        path.write_bytes(b'{"type":"USER_INPUT"}\n')
        data = dict(
            hookEventName="Stop",
            conversationId=OTHER,
            rootConversationId=OTHER,
            fullyIdle=False,
            transcriptPath=str(path),
            terminationReason="USER_CANCELED",
        )

        def invoke(generation=1, **delta):
            return hook.process(self.home, AGY, OTHER, event, generation, {**data, **delta}, 10.0)

        invoke(terminationReason="NO_TOOL_CALL", fullyIdle=True)
        self.assertIn("hook_control", obj.status()["events"])
        monitor.arm(self.home, event, brain=self.home)
        obj.notify(Mock(return_value={"status": "sent_unconfirmed"}))
        with path.open("a", encoding="utf8") as f:
            row = dict(
                type="SYSTEM_MESSAGE",
                step_index=17,
                content=(
                    "<SYSTEM_MESSAGE>\n[Message] timestamp=now sender=system "
                    "priority=MESSAGE_PRIORITY_HIGH content="
                    + notice(event)
                    + "\n</SYSTEM_MESSAGE>"
                ),
            )
            f.write(json.dumps(row) + "\n")
        obj.handle("claim", {"event": event}, AGY, OTHER)
        return obj, invoke, path

    def test_stop_callback_only_own_top_level_generation_and_cancel(self):
        obj, invoke, path = self.ag_fixture()
        for delta in (
            dict(hookEventName="PreInvocation"),
            dict(conversationId=THREAD),
            dict(rootConversationId=THREAD),
            dict(transcriptPath=str(self.home)),
            dict(generation=2),
            dict(fullyIdle="true"),
            *(
                dict(terminationReason=r)
                for r in ("NO_TOOL_CALL", "ERROR", "MAX_TOKEN_BUDGET_EXCEEDED")
            ),
        ):
            self.assertIsNone(invoke(**delta))
            self.assertEqual(obj.status()["phase"], "claimed")
        self.assertTrue(invoke(executionNum=0))
        self.assertFalse(invoke(executionNum=0))
        proof = obj.status()["stop"]["proof"]
        self.assertEqual((proof["turn"], proof["fully_idle"]), ("step-17", False))
        self.assertEqual(obj.status()["events"].count("revoked"), 1)
        self.assertEqual(obj.rt.state()["pending"]["status"], "held")
        obj.control("resume")
        self.assertIsNone(invoke())
        self.assertFalse(obj.blocked())

    def test_hook_spec_only_for_pending_generation_no_credentials(self):
        command = hook.specification(self.home, self.b.meta())["hooks"]["Interrupt"][0]["hooks"][0]
        self.assertEqual(command["timeout"], 3)
        self.assertIn(THREAD, command["command"])
        self.assertTrue(command["command"].endswith(self.event + " 1"))
        self.call("claim")
        with self.assertRaises(ValueError):
            hook.specification(self.home, self.b.meta())
        self.b.control("pause")
        self.b.control("resume", host=AGY, thread=OTHER)
        spec = hook.specification(self.home, self.b.meta())
        command = next(iter(spec.values()))["Stop"][0]["command"]
        self.assertIn(OTHER, command)
        self.assertNotIn(THREAD, command)
        self.assertTrue(command.endswith(self.event + " 2"))

    def test_separate_operator_readiness_is_scoped_and_cannot_include_work(self):
        records = [
            ("event_msg", dict(type="task_started", turn_id=OTHER)),
            (
                "event_msg",
                dict(
                    type="item_completed",
                    thread_id=THREAD,
                    turn_id=OTHER,
                    item=dict(type="UserMessage", content=[dict(type="text", text="可以开始\n")]),
                ),
            ),
            ("event_msg", dict(type="turn_aborted", turn_id=OTHER, reason="interrupted")),
        ]
        self.assertTrue(monitor._readiness_only(records, THREAD, OTHER))
        self.assertFalse(monitor._readiness_only(records, OTHER, OTHER))
        self.assertFalse(monitor._readiness_only(records, THREAD, THREAD))
        for extra in [
            ("response_item", dict(type="function_call")),
            ("response_item", dict(type="message", role="assistant")),
            records[1],
        ]:
            self.assertFalse(
                monitor._readiness_only(records[:-1] + [extra, records[-1]], THREAD, OTHER)
            )
        records[1][1]["item"]["content"][0]["text"] = "停止"
        self.assertFalse(monitor._readiness_only(records, THREAD, OTHER))

    def test_desktop_outbox_never_invokes_cli_or_claims_by_itself(self):
        import automation05

        path = self.home / "sessions" / ("rollout-token-" + THREAD + ".jsonl")
        path.parent.mkdir()
        path.write_text(
            json.dumps({"type": "session_meta", "payload": {"id": THREAD}}) + "\n", encoding="utf8"
        )
        with Inbox(self.home / "inbox05.sqlite3") as box:
            box.put("test", "external", {}, event=self.event)
        args = [
            "automation05.py",
            "wake",
            "--event",
            self.event,
            "--home",
            str(self.home),
            "--codex-home",
            str(self.home),
            "--thread",
            THREAD,
            "--stop-channel",
            "hook",
            "--review-only",
            "--desktop-outbox",
        ]
        with (
            patch("pull05.dispatch.codex_queue", side_effect=AssertionError("unexpected CLI")),
            patch("sys.argv", args),
            patch.dict("os.environ", CODEX_HOME=str(self.home), CODEX_THREAD_ID=OTHER),
        ):
            out = automation05.main()
            self.assertEqual(out["message"], notice(self.event))
            self.assertEqual(out["delivery"], {"status": "desktop_pending", "thread": THREAD})
            self.assertNotIn("message", automation05.main())
            self.assertEqual(self.b.meta()["claims"], 0)
            with self.assertRaises(ValueError):
                self.call("claim")
            with path.open("a", encoding="utf8") as f:
                for item in (
                    dict(type="task_started", turn_id="t1"),
                    dict(
                        type="item_completed",
                        turn_id="t1",
                        thread_id=THREAD,
                        item=dict(
                            type="FunctionCallOutput",
                            namespace="codex_app",
                            kind="delegation",
                            name="send_message_to_thread",
                            output=(
                                "<codex_delegation> "
                                f"<source_thread_id>{OTHER}</source_thread_id> "
                                f"<input>{out['message']}</input> </codex_delegation>"
                            ),
                        ),
                    ),
                ):
                    f.write(json.dumps({"type": "event_msg", "payload": item}) + "\n")
            token = self.confirmed()
            self.assertEqual(self.b.meta()["notify"], "delivered")
            self.assertEqual(self.b.meta()["watch"]["turn"], "t1")
            self.assertEqual(monitor.check(self.b), "hook_only")
            excerpt = {k: self.answer["rows"][0][k] for k in ("line", "latin", "chinese")}
            self.call("progress", token=token, **excerpt)
            with path.open("a", encoding="utf8") as f:
                f.write(
                    json.dumps(
                        dict(type="event_msg", payload=dict(type="task_complete", turn_id="t1"))
                    )
                    + "\n"
                )
            with patch(
                "pull05.delivery.codex_queue", side_effect=AssertionError("no CLI on reread")
            ):
                with self.assertRaises(ValueError):
                    monitor.reread(self.home, self.event)
                args = dict(desktop_source=OTHER, desktop_target=THREAD)
                dispatch = monitor.reread(self.home, self.event, **args)
                with self.assertRaises(ValueError):
                    monitor.reread(self.home, self.event, **args)
            self.assertEqual(dispatch["thread"], THREAD)
            with path.open("a", encoding="utf8") as f:
                for item in (
                    dict(type="task_started", turn_id="t2"),
                    dict(
                        type="item_completed",
                        turn_id="t2",
                        thread_id=THREAD,
                        item=dict(
                            type="FunctionCallOutput",
                            namespace="codex_app",
                            kind="delegation",
                            name="send_message_to_thread",
                            output=(
                                "<codex_delegation> "
                                f"<source_thread_id>{OTHER}</source_thread_id> "
                                f"<input>{dispatch['message']}</input> </codex_delegation>"
                            ),
                        ),
                    ),
                ):
                    f.write(json.dumps({"type": "event_msg", "payload": item}) + "\n")
            self.call("progress", token=token, **excerpt)
            self.assertEqual(self.b.meta()["watch"]["turn"], "t2")
            self.assertEqual(self.b.meta()["claims"], 1)
            self.assertEqual(self.b.status()["events"].count("reading_matched"), 1)

    def codex_fixture(self, channel=None, review_only=False):
        path = self.home / "sessions" / ("rollout-token-" + THREAD + ".jsonl")
        path.parent.mkdir()

        def emit(kind, **body):
            with path.open("a", encoding="utf8") as f:
                f.write(json.dumps({"type": kind, "payload": body}) + "\n")

        emit("session_meta", id=THREAD)
        monitor.arm(
            self.home, self.event, codex_home=self.home, channel=channel, review_only=review_only
        )
        self.b.notify(Mock(return_value={"status": "queued"}))
        emit("event_msg", type="task_started", turn_id="t1")
        emit(
            "event_msg",
            type="item_completed",
            thread_id=THREAD,
            turn_id="t1",
            item={"type": "UserMessage", "content": [{"type": "text", "text": notice(self.event)}]},
        )
        payload = {"hook_event_name": "Interrupt", "session_id": THREAD, "turn_id": "t1"}

        def invoke(**delta):
            return hook.process(self.home, CODEX, THREAD, self.event, 1, {**payload, **delta}, 10.0)

        def abort():
            emit("event_msg", type="turn_aborted", turn_id="t1", reason="interrupted")

        return invoke, abort

    def test_interrupt_hook_then_observer_only_one_stop(self):
        invoke, abort = self.codex_fixture()
        self.call("claim")
        self.assertTrue(invoke())
        abort()
        self.assertEqual(monitor.check(self.open_broker()), "paused")
        self.assertEqual(self.b.status()["events"].count("native_stop"), 1)
        self.assertEqual(self.b.status()["stop"]["proof"]["source"], "codex.Interrupt")

    def test_real_python_handler_with_synthetic_stdin_and_two_scoped_bindings(self):
        self.codex_fixture("hook", review_only=True)
        self.confirmed()
        other = broker.create(self.home, CODEX, THREAD)
        cmd = [
            sys.executable,
            "-I",
            "-S",
            "-B",
            "-X",
            "utf8",
            str(Path(hook.__file__).resolve()),
            CODEX,
            THREAD,
            str(self.home),
            other,
            "1",
            str(self.home),
            self.event,
            "1",
        ]
        for session in (OTHER, THREAD, THREAD):
            payload = {"hook_event_name": "Interrupt", "session_id": session, "turn_id": "t1"}
            ret = subprocess.run(
                cmd,
                input=json.dumps(payload).encode(),
                capture_output=True,
                cwd=self.home,
                timeout=5,
            )
            self.assertEqual((ret.returncode, ret.stdout, ret.stderr), (0, b"", b""))
            if session == OTHER:
                self.assertEqual(self.b.status()["phase"], "confirmed")
        self.assert_single_pause("codex.Interrupt")
        with closing(broker.Broker(self.home, other)) as sibling:
            self.assertEqual(sibling.status()["events"], ["ready"])

    def test_followup_is_real_progress_on_same_lease_and_different_turn(self):
        invoke, abort = self.codex_fixture("hook", review_only=True)
        token = self.confirmed()
        excerpt = {k: self.answer["rows"][0][k] for k in ("line", "latin", "chinese")}
        self.call("progress", token=token, **excerpt)
        path = Path(self.b.meta()["watch"]["path"])

        def emit(action, turn, **fields):
            with path.open("a", encoding="utf8") as f:
                f.write(
                    json.dumps(
                        {
                            "type": "event_msg",
                            "payload": {
                                "type": action,
                                "turn_id": turn,
                                "thread_id": THREAD,
                                **fields,
                            },
                        }
                    )
                    + "\n"
                )

        with patch("pull05.delivery.codex_queue") as queue:
            with self.assertRaises(ValueError):
                monitor.reread(self.home, self.event)
            emit("task_complete", "t1")
            monitor.reread(self.home, self.event)
            queue.assert_called_once_with(THREAD, self.event, self.home, reading=True)
        emit("task_started", "t2")
        emit(
            "item_completed",
            "t2",
            item={
                "type": "UserMessage",
                "content": [{"type": "text", "text": second_reading(self.event)}],
            },
        )
        self.call("progress", token=token, **excerpt)
        self.assertIsNone(invoke())
        self.assertTrue(invoke(turn_id="t2"))
        self.assertEqual(self.b.status()["claims"], 1)
        self.assertEqual(self.b.status()["stop"]["proof"]["turn"], "t2")
        self.assert_single_pause("codex.Interrupt", turn="t2")

    def assert_single_pause(self, first, second=None, *, turn="t1"):
        status = self.b.status()
        evidence = self.b.stop_evidence()
        self.assertEqual(evidence["pending"], "held")
        self.assertEqual(
            [(r["source"], r["applied"]) for r in evidence["signals"]],
            [(first, True)] + ([(second, False)] if second else []),
        )
        self.assertEqual((status["phase"], status["runtime_mode"]), ("paused", "paused"))
        self.assertTrue(status["blocked"])
        self.assertFalse(status["lease_active"])
        self.assertEqual(status["stop"]["proof"]["source"], first)
        self.assertEqual(status["events"].count("revoked"), 1)
        self.assertEqual([e["kind"] for e in self.b.rt.history()].count("pause"), 1)
        self.assertEqual(self.b.audit()["issued"], 2)
        rows = self.b.sql.execute(
            "SELECT kind,detail FROM delivery "
            "WHERE kind IN ('native_stop','stop_duplicate') ORDER BY seq"
        )
        signals = [(kind, json.loads(detail)) for kind, detail in rows]
        expected = [("native_stop", first)]
        if second:
            expected.append(("stop_duplicate", second))
        self.assertEqual([(kind, d["source"]) for kind, d in signals], expected)
        for _, detail in signals:
            self.assertEqual((detail["turn"], detail["generation"]), (turn, 1))

    def test_hook_only_never_uses_rollout_as_stop_proof(self):
        invoke, abort = self.codex_fixture("hook", review_only=True)
        self.confirmed()
        self.assertEqual(self.b.meta()["watch"]["turn"], "t1")
        abort()
        before = self.b.status()
        # Claim has already bound the turn. Neither observer nor hook may inspect its end.
        with patch.object(monitor.codex_stop, "_scan", side_effect=AssertionError("read rollout")):
            self.assertEqual(monitor.check(self.b), "hook_only")
            self.assertEqual(monitor.watch(self.home, self.event, 1)["observer"], "hook_only")
            for payload in ({"turn_id": "t2"}, {"session_id": OTHER}, {"hook_event_name": "Stop"}):
                self.assertIsNone(invoke(**payload))
            with self.assertRaises(ValueError):
                self.b.native_stop(
                    THREAD,
                    1,
                    {"source": "codex.turn_aborted", "turn": "t1", "reason": "interrupted"},
                )
            self.assertEqual(self.b.status(), before)
            self.assertTrue(invoke())
            invoke()
            self.assertEqual(monitor.check(self.b), "hook_only")
        self.assert_single_pause("codex.Interrupt")

    def test_dual_interrupt_first_then_rollout_is_a_diagnostic_only(self):
        invoke, abort = self.codex_fixture("dual", review_only=True)
        self.confirmed()
        self.assertTrue(invoke())
        self.assert_single_pause("codex.Interrupt")
        stopped = self.b.rt.state()
        abort()
        self.assertEqual(monitor.check(self.open_broker()), "paused")
        self.assertEqual(monitor.check(self.b), "paused")
        invoke()
        self.assert_single_pause("codex.Interrupt", "codex.turn_aborted")
        self.assertEqual(self.b.rt.state(), stopped)

    def test_dual_rollout_first_then_interrupt_is_a_diagnostic_only(self):
        invoke, abort = self.codex_fixture("dual", review_only=True)
        self.confirmed()
        abort()
        self.assertEqual(monitor.check(self.b), "paused")
        stopped = self.b.rt.state()
        self.assertIsNone(invoke(turn_id="unrelated"))
        self.assert_single_pause("codex.turn_aborted")
        self.assertFalse(invoke())
        self.assertFalse(invoke())
        self.assertEqual(monitor.check(self.open_broker()), "paused")
        self.assert_single_pause("codex.turn_aborted", "codex.Interrupt")
        self.assertEqual(self.b.rt.state(), stopped)

    def test_dual_reopen_recovers_missed_interrupt_without_reissuing(self):
        _, abort = self.codex_fixture("dual", review_only=True)
        token = self.confirmed()
        self.assertEqual(monitor.check(self.b), "watching")
        self.b.close()
        abort()  # Neither observer nor hook was running.
        self.b = self.open_broker()
        self.assertEqual(self.b.status()["phase"], "confirmed")
        self.assertEqual(monitor.check(self.b), "paused")
        self.assertEqual(monitor.check(self.open_broker()), "paused")
        with self.assertRaises(ValueError):
            self.call("confirm", token=token, ack=self.ack)
        self.assertEqual(self.b.notify(Mock())["status"], "suppressed")
        self.assert_single_pause("codex.turn_aborted")

    def test_progress_requires_exact_confirmed_excerpts_and_cannot_submit_in_review_only(self):
        invoke, _ = self.codex_fixture("hook", review_only=True)
        token = self.call("claim")["token"]
        row = self.answer["rows"][0]
        args = {field: row[field] for field in ("latin", "chinese", "line")}
        with self.assertRaises(ValueError):
            self.call("progress", token=token, **args)
        self.call("confirm", token=token, ack=self.ack)
        before = self.b.rt.state()
        for wrong in ({"line": 99}, {"latin": args["latin"][:4]}, {"chinese": "不在副本中的句子"}):
            with self.subTest(wrong=wrong), self.assertRaises(ValueError):
                self.call("progress", token=token, **{**args, **wrong})
        self.assertEqual(self.call("progress", token=token, **args)["status"], "matched")
        self.assertEqual(self.call("progress", token=token, **args)["status"], "matched")
        with self.assertRaises(ValueError):
            self.call("submit", token=token, answer=self.answer)
        self.assertEqual(self.b.rt.state(), before)
        self.assertNotIn("answer", self.b.meta())
        self.assertTrue(invoke())
        with self.assertRaises(ValueError):
            self.call("progress", token=token, **args)
        recorded = self.b.sql.execute(
            "SELECT detail FROM delivery WHERE kind='review_progress'"
        ).fetchall()
        self.assertEqual(
            [json.loads(r[0]) for r in recorded],
            [
                {
                    "generation": 1,
                    "line": row["line"],
                    "excerpts": digest([row["latin"], row["chinese"]]),
                }
            ],
        )

    def test_ambiguous_cancel_kept_for_operator(self):
        obj, invoke, path = self.ag_fixture()
        with path.open("ab") as f:
            f.write(b'{"type":"USER_INPUT"}\n')
        invoke()
        self.assertEqual(obj.status()["stop"]["reason"], "reconcile_cancel")
        self.assertTrue(obj.blocked())
        self.assertNotIn("native_stop", obj.status()["events"])
        with self.assertRaises(ValueError):
            obj.control("resume")

    def test_previously_issued_other_lease_frozen_on_same_batch(self):
        token = self.confirmed()
        obj, invoke, path = self.ag_fixture()
        self.assertTrue(invoke())
        self.assertFalse(self.b.status()["lease_active"])
        with self.assertRaises(ValueError):
            self.call("submit", token=token, answer=self.answer)
        self.assertNotIn("stored", self.b.status()["events"])

    def test_native_stop_racing_submission_preserves_only_an_already_stored_result(self):
        proof = self.synthetic_watch()
        token = self.confirmed()
        gate = Barrier(2, timeout=10)

        def compete(stop):
            with closing(broker.Broker(self.home, self.event)) as obj:
                gate.wait()
                if stop:
                    return obj.native_stop(THREAD, 1, proof)
                try:
                    reply = obj.handle(
                        "submit",
                        {"event": self.event, "token": token, "answer": self.answer},
                        CODEX,
                        THREAD,
                    )
                except ValueError:
                    return "revoked"
                return reply["status"]

        with ThreadPoolExecutor(max_workers=2) as pool:
            stopped, submitted = [pool.submit(compete, x) for x in (True, False)]
            self.assertTrue(stopped.result(timeout=15))
            outcome = submitted.result(timeout=15)
        self.assertIn(outcome, ("stored", "revoked"))
        m = self.b.meta()
        self.assertEqual(m["phase"], "paused")
        self.assertEqual(m["held"], "submitted" if outcome == "stored" else "confirmed")
        self.assertEqual(m.get("answer"), self.answer if outcome == "stored" else None)
        self.assertEqual(self.b.status()["events"].count("stored"), int(outcome == "stored"))
        self.assertEqual(self.b.audit()["issued"], 2)
        with self.assertRaises(ValueError):
            self.call("submit", token=token, answer=self.answer)

    def test_queued_translation_uses_frozen_flow_for_the_original_pause_scope(self):
        definition = {**plan.read_definition(SAMPLES / "review-plan.json"), "scope": [1]}
        plan.install(self.home, definition)
        plan.bind(self.home, AGY, OTHER, self.home)
        event = relay.schedule(self.home, "old-scope", definition["name"], AGY, OTHER, "external")
        self.b.control("pause")
        with scheduler.Scheduler(self.home) as q:
            q.presence(OTHER, "online")
        scheduler.run_once(self.home)
        with patch.object(Translation, "flow_path", self.home / "unavailable.json"):
            self.assertEqual(relay.deliver(self.home, event, 90)["delivery"], "suppressed")
        with closing(broker.Broker(self.home, event)) as other:
            self.assertEqual(other.scope, self.b.scope)
            self.assertTrue(other.blocked())
            self.assertEqual(other.status()["claims"], 0)

    def test_scope_blocks_other_host_and_new_event_but_not_other_batch(self):
        proof = self.synthetic_watch()
        self.confirmed()
        self.b.native_stop(THREAD, 1, proof)
        retry = broker.create(self.home, AGY, OTHER, instruction="same work, new event")
        with closing(broker.Broker(self.home, retry)) as other:
            send = Mock()
            self.assertTrue(other.blocked())
            self.assertEqual(other.notify(send)["status"], "suppressed")
            send.assert_not_called()
            with self.assertRaises(ValueError):
                other.handle("claim", {"event": retry}, AGY, OTHER)
            with self.assertRaises(ValueError):
                other.control("resume")
            self.assertTrue(self.b.blocked())
        seed = deepcopy(broker.seed_from_copy(self.home))
        seed["base"]["batch"]["id"] = "another-batch"
        seed["fixed"]["source"]["batch"]["id"] = "another-batch"
        with patch.object(broker, "seed_from_copy", return_value=seed):
            separate = broker.create(self.home, CODEX, OTHER)
        with closing(broker.Broker(self.home, separate)) as other:
            self.assertFalse(other.blocked())
            self.assertEqual(
                other.notify(Mock(return_value={"status": "queued"}))["status"], "queued"
            )

    def test_busy_thread_defers_another_event_and_no_notification_before_due(self):
        next_event = broker.create(self.home, CODEX, THREAD)
        with Inbox(self.home / "inbox05.sqlite3") as box:
            box.put("first", "external", {}, event=self.event)
            box.put("second", "manual", {}, event=next_event)
            future = broker.create(self.home, CODEX, OTHER)
            box.put("future", "timer", {}, event=future, due=4900000000)
        with patch("pull05.dispatch.codex_queue", return_value={"status": "queued"}) as send:
            self.assertEqual(issue(self.home, future)["delivery"], "deferred_or_already_dispatched")
            issue(self.home, self.event)
            self.assertEqual(issue(self.home, next_event)["delivery"], "busy_deferred")
            self.assertEqual(send.call_count, 1)
            self.b.control("pause")
            self.assertEqual(issue(self.home, next_event)["delivery"], "suppressed")
            self.assertEqual(send.call_count, 1)
            with Inbox(self.home / "inbox05.sqlite3") as box:
                self.assertEqual(box.get(next_event)["state"], "pending")

    def test_tool_rejects_wrong_environment_and_early_request(self):
        fn = tools(self.home, CODEX)
        with patch.dict("os.environ", CODEX_THREAD_ID=THREAD), self.assertRaises(ValueError):
            fn("claim", {"event": self.event})
        self.b.notify(Mock(return_value={"status": "queued"}))
        with patch.dict("os.environ", CODEX_THREAD_ID=OTHER), self.assertRaises(ValueError):
            fn("claim", {"event": self.event})
        with patch.dict("os.environ", CODEX_THREAD_ID=THREAD):
            self.assertIn("view", fn("claim", {"event": self.event}))

    def test_verified_result_causes_only_one_followup(self):
        with self.assertRaises(ValueError):
            follow(self.home, self.b, CODEX, OTHER, "check")
        token = self.confirmed()
        self.call("submit", token=token, answer=self.answer)
        self.b.verify(THREAD, "native-ui")
        with patch("pull05.dispatch.codex_queue", return_value={"status": "queued"}) as send:
            first = follow(self.home, self.b, CODEX, OTHER, "check")
            again = follow(self.home, self.b, CODEX, OTHER, "check")
            self.assertEqual(first["event"], again["event"])
            send.assert_called_once()
        with closing(broker.Broker(self.home, first["event"])) as child:
            self.assertEqual(child.seed["predecessor"]["candidate"], digest(self.answer))

    def test_modified_material_cannot_be_submitted(self):
        token = self.confirmed()
        with patch.object(self.b, "check_material", side_effect=ValueError("输入有变化")):
            with self.assertRaises(ValueError):
                self.call("submit", token=token, answer=self.answer)
        self.assertNotIn("answer", self.b.meta())

    def test_explicit_decision_binds_exact_candidate(self):
        token = self.confirmed()
        self.call("submit", token=token, answer=self.answer)
        self.b.verify(THREAD, "native-ui")
        with self.assertRaises(ValueError):
            self.b.decide(token, "approve")
        key = self.b.rt.state()["entry"]
        self.assertEqual(self.b.decide(key, "reject")["stage"], "rejected")
        with self.assertRaises(ValueError):
            self.b.decide(key, "approve")
        self.assertEqual(self.b.audit()["received"], 4)
        self.assertEqual(self.b.status()["events"].count("decision"), 1)

    def test_claim_budget_is_frozen(self):
        for _ in range(self.b.rules["max_claims"]):
            self.call("claim")
            self.b.control("pause")
            self.b.control("resume")
        with self.assertRaises(ValueError):
            self.call("claim")

    def test_interrupted_verification_reuses_the_stored_answer_and_original_turn(self):
        token = self.confirmed()
        self.call("submit", token=token, answer=self.answer)
        with patch.object(self.b.rt, "advance", side_effect=RuntimeError("interruption")):
            with self.assertRaises(RuntimeError):
                self.b.verify(THREAD, "observed-turn")
        self.b = self.open_broker()
        self.assertEqual(self.b.status()["phase"], "checking")
        self.assertEqual(self.b.rt.state()["pending"]["status"], "received")
        with self.assertRaises(ValueError):
            self.b.verify(THREAD, "wrong-turn")
        self.assertEqual(self.b.verify(THREAD, "observed-turn")["phase"], "review")
        self.assertEqual(
            self.call("submit", token=token, answer=self.answer)["status"], "duplicate"
        )
        self.assertEqual(self.b.rt.audit()["received"], 3)
        self.assertEqual(self.b.status()["events"].count("verified"), 1)
