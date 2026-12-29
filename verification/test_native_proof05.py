"""Offline native-proof tests use only temporary synthetic transcript files."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from kernel03.graph import digest
from pull05.delivery import notice
from pull05 import native_proof as proof


SOURCE = "11111111-1111-4111-8111-111111111111"
TARGET = "22222222-2222-4222-8222-222222222222"
TURN = "33333333-3333-4333-8333-333333333333"
PROMPT = notice("a" * 32)
CANDIDATE = "c" * 64
WRONG = "a" * 64


def line(record):
    return (json.dumps(record, ensure_ascii=False) + "\n").encode()


def event(kind, **values):
    return {"type": "event_msg", "payload": dict({"type": kind, "turn_id": TURN}, **values)}


def item(item_type, **values):
    return event("item_completed", thread_id=TARGET, item={"type": item_type, **values})


def message(prompt=PROMPT, source=SOURCE):
    value = (
        f"<codex_delegation>\n  <source_thread_id>{source}</source_thread_id>\n"
        f"  <input>{prompt}</input>\n</codex_delegation>"
    )
    return item(
        "FunctionCallOutput",
        name="send_message_to_thread",
        namespace="codex_app",
        kind="delegation",
        output=value,
    )


def receipt(candidate=CANDIDATE):
    return json.dumps({"status": "stored", "candidate": candidate, "next": "review"})


def execution(text=None, code=0):
    return item(
        "CommandExecution",
        status="completed",
        exit_code=code,
        aggregated_output=receipt() if text is None else text,
    )


def step(index, kind, source="MODEL", **values):
    return {"step_index": index, "type": kind, "source": source, "status": "DONE", **values}


def ag_message(index=10, prompt=PROMPT):
    return step(
        index,
        "SYSTEM_MESSAGE",
        "SYSTEM",
        content=(
            "<SYSTEM_MESSAGE>\n[Message] timestamp=2026-01-01T01:00:00Z sender=system "
            "priority=MESSAGE_PRIORITY_HIGH content=" + prompt + "\n</SYSTEM_MESSAGE>"
        ),
    )


def ag_call(index=11):
    return step(index, "PLANNER_RESPONSE", tool_calls=[{"name": "run_command", "args": {}}])


def ag_output(code=0):
    return step(12, "GENERIC", exit_code=code, content="Command output:\n" + receipt() + "\n")


def ag_final(index=13, content="核对完成"):
    return step(index, "PLANNER_RESPONSE", content=content)


START = event("task_started")
DONE = event("task_complete", last_agent_message="核对完成")
STOP = event("turn_aborted", reason="interrupted")


class ProofCase(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name).resolve()
        self.c = root / ("rollout-test-" + TARGET + ".jsonl")
        self.c.write_bytes(
            line(
                {
                    "type": "session_meta",
                    "payload": {
                        "id": TARGET,
                        "originator": "Codex Desktop",
                        "model_provider": "openai",
                    },
                }
            )
        )
        self.a = root / TARGET / ".system_generated" / "logs" / "transcript.jsonl"
        self.a.parent.mkdir(parents=True)
        self.a.write_bytes(line(ag_final(9, "旧轮次")))
        self.cd = dict(
            host="codex", thread=TARGET, source=SOURCE, path=str(self.c), **proof.pin(self.c)
        )
        self.ag = dict(host="antigravity", thread=TARGET, path=str(self.a), **proof.pin(self.a))

    def put(self, binding, *records):
        with Path(binding["path"]).open("r+b") as f:
            f.truncate(binding["offset"])
            f.seek(binding["offset"])
            f.write(b"".join(map(line, records)))

    def reject(self, binding, candidate=CANDIDATE):
        with self.assertRaises(ValueError):
            proof.observe(binding, PROMPT, candidate)

    def test_codex_live_then_completed_with_receipt(self):
        self.put(self.cd, START, message())
        self.assertEqual(proof.observe(self.cd, PROMPT), TURN)
        self.reject(self.cd)
        self.put(self.cd, START, message(), execution(), DONE)
        self.assertEqual(proof.completed(self.cd, PROMPT), TURN)
        self.assertEqual(proof.observe(dict(self.cd, turn=TURN), PROMPT, CANDIDATE), TURN)
        self.reject(self.cd, None)
        self.reject(dict(self.cd, turn=SOURCE))
        self.reject(self.cd, WRONG)

    def test_accept_only_literal_or_one_xml_escape_of_exact_delegation(self):
        text = "专用客户端 | & 'test'"
        for body in (text, text.replace("&", "&amp;")):
            self.put(self.cd, START, message(body))
            self.assertEqual(proof.observe(self.cd, text), TURN)
        for body in (text + " ", text.replace("&", "&amp;amp;")):
            self.put(self.cd, START, message(body))
            with self.assertRaises(ValueError):
                proof.observe(self.cd, text)

    def test_codex_final_text_or_tool_must_carry_exact_candidate(self):
        text = "本次候选 " + CANDIDATE + "。"
        self.put(
            self.cd,
            START,
            message(),
            item("AgentMessage", phase="final_answer", content=[dict(type="Text", text=text)]),
            event("task_complete", last_agent_message=text),
        )
        self.assertEqual(proof.observe(self.cd, PROMPT, CANDIDATE), TURN)
        for bad in (CANDIDATE[:8], "x" + CANDIDATE, CANDIDATE + "1", CANDIDATE + " " + WRONG):
            self.put(self.cd, START, message(), event("task_complete", last_agent_message=bad))
            self.reject(self.cd)

    def test_codex_untyped_text_or_arguments_do_not_prove_result(self):
        for partial in (
            item("Reasoning", raw_content=[CANDIDATE]),
            item("AgentMessage", phase="commentary", content=[dict(type="Text", text=CANDIDATE)]),
            {"type": "response_item", "payload": {"type": "message", "text": CANDIDATE}},
            item(
                "CommandExecution",
                status="completed",
                exit_code=0,
                command=["echo", CANDIDATE],
                aggregated_output="ok",
            ),
            execution(code=1),
            execution(json.dumps({"status": "error", "candidate": CANDIDATE})),
            execution(json.dumps({"next": CANDIDATE})),
        ):
            self.put(self.cd, START, message(), partial, DONE)
            self.assertEqual(proof.completed(self.cd, PROMPT), TURN)
            self.reject(self.cd)

    def test_codex_foreign_source_thread_or_extra_turn_is_not_accepted(self):
        self.put(self.cd, START, message(), execution(), DONE)
        for change in (
            dict(source=TURN),
            dict(thread=TURN),
            dict(source=None),
            dict(source=TARGET),
        ):
            self.reject(dict(self.cd, **change))
        wrong = message()
        wrong["payload"]["thread_id"] = SOURCE
        for msgs in (
            (message(PROMPT + "x"),),
            (message(source=TURN),),
            (wrong,),
            (item("UserMessage", content=[dict(type="text", text=PROMPT)]),),
            (message(), message()),
            (message(), item("UserMessage", content=[])),
        ):
            self.put(self.cd, START, *msgs, execution(), DONE)
            self.reject(self.cd)
        self.put(
            self.cd,
            START,
            message(),
            DONE,
            event("task_started", turn_id=SOURCE),
            execution(),
            DONE,
        )
        self.reject(self.cd)

    def test_codex_only_actual_matching_interrupt(self):
        self.put(self.cd, START, message(), STOP)
        self.assertEqual(proof.interruption(self.cd, PROMPT), TURN)
        self.reject(self.cd)
        self.reject(self.cd, None)
        for end in (
            DONE,
            event("task_complete", error={"message": "failed"}),
            event("turn_aborted", turn_id=SOURCE, reason="interrupted"),
            event("turn_aborted", reason="error"),
        ):
            self.put(self.cd, START, message(), end)
            self.assertIsNone(proof.interruption(self.cd, PROMPT))
        self.put(self.cd, START, message(), execution(), event("task_complete", error={}))
        self.reject(self.cd)

    def test_antigravity_system_delivery_and_command_receipt(self):
        self.put(self.ag, ag_message(), ag_call())
        self.assertEqual(proof.observe(self.ag, PROMPT), "step-10")
        self.reject(self.ag)
        self.put(
            self.ag,
            ag_message(),
            dict(ag_call(), truncated_fields=["thinking"]),
            ag_output(),
            ag_final(),
        )
        self.assertEqual(proof.observe(self.ag, PROMPT, CANDIDATE), "step-10")
        self.assertEqual(proof.completed(self.ag, PROMPT), "step-10")
        self.reject(self.ag, None)
        self.reject(dict(self.ag, thread=SOURCE))
        self.reject(dict(self.ag, turn="step-11"))
        self.reject(self.ag, WRONG)

    def test_antigravity_final_only_and_missing_receipt(self):
        self.put(self.ag, ag_message(), ag_final(11, CANDIDATE))
        self.assertEqual(proof.observe(self.ag, PROMPT, CANDIDATE), "step-10")
        self.put(self.ag, ag_message(), ag_call(), ag_output(1), ag_final())
        self.assertEqual(proof.completed(self.ag, PROMPT), "step-10")
        self.reject(self.ag)
        self.put(self.ag, ag_message(), ag_final(11))
        self.reject(self.ag)

    def test_antigravity_untrusted_delivery_or_wrong_step(self):
        for bad in (
            dict(ag_message(), source="MODEL"),
            ag_message(prompt=PROMPT + " extra"),
            dict(ag_message(), content=ag_message()["content"].replace("HIGH", "LOW")),
            dict(ag_message(), content="extra" + ag_message()["content"]),
            dict(ag_message(), type="USER_INPUT"),
            dict(ag_message(), step_index=True),
        ):
            self.put(self.ag, bad, ag_final(11, CANDIDATE))
            self.reject(self.ag)
        for bad in (
            ag_message(11),
            step(11, "USER_INPUT", "USER_EXPLICIT"),
            dict(ag_final(11, CANDIDATE), status="ERROR"),
            dict(ag_final(11, CANDIDATE), truncated_fields=["content"]),
            ag_final(12, CANDIDATE),
            ag_output(),
        ):
            self.put(self.ag, ag_message(), bad)
            self.reject(self.ag)
        self.put(self.ag, ag_message(), ag_final(11, CANDIDATE), ag_message(12))
        self.reject(self.ag)

    def test_antigravity_attribution_only_after_external_cancellation(self):
        self.put(self.ag, ag_message(), ag_call())
        self.assertEqual(proof.interruption(self.ag, PROMPT), "step-10")
        self.assertIsNone(proof.interruption(dict(self.ag, turn="step-9"), PROMPT))
        for more in (ag_final(11), ag_message(11), step(11, "USER_INPUT", "USER_EXPLICIT")):
            self.put(self.ag, ag_message(), more)
            self.assertIsNone(proof.interruption(self.ag, PROMPT))

    def test_prefix_digest_inode_and_cursor_fences(self):
        self.put(self.cd, START, message(), execution(), DONE)
        self.reject(dict(self.cd, prompt_hash=digest("different")))
        unstamped = {k: v for k, v in self.cd.items() if k not in ("file_id", "prefix_digest")}
        self.reject(dict(unstamped, prompt_hash=digest(PROMPT)))
        self.assertEqual(
            proof.observe(dict(self.cd, prompt_hash=digest(PROMPT)), PROMPT, CANDIDATE), TURN
        )
        self.reject(dict(self.cd, offset=self.cd["offset"] + 1))
        self.reject(dict(self.cd, offset=False))
        self.reject(dict(self.cd, prefix_digest="f" * 64))
        self.reject(dict(self.cd, file_id="f" * 64))
        raw = self.c.read_bytes()
        self.c.write_bytes(raw.replace(b"Desktop", b"DeskTop"))
        self.reject(self.cd)
        self.c.write_bytes(raw)
        self.reject({**self.cd, **proof.pin(self.c)})
        with self.c.open("ab") as f:
            f.write(b'{"type":"event_m')
        self.reject(self.cd)
        with self.assertRaises(ValueError):
            proof.pin(self.c)

    def test_trailing_invalid_or_conflicting_receipt_rejected(self):
        self.put(self.cd, START, message(), execution(), execution(receipt(WRONG)), DONE)
        self.reject(self.cd)
        self.put(self.cd, START, message(), execution(), DONE)
        with self.c.open("ab") as f:
            f.write(b'{"type":"bad","type":"response_item","payload":{}}\n')
        self.reject(self.cd)
        self.assertIsNone(proof.interruption(self.cd, PROMPT))

    def test_reappended_old_turn_or_antigravity_step_is_not_a_new_delivery(self):
        for binding, path, records in (
            (self.cd, self.c, (START, message(), execution(), DONE)),
            (self.ag, self.a, (ag_message(), ag_final(11, CANDIDATE))),
        ):
            self.put(binding, *records)
            newer = {**binding, **proof.pin(path)}
            self.put(newer, *records)
            self.reject(newer)
            self.reject(newer, None)

    def test_antigravity_child_transcript_record_cannot_complete_work(self):
        self.put(self.ag, ag_message(), dict(ag_final(11, CANDIDATE), conversationId=SOURCE))
        self.reject(self.ag)
