"""Offline only. Real temporary broker and synthetic, isolated transcript records."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, redirect_stderr
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
from unittest import TestCase
from unittest.mock import Mock, patch

from actions04.demo import demo_seed
from pull05 import agy_continue as ag
from pull05 import broker, monitor
from pull05.delivery import notice


THREAD = "11111111-1111-4111-8111-111111111111"
OTHER = "22222222-2222-4222-8222-222222222222"
HOST = "antigravity"


def record(kind, idx, body=""):
    value = {"type": kind, "step_index": idx, "content": body, "status": "DONE"}
    return (json.dumps(value, ensure_ascii=False) + "\n").encode()


def message(text, idx=38):
    return record(
        "SYSTEM_MESSAGE",
        idx,
        "<SYSTEM_MESSAGE>\n[Message] timestamp=now "
        "sender=system priority=MESSAGE_PRIORITY_HIGH content=" + text + "\n</SYSTEM_MESSAGE>",
    )


class ContinuationTest(TestCase):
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
        source["batch"].update(id="resp-4/D054/L11-12", lines=[11, 12])
        source["rows"] = [{**source["rows"][0], "line": n} for n in (11, 12)]
        seed["base"] = {"batch": source["batch"]}
        for stub in (
            patch.object(broker, "seed_from_copy", return_value=seed),
            patch.object(
                broker, "handoff_from_copy", return_value={"view": {}, "expected": {"revision": 26}}
            ),
            patch.object(broker.Broker, "check_material"),
        ):
            stub.start()
            self.addCleanup(stub.stop)
        self.event = broker.create(self.home, HOST, THREAD, instruction="原演示")
        self.args = (self.home, self.event, THREAD, 1)
        self.b = broker.Broker(self.home, self.event)
        self.addCleanup(self.b.close)
        self.path = self.home / THREAD / ".system_generated/logs/transcript.jsonl"
        self.path.parent.mkdir(parents=True)
        self.history = record("USER_INPUT", 36, "演示准备")
        self.path.write_bytes(self.history)
        monitor.arm(self.home, self.event, brain=self.home, probe_seconds=180)
        self.send = Mock(return_value={"status": "sidecar_queued"})
        self.b.notify(self.send)
        self.original = self.history + message(notice(self.event), 37)
        self.path.write_bytes(self.original)

    def test_outbox_one_clarification_then_scoped_cancel(self):
        from pull05.hook import specification

        spec = specification(self.home, self.b.meta())
        self.assertIn(self.event, next(iter(spec.values()))["Stop"][0]["command"])
        from pull05.delivery import clarification, channel
        from pull05.hook import process

        with closing(channel(self.home)) as db, db:
            db.execute("INSERT INTO app VALUES(1,?,1,'listening')", (THREAD,))
            db.execute("INSERT INTO notices VALUES(?,'sent_unconfirmed')", (self.event,))
        with patch("pull05.delivery.signal", return_value="pending") as enqueue:
            response = ag.main(
                [
                    "prepare",
                    "--home",
                    str(self.home),
                    "--event",
                    self.event,
                    "--thread",
                    THREAD,
                    "--generation",
                    "1",
                    "--quota-confirmed",
                    "--send",
                ]
            )
            self.assertEqual(response["clarification"], "pending")
            enqueue.assert_called_once_with(self.home, "continue/" + self.event)
        prompt = clarification(self.home, THREAD, self.event)
        with self.assertRaises(ValueError):
            clarification(self.home, THREAD, self.event)
        self.path.write_bytes(self.original + message(prompt))
        self.b.handle("claim", {"event": self.event}, HOST, THREAD)
        data = dict(
            hookEventName="Stop",
            conversationId=THREAD,
            rootConversationId=THREAD,
            fullyIdle=False,
            transcriptPath=str(self.path),
            terminationReason="USER_CANCELED",
        )
        self.assertTrue(process(self.home, HOST, THREAD, self.event, 1, data, 10.0))
        self.assertEqual(self.b.status()["stop"]["proof"]["turn"], "step-38")
        self.assertTrue(self.b.blocked())

    def test_clarification_checks_thread_and_intervening_work(self):
        from pull05.delivery import clarification

        ag.prepare(*self.args)
        with self.assertRaises(ValueError):
            clarification(self.home, OTHER, self.event)
        self.path.write_bytes(self.original + record("USER_INPUT", 38, "intervening"))
        with self.assertRaises(ValueError):
            clarification(self.home, THREAD, self.event)
        self.assertNotIn("clarification_sending", self.b.status()["events"])

    def test_patch_once_without_claim_or_redispatch(self):
        before = self.b.meta()
        state = self.b.rt.state()
        result = ag.prepare(*self.args)
        with closing(broker.Broker(self.home, self.event)) as reopened:
            after = reopened.meta()
            self.assertEqual(state, reopened.rt.state())
            self.assertEqual(reopened.notify(self.send)["status"], "suppressed")
            self.assertEqual(self.send.call_count, 1)
        for name in (
            "event",
            "generation",
            "thread",
            "revision",
            "claims",
            "phase",
            "notify",
            "lease",
        ):
            self.assertEqual(before[name], after[name])
        watch = after["watch"]
        proof = watch["agy_continuation"]
        self.assertEqual(proof["original_step"], 37)
        self.assertEqual(proof["original_instruction"], "原演示")
        self.assertEqual(watch["offset"], len(self.history))
        self.assertEqual(proof["offset"], len(self.original))
        self.assertEqual((proof["probe_seconds"], watch["probe_seconds"]), (180, 0))
        self.assertEqual(after["instruction"], ag.INSTRUCTION)
        self.assertIn("progress", result["prompt"])
        self.assertNotIn(notice(self.event), result["prompt"])
        self.assertEqual(result["prompt"], ag.continuation_prompt(self.event))
        with self.assertRaises(ValueError):
            ag.prepare(*self.args)
        self.assertEqual(self.b.status()["events"].count("agy_continue_prepared"), 1)

    def test_operator_quota_confirmation_is_required(self):
        before = self.b.meta()
        argv = [
            "prepare",
            "--home",
            str(self.home),
            "--event",
            self.event,
            "--thread",
            THREAD,
            "--generation",
            "1",
        ]
        with redirect_stderr(StringIO()), self.assertRaises(SystemExit):
            ag.main(argv)
        self.assertEqual(self.b.meta(), before)
        self.assertEqual(ag.main(argv + ["--quota-confirmed"])["event"], self.event)

    def test_concurrent_preparation_only_grants_one_prompt(self):
        gate = Barrier(2, timeout=8)

        def attempt():
            gate.wait()
            try:
                return ag.prepare(*self.args)["prompt"]
            except ValueError:
                return None

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(attempt) for _ in range(2)]
            values = [future.result(timeout=12) for future in futures]
        self.assertEqual(values.count(ag.continuation_prompt(self.event)), 1)
        self.assertEqual(values.count(None), 1)

    def test_unrelated_generation_claim_or_hold_refused(self):
        for thread, generation in ((OTHER, 1), (THREAD, 2)):
            with self.assertRaises(ValueError):
                ag.prepare(self.home, self.event, thread, generation)
        with self.b.sql:
            self.b.sql.execute(
                "INSERT INTO stops.holds VALUES(?,?,?)", (self.b.scope, "other", "manual_hold")
            )
        with self.assertRaises(ValueError):
            ag.prepare(*self.args)
        self.assertEqual(self.b.meta()["watch"]["probe_seconds"], 180)

    def test_already_claimed_refused(self):
        self.b.handle("claim", {"event": self.event}, HOST, THREAD)
        with self.assertRaises(ValueError):
            ag.prepare(*self.args)

    def test_original_notification_must_be_unique_and_idle(self):
        for history in (
            self.history,
            self.original[:-1],
            self.history + message(notice("0" * 32)),
            self.original + message(notice(self.event)),
            self.original + record("USER_INPUT", 38),
            self.original + record("GENERIC", 38),
            self.original + record("PLANNER_RESPONSE", 38, "上次已处理"),
        ):
            self.path.write_bytes(history)
            with self.assertRaises(ValueError):
                ag.prepare(*self.args)
        self.assertNotIn("agy_continuation", self.b.meta()["watch"])

    def test_match_continuation_during_work_without_final_answer(self):
        extra = message(ag.prepare(*self.args)["prompt"])
        watch = self.b.meta()["watch"]
        self.assertIsNone(ag.continuation_turn(self.path, watch, self.event))
        self.path.write_bytes(
            self.original + extra + record("PLANNER_RESPONSE", 39) + record("GENERIC", 40)
        )
        self.assertEqual(ag.continuation_turn(self.path, watch, self.event), "step-38")
        self.assertIsNone(ag.continuation_turn(self.path, watch, "0" * 32))
        self.assertIsNone(ag.continuation_turn(self.path, {**watch, "generation": 2}, self.event))
        self.assertIsNone(ag.continuation_turn(self.home / "unknown", watch, self.event))
        self.assertEqual(self.b.status()["claims"], 0)

    def test_ambiguous_replaced_partial_or_replayed_record_refused(self):
        text = ag.prepare(*self.args)["prompt"]
        extra = message(text)
        watch = self.b.meta()["watch"]
        for changed in (
            self.original + extra[:-1],
            self.original + extra + extra,
            self.original + message(text, 37),
            self.original + message(text + "改"),
            self.original + extra + record("USER_INPUT", 39),
            self.original + extra + message(notice(self.event), 39),
            self.original.replace(b"now", b"old") + extra,
        ):
            self.path.write_bytes(changed)
            self.assertIsNone(ag.continuation_turn(self.path, watch, self.event))

    @staticmethod
    def _restart_record(idx=39, **changes):
        body = (
            "<SYSTEM_MESSAGE>\n[Message] timestamp=2026-12-29T08:12:49Z sender=system "
            "priority=MESSAGE_PRIORITY_LOW content=[Notice] All your subagents and background "
            "tasks have been stopped due to server restart. If you want a subagent to continue "
            "working, it needs to be revived by sending it a new message. If resuming work, "
            "please check on status and restart as needed.\n</SYSTEM_MESSAGE>"
        )
        step = dict(
            type="SYSTEM_MESSAGE", source="SYSTEM", status="DONE", step_index=idx, content=body
        )
        step.update(changes)
        return (json.dumps(step) + "\n").encode()

    def test_restart_notice_keeps_clarification_step_during_reasoning(self):
        extra = message(ag.prepare(*self.args)["prompt"])
        watch = self.b.meta()["watch"]
        self.path.write_bytes(
            self.original
            + extra
            + self._restart_record()
            + record("PLANNER_RESPONSE", 40)
            + record("GENERIC", 41)
        )
        self.assertEqual(ag.continuation_turn(self.path, watch, self.event), "step-38")
        self.assertEqual(self.b.status()["claims"], 0)

    def test_restart_notice_rejects_other_content_and_ambiguous_turns(self):
        extra = message(ag.prepare(*self.args)["prompt"])
        watch = self.b.meta()["watch"]
        restart = self._restart_record()
        body = json.loads(restart)["content"]
        self.path.write_bytes(
            self.original
            + self._restart_record(38)
            + message(ag.continuation_prompt(self.event), 39)
        )
        self.assertIsNone(ag.continuation_turn(self.path, watch, self.event))
        for case, tail in {
            "priority": restart.replace(b"PRIORITY_LOW", b"PRIORITY_HIGH"),
            "sender": restart.replace(b"sender=system", b"sender=user"),
            "timestamp": restart.replace(b"2026-12-29T08:12:49Z", b"now"),
            "source": self._restart_record(source="USER"),
            "status": self._restart_record(status="RUNNING"),
            "index gap": self._restart_record(40),
            "index type": self._restart_record(39.0),
            "prefix": self._restart_record(content="another instruction\n" + body),
            "suffix": self._restart_record(content=body + "\nanother instruction"),
            "changed text": restart.replace(b"as needed.", b"as needed. Also continue."),
            "other system": message("unrelated", 39),
            "duplicate": restart + restart,
            "second restart": restart + self._restart_record(40),
            "intervening step": record("GENERIC", 39) + self._restart_record(40),
            "intervening record": record("GENERIC", 38) + restart,
            "further user": restart + record("USER_INPUT", 40, "continue"),
            "further system": restart + message("unrelated", 40),
        }.items():
            with self.subTest(case=case):
                self.path.write_bytes(self.original + extra + tail)
                self.assertIsNone(ag.continuation_turn(self.path, watch, self.event))

    def test_restart_notice_not_allowed_after_original_notification(self):
        self.path.write_bytes(self.original + self._restart_record(38))
        with self.assertRaises(ValueError):
            ag.prepare(*self.args)
        self.assertNotIn("agy_continuation", self.b.meta()["watch"])

    def completed_review(self):
        from pull05.delivery import clarification

        ag.prepare(*self.args)
        prompt = clarification(self.home, THREAD, self.event)
        self.first = self.original + message(prompt) + self._restart_record()
        self.path.write_bytes(self.first)
        req = {"event": self.event}
        req["token"] = self.b.handle("claim", req, HOST, THREAD)["token"]
        self.b.handle("confirm", {**req, "ack": {"revision": 26}}, HOST, THREAD)
        self.progress = {**req, "line": 11, "latin": "Exemplum", "chinese": "离线演示文本"}
        self.b.handle("progress", self.progress, HOST, THREAD)
        final = record("PLANNER_RESPONSE", 40, "已核校").replace(
            b'"status":', b'"source":"MODEL","status":'
        )
        self.first += final
        self.path.write_bytes(self.first)

    def test_reread_reuses_lease_and_rejects_late_progress_after_reopen(self):
        from pull05.hook import process, specification
        from pull05.delivery import channel
        from pull05.dispatch import issue

        spec = specification(self.home, self.b.meta())
        self.completed_review()
        self.assertEqual(specification(self.home, self.b.meta()), spec)
        before = self.b.meta()
        with closing(channel(self.home)) as db, db:
            db.execute("INSERT INTO app VALUES(1,?,1,'listening')", (THREAD,))
            for key in (self.event, "continue/" + self.event):
                db.execute("INSERT INTO notices VALUES(?,'sent_unconfirmed')", (key,))
        with patch("pull05.delivery.signal", return_value="pending") as notify:
            ag.main(
                [
                    "reread",
                    "--home",
                    str(self.home),
                    "--event",
                    self.event,
                    "--thread",
                    THREAD,
                    "--generation",
                    "1",
                    "--quota-confirmed",
                    "--send",
                ]
            )
            notify.assert_called_once_with(self.home, "reread/" + self.event)
        with self.assertRaises(ValueError):
            ag.prepare_reread(*self.args)
        with self.assertRaises(ValueError):
            specification(self.home, self.b.meta())
        prompt = ag.take_reread(self.home, THREAD, self.event)
        with self.assertRaises(ValueError):
            ag.take_reread(self.home, THREAD, self.event)
        with self.assertRaises(ValueError):
            self.b.handle("progress", self.progress, HOST, THREAD)
        self.path.write_bytes(self.first + message(prompt, 41) + record("PLANNER_RESPONSE", 42))
        self.b.handle("progress", {**self.progress, "line": 12}, HOST, THREAD)
        for k in ("lease", "thread", "claims", "event", "revision", "generation"):
            self.assertEqual(self.b.meta()[k], before[k])
        data = dict(
            hookEventName="Stop",
            conversationId=THREAD,
            rootConversationId=THREAD,
            fullyIdle=True,
            transcriptPath=str(self.path),
            terminationReason="USER_CANCELED",
        )
        control = {**data, "terminationReason": "NO_TOOL_CALL", "prompt": "NOT-LOGGED"}
        process(
            self.home, HOST, THREAD, self.event, 1, {**control, "rootConversationId": OTHER}, 8.0
        )
        process(self.home, HOST, THREAD, self.event, 1, control, 9.0)
        rows = self.b.sql.execute(
            "SELECT detail FROM delivery WHERE kind='hook_observed'"
        ).fetchall()
        self.assertEqual(len(rows), 1)
        self.assertNotIn("NOT-LOGGED", rows[0][0])
        self.assertEqual(json.loads(rows[0][0])["turn"], "step-41")
        self.assertEqual(
            (self.b.meta()["phase"], self.b.meta()["lease"]), ("confirmed", before["lease"])
        )
        self.assertTrue(process(self.home, HOST, THREAD, self.event, 1, data, 10.0))
        process(self.home, HOST, THREAD, self.event, 1, data, 11.0)
        with closing(broker.Broker(self.home, self.event)) as again:
            self.assertEqual(again.status()["stop"]["proof"]["turn"], "step-41")
            self.assertEqual(again.status()["events"].count("revoked"), 1)
            self.assertEqual(again.rt.state()["pending"]["status"], "held")
            with self.assertRaisesRegex(ValueError, "令牌失效"):
                again.handle("progress", self.progress, HOST, THREAD)
            with self.assertRaisesRegex(ValueError, "令牌失效"):
                again.handle("submit", {**self.progress, "answer": {}}, HOST, THREAD)
        with patch("pull05.dispatch.wake", side_effect=AssertionError("不允许真实派发")):
            self.assertEqual(issue(self.home, self.event)["delivery"], "suppressed")
            for host in (HOST, "codex"):
                other = broker.create(self.home, host, OTHER)
                self.assertEqual(issue(self.home, other)["delivery"], "suppressed")
        with closing(broker.Broker(self.home, self.event)) as again:
            again.control("resume", host="codex", thread=OTHER)
            claim = again.handle("claim", {"event": self.event}, "codex", OTHER)
            self.assertNotEqual(claim["token"], self.progress["token"])
            new = {"event": self.event, "token": claim["token"]}
            info = again.handle("confirm", {**new, "ack": {"revision": 26}}, "codex", OTHER)[
                "resume"
            ]
            self.assertEqual(info["last_stop"], "native_interrupt")
            self.assertEqual(info["source"], "antigravity.Stop")
            self.assertEqual(
                info["progress"]["matched"], [{"line": 11, "pairs": 1}, {"line": 12, "pairs": 1}]
            )
            with self.assertRaisesRegex(ValueError, "禁止提交"):
                again.handle("submit", {**new, "answer": {}}, "codex", OTHER)

    def completed_reread(self):
        self.completed_review()
        ag.prepare_reread(*self.args)
        msg = message(ag.take_reread(self.home, THREAD, self.event), 41)
        self.path.write_bytes(self.first + msg)
        self.b.handle("progress", {**self.progress, "line": 12}, HOST, THREAD)
        final = record("PLANNER_RESPONSE", 42, "已完成").replace(
            b'"status":', b'"source":"MODEL","status":'
        )
        self.second = self.first + msg + final
        self.path.write_bytes(self.second)

    def test_new_alignment_keeps_lease_and_needs_own_turn(self):
        from pull05 import hook, delivery

        self.completed_reread()
        before = self.b.meta()
        with closing(delivery.channel(self.home)) as db, db:
            db.execute("INSERT INTO app VALUES(1,?,1,'listening')", (THREAD,))
            for prefix in ("", "continue/", "reread/"):
                db.execute(
                    "INSERT INTO notices VALUES(?,'sent_unconfirmed')", (prefix + self.event,)
                )
        args = [
            "alignment",
            "--home",
            str(self.home),
            "--event",
            self.event,
            "--thread",
            THREAD,
            "--generation",
            "1",
            "--quota-confirmed",
            "--send",
        ]
        with (
            patch.object(delivery, "signal", return_value="pending") as send,
            patch.object(hook, "registered_stop", return_value=False) as registered,
        ):
            with self.assertRaisesRegex(ValueError, "就绪"):
                ag.main(args)
            args.append("--window-ready")
            with self.assertRaisesRegex(ValueError, "钩子"):
                ag.main(args)
            send.assert_not_called()
            registered.return_value = True
            self.assertEqual(ag.main(args)["alignment"], "pending")
            send.assert_called_once_with(self.home, "alignment/" + self.event)
            with self.assertRaises(ValueError):
                ag.take_reread(self.home, THREAD, self.event)
            msg = ag.take_reread(self.home, THREAD, self.event, alignment=True)
            self.assertNotEqual(msg, ag.reread_prompt(self.event))
            with self.assertRaises(ValueError):
                ag.take_reread(self.home, THREAD, self.event, alignment=True)
        for bad in (
            self.second,
            self.second + message(ag.reread_prompt(self.event), 43),
            self.second + message(msg, 41),
            self.second + record("USER_INPUT", 43) + message(msg, 44),
        ):
            self.path.write_bytes(bad)
            self.assertIsNone(ag.continuation_turn(self.path, self.b.meta()["watch"], self.event))
        self.path.write_bytes(self.second + message(msg, 43))
        self.b.handle("progress", self.progress, HOST, THREAD)
        current = self.b.meta()
        self.assertEqual(current["watch"]["agy_reread"], before["watch"]["agy_reread"])
        for k in ("event", "thread", "claims", "lease", "generation", "revision"):
            self.assertEqual(current[k], before[k])
        data = dict(
            hookEventName="Stop",
            conversationId=THREAD,
            rootConversationId=THREAD,
            transcriptPath=str(self.path),
            terminationReason="USER_CANCELED",
            fullyIdle=True,
        )
        hook.process(self.home, HOST, THREAD, self.event, 1, data, 10.0)
        hook.process(self.home, HOST, THREAD, self.event, 1, data, 11.0)
        self.assertEqual(self.b.status()["stop"]["proof"]["turn"], "step-43")
        self.assertEqual(self.b.status()["events"].count("revoked"), 1)
        self.assertFalse(self.b.status()["lease_active"])

    def test_alignment_refuses_missing_progress_or_superseded_history(self):
        self.completed_review()
        with self.assertRaises(ValueError):
            ag.prepare_reread(*self.args, alignment=True)
        ag.prepare_reread(*self.args)
        msg = message(ag.take_reread(self.home, THREAD, self.event), 41)
        self.path.write_bytes(self.first + msg)
        self.b.handle("progress", self.progress, HOST, THREAD)
        with self.assertRaises(ValueError):
            ag.prepare_reread(*self.args, alignment=True)
        self.path.write_bytes(self.first + msg + record("USER_INPUT", 42))
        with self.assertRaises(ValueError):
            ag.prepare_reread(*self.args, alignment=True)
        self.assertNotIn("agy_alignment", self.b.meta()["watch"])

    def test_cancel_before_reread_turn_is_confirmed_needs_reconciliation(self):
        from pull05.hook import process

        self.completed_review()
        ag.prepare_reread(*self.args)
        self.path.write_bytes(
            self.first + message(ag.take_reread(self.home, THREAD, self.event), 41)
        )
        data = dict(
            hookEventName="Stop",
            conversationId=THREAD,
            rootConversationId=THREAD,
            fullyIdle=False,
            transcriptPath=str(self.path),
            terminationReason="USER_CANCELED",
        )
        process(self.home, HOST, THREAD, self.event, 1, data, 10.0)
        self.assertEqual(self.b.meta()["stop"]["reason"], "reconcile_cancel")
        self.assertNotIn("native_stop", self.b.status()["events"])
        self.assertFalse(self.b.status()["lease_active"])
        with self.assertRaisesRegex(ValueError, "无法唯一关联"):
            self.b.control("resume")

    def test_reread_cannot_arm_during_work_or_send_after_activity(self):
        self.completed_review()
        for raw in (
            self.first + record("GENERIC", 41),
            self.first + record("USER_INPUT", 41),
            self.first.replace(b'"source":"MODEL"', b'"source":"USER"'),
            self.first.replace(b'"source":"MODEL"', b'"tool_calls":[{}],"source":"MODEL"'),
        ):
            self.path.write_bytes(raw)
            with self.assertRaises(ValueError):
                ag.prepare_reread(*self.args)
        self.path.write_bytes(self.first)
        ag.prepare_reread(*self.args)
        with self.assertRaises(ValueError):
            ag.take_reread(self.home, OTHER, self.event)
        with patch.object(
            ag.time, "time", return_value=self.b.meta()["watch"]["agy_reread"]["prepared_at"] + 121
        ):
            with self.assertRaises(ValueError):
                ag.take_reread(self.home, THREAD, self.event)
        self.path.write_bytes(self.first + record("USER_INPUT", 41))
        with self.assertRaises(ValueError):
            ag.take_reread(self.home, THREAD, self.event)

    def test_reread_requires_intact_first_turn_and_unique_new_message(self):
        self.completed_review()
        ag.prepare_reread(*self.args)
        msg = message(ag.take_reread(self.home, THREAD, self.event), 41)
        watch = self.b.meta()["watch"]
        for raw in (
            self.first,
            self.first + msg + msg,
            self.first + msg + record("USER_INPUT", 42),
            self.first.replace(b'"MODEL"', b'"OTHER"') + msg,
            self.first + message(ag.reread_prompt(self.event), 39),
        ):
            self.path.write_bytes(raw)
            self.assertIsNone(ag.continuation_turn(self.path, watch, self.event))
