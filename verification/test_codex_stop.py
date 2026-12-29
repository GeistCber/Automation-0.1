"""Synthetic JSONL only. No desktop sessions, processes, network or user data."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from pull05.codex_stop import bound_turn, interrupt, resolve, sample
from pull05.delivery import notice, probe_notice


THREAD = "11111111-1111-4111-8111-111111111111"
OTHER = "22222222-2222-4222-8222-222222222222"
EVENT = "a" * 32


def row(kind, **data):
    return (json.dumps({"type": kind, "payload": data}, ensure_ascii=False) + "\n").encode("utf8")


def record(kind, turn="current", **data):
    return row("event_msg", type=kind, turn_id=turn, **data)


def notification(thread=THREAD, turn="current", text=notice(EVENT), role="UserMessage"):
    return record(
        "item_completed",
        turn,
        thread_id=thread,
        item={"type": role, "content": [{"type": "text", "text": text, "text_elements": []}]},
    )


START = record("task_started")
STOP = record("turn_aborted", reason="interrupted")
HOOK = {"hook_event_name": "Interrupt", "session_id": THREAD, "turn_id": "current"}


class TestCodexStop(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.path = (
            self.home
            / "sessions"
            / "2026"
            / "12"
            / "29"
            / ("rollout-2026-12-29T10-00-00-" + THREAD + ".jsonl")
        )
        self.path.parent.mkdir(parents=True)
        self.header = row("session_meta", id=THREAD)
        self.expected = {"source": "codex.turn_aborted", "turn": "current", "reason": "interrupted"}

    def probe(self, body, offset=None):
        self.path.write_bytes(self.header + body)
        return sample(self.path, THREAD, EVENT, len(self.header) if offset is None else offset)

    def hook(self, body, payload=HOOK, offset=None):
        self.path.write_bytes(self.header + body)
        return interrupt(
            self.path, THREAD, EVENT, len(self.header) if offset is None else offset, payload
        )

    def bound(self, body, offset=None):
        self.path.write_bytes(self.header + body)
        return bound_turn(self.path, THREAD, EVENT, len(self.header) if offset is None else offset)

    def test_desktop_notification_requires_source_target_event_and_live_turn(self):
        def msg(source=OTHER, target=THREAD, event=EVENT):
            return record(
                "item_completed",
                thread_id=target,
                item={
                    "type": "FunctionCallOutput",
                    "namespace": "codex_app",
                    "kind": "delegation",
                    "name": "send_message_to_thread",
                    "output": (
                        "<codex_delegation>\n"
                        f"  <source_thread_id>{source}</source_thread_id>\n"
                        f"  <input>{notice(event)}</input>\n</codex_delegation>"
                    ),
                },
            )

        def bind(data):
            self.path.write_bytes(self.header + START + data)
            return bound_turn(self.path, THREAD, EVENT, len(self.header), desktop_source=OTHER)

        self.assertEqual(bind(msg()), "current")
        self.assertIsNone(self.bound(START + msg()))
        for data in (
            msg(source=THREAD),
            msg(target=OTHER),
            msg(event="c" * 32),
            notification(),
            msg() + STOP,
            msg() + msg(),
            msg() + record("task_complete"),
        ):
            with self.subTest(data=data):
                self.assertIsNone(bind(data))

    def test_only_immediate_same_source_clarification_after_clean_completion(self):
        from pull05.delivery import desktop_followup

        prev = "33333333-3333-4333-8333-333333333333"

        def incoming(turn, source, text):
            return record("task_started", turn) + record(
                "item_completed",
                turn,
                thread_id=THREAD,
                item={
                    "type": "FunctionCallOutput",
                    "namespace": "codex_app",
                    "kind": "delegation",
                    "name": "send_message_to_thread",
                    "output": f"<codex_delegation> <source_thread_id>{source}</source_thread_id> "
                    f"<input>{text}</input> </codex_delegation>",
                },
            )

        def bind(body):
            self.path.write_bytes(self.header + body)
            return bound_turn(self.path, THREAD, EVENT, len(self.header), desktop_source=OTHER)

        head = incoming(prev, OTHER, notice(EVENT))
        done = head + record("task_complete", prev)
        follow = incoming("next", OTHER, desktop_followup(prev))
        self.assertEqual(bind(done + follow), "next")
        for data in (
            done,
            follow,
            head + follow,
            head + record("turn_aborted", prev, reason="interrupted") + follow,
            done + incoming("next", THREAD, desktop_followup(prev)),
            done + incoming("next", OTHER, notice(EVENT)),
            done + incoming("next", OTHER, desktop_followup(THREAD)),
            done + follow + record("task_complete", "next"),
            done + START + record("task_complete") + follow,
        ):
            self.assertIsNone(bind(data))

    def test_bound_turn_is_not_proof_of_hook_delivery(self):
        body = START + notification()
        self.assertEqual(self.bound(body), "current")
        self.assertIsNone(sample(self.path, THREAD, EVENT, 0))
        self.assertEqual(self.bound(body + STOP), "current")
        self.assertIsNone(interrupt(self.path, THREAD, EVENT, 0, HOOK))
        self.assertIsNone(interrupt(self.path, THREAD, EVENT, 0, {}))

    def test_old_interruption_survives_unrelated_follow_up(self):
        body = START + notification() + STOP
        next_turn = record("task_started", "next") + notification(turn="next", text="unrelated")
        for tail in (
            next_turn,
            next_turn + record("task_complete", "next"),
            next_turn + record("turn_aborted", "next", reason="interrupted"),
        ):
            self.assertEqual(self.bound(body + tail), "current")
            self.assertEqual(sample(self.path, THREAD, EVENT, 0), self.expected)
            self.assertIsNone(self.bound(body + tail, len(self.header + body)))

    def test_bound_turn_rejects_repeated_notification_even_after_interruption(self):
        body = START + notification()
        next_turn = record("task_started", "next") + notification(turn="next")
        for tail in (notification(), STOP + notification(), STOP + next_turn):
            self.assertIsNone(self.bound(body + tail))
            self.assertIsNone(sample(self.path, THREAD, EVENT, 0))
        self.assertEqual(
            self.bound(body + STOP + next_turn, len(self.header + body + STOP)), "next"
        )

    def test_bound_turn_rejects_unrelated_terminal_or_invalid_rows(self):
        for tail in (
            record("task_complete"),
            record("task_started", "next"),
            record("turn_aborted", "other", reason="interrupted"),
            record("turn_aborted", None, reason="interrupted"),
            record("turn_aborted", reason="replaced"),
        ):
            self.assertIsNone(self.bound(START + notification() + tail))
        for body in (
            START,
            notification(),
            START + notification(thread=OTHER),
            START + notification(role="AgentMessage"),
            START + notification(turn="wrong"),
        ):
            self.assertIsNone(self.bound(body))
        with self.assertRaises(ValueError):
            self.bound(START + notification() + b"invalid\n")

    def test_hook_can_precede_turn_aborted(self):
        body = START + notification()
        self.assertEqual(self.hook(body), {**self.expected, "source": "codex.Interrupt"})
        self.assertIsNone(self.probe(body))
        self.assertIsNone(self.hook(body + STOP))
        self.assertEqual(self.probe(body + STOP), self.expected)

    def test_status_probe_requires_explicit_continuation_and_target_event(self):
        for event in (EVENT, "b" * 32):
            body = (
                START
                + record(
                    "item_completed",
                    thread_id=THREAD,
                    item={
                        "type": "FunctionCallOutput",
                        "name": "send_message_to_thread",
                        "namespace": "codex_app",
                        "kind": "delegation",
                        "output": (
                            "<codex_delegation>\n"
                            f"  <source_thread_id>{OTHER}</source_thread_id>\n"
                            f"  <input>{probe_notice(event)}</input>\n</codex_delegation>"
                        ),
                    },
                )
                + STOP
            )
            self.assertIsNone(self.probe(body))
            self.assertEqual(
                sample(self.path, THREAD, EVENT, 0, continuation=True),
                self.expected if event == EVENT else None,
            )
            self.assertEqual(
                bound_turn(self.path, THREAD, EVENT, 0, continuation=True),
                "current" if event == EVENT else None,
            )
            self.assertIsNone(bound_turn(self.path, THREAD, EVENT, 0))

    def test_hook_requires_native_event_session_and_turn(self):
        body = START + notification()
        for payload in (
            None,
            {},
            [],
            {**HOOK, "hook_event_name": "Stop"},
            {**HOOK, "session_id": OTHER},
            {**HOOK, "turn_id": "other"},
            {**HOOK, "turn_id": None},
            {**HOOK, "turn_id": ""},
            {**HOOK, "turn_id": " current"},
            {**HOOK, "turn_id": 42},
        ):
            with self.subTest(payload=payload):
                self.assertIsNone(self.hook(body, payload))
        for key in HOOK:
            self.assertIsNone(self.hook(body, {k: v for k, v in HOOK.items() if k != key}))

    def test_hook_ignores_duplicates_late_arrivals_and_completed_turns(self):
        body = START + notification()
        for trailing in (
            notification(),
            record("task_complete"),
            record("task_complete", None),
            record("turn_aborted", reason="budget_limited"),
            record("task_started", "next"),
        ):
            with self.subTest():
                self.assertIsNone(self.hook(body + trailing))
        prior = (
            record("task_started", "old")
            + notification(turn="old")
            + record("task_complete", "old")
        )
        self.assertIsNone(self.hook(prior + body))
        self.assertIsNotNone(self.hook(prior + body, offset=len(self.header + prior)))
        self.assertIsNone(self.hook(body, offset=len(self.header + START)))

    def test_hook_ignores_unbound_unreadable_and_forged_records(self):
        self.assertIsNone(interrupt(self.path, THREAD, EVENT, 0, HOOK))
        for body in (
            b"corrupt\n",
            START + notification()[:-1],
            START + notification(turn="old"),
            START + notification(role="AgentMessage"),
            START + notification(thread=OTHER),
            START + notification(text=json.dumps(HOOK)),
            START + notification(text=notice("c" * 32)),
        ):
            with self.subTest():
                self.assertIsNone(self.hook(body))
        self.header = row("session_meta", id=OTHER)
        self.assertIsNone(self.hook(START + notification()))

    def test_positive_exact_notification_and_native_interruption(self):
        self.assertEqual(self.probe(START + notification() + STOP), self.expected)
        self.assertEqual(self.probe(START + notification() + STOP, 0), self.expected)
        self.assertEqual(resolve(THREAD, self.home), self.path)

    def test_suppresses_old_turns_before_fence_and_partial_appends(self):
        before = START + notification() + STOP
        self.assertIsNone(self.probe(before, len(self.header + before)))
        self.assertIsNone(self.probe(before, len(self.header) + 1))
        self.assertIsNone(self.probe(before[:-1]))
        self.assertIsNone(self.probe(START + notification()[:-14]))
        self.assertEqual(self.probe(before + before, len(self.header + before)), self.expected)

    def test_wrong_turn_identity_missing_identifiers_and_non_user_messages(self):
        for item in (
            notification(thread=OTHER),
            notification(turn=None),
            notification(turn="old"),
            notification(role="AgentMessage"),
            notification(text=notice("b" * 32)),
            notification(text="prefix " + notice(EVENT)),
            notification(text=STOP.decode()),
            row(
                "response_item",
                type="message",
                role="user",
                content=[{"type": "input_text", "text": notice(EVENT)}],
            ),
        ):
            with self.subTest():
                self.assertIsNone(self.probe(START + item + STOP))
        self.assertIsNone(self.probe(notification() + STOP))
        self.assertIsNone(self.probe(record("task_started", None) + notification() + STOP))
        for turn in (None, "", "old"):
            self.assertIsNone(
                self.probe(
                    START + notification() + record("turn_aborted", turn, reason="interrupted")
                )
            )

    def test_wrong_termination_kind_or_reason_is_not_a_user_stop(self):
        for reason in ("replaced", "budget_limited", "review_ended", None):
            self.assertIsNone(
                self.probe(START + notification() + record("turn_aborted", reason=reason))
            )
        self.assertIsNone(self.probe(START + notification() + record("task_complete") + STOP))
        self.assertIsNone(
            self.probe(START + notification() + record("task_started", "next") + STOP)
        )
        self.assertIsNone(
            self.probe(
                START
                + notification()
                + record("turn_aborted", thread_id=OTHER, reason="interrupted")
            )
        )

    def test_missing_ambiguous_wrong_thread_and_corrupt_files(self):
        with self.assertRaises(ValueError):
            resolve(THREAD, self.home)
        with self.assertRaises(OSError):
            sample(self.path, THREAD, EVENT, 0)
        with self.assertRaises(ValueError):
            self.probe(b"invalid\n")
        with self.assertRaises(ValueError):
            self.probe(b"", 999999)
        with self.assertRaises(ValueError):
            sample(self.path, OTHER, EVENT, 0)
        with self.assertRaises(ValueError):
            resolve("../bad", self.home)
        copy = self.home / "archived_sessions" / self.path.name
        copy.parent.mkdir()
        copy.write_bytes(self.header)
        with self.assertRaises(ValueError):
            resolve(THREAD, self.home)
