"""Synthetic JSONL only. No desktop sessions, processes, network or user data."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from pull05.codex_stop import interrupt, resolve, sample
from pull05.delivery import notice, probe_notice


THREAD = "11111111-1111-4111-8111-111111111111"
OTHER = "22222222-2222-4222-8222-222222222222"
EVENT = "a" * 32


def row(kind, **data):
    return (json.dumps({"type":kind,"payload":data},ensure_ascii=False)+"\n").encode("utf8")


def record(kind, turn="current", **data):
    return row("event_msg",type=kind,turn_id=turn,**data)


def notification(thread=THREAD, turn="current", text=notice(EVENT), role="UserMessage"):
    return record("item_completed",turn,thread_id=thread,item={
        "type":role,"content":[{"type":"text","text":text,"text_elements":[]}]})


START = record("task_started")
STOP = record("turn_aborted",reason="interrupted")
HOOK = {"hook_event_name":"Interrupt","session_id":THREAD,"turn_id":"current"}


class TestCodexStop(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.path = self.home/"sessions"/"2026"/"12"/"29"/("rollout-2026-12-29T10-00-00-"+THREAD+".jsonl")
        self.path.parent.mkdir(parents=True)
        self.header = row("session_meta",id=THREAD)
        self.expected = {"source":"codex.turn_aborted","turn":"current","reason":"interrupted"}

    def probe(self, body, offset=None):
        self.path.write_bytes(self.header+body)
        return sample(self.path,THREAD,EVENT,len(self.header) if offset is None else offset)

    def hook(self, body, payload=HOOK, offset=None):
        self.path.write_bytes(self.header+body)
        return interrupt(self.path,THREAD,EVENT,len(self.header) if offset is None else offset,payload)

    def test_hook_can_precede_turn_aborted(self):
        body = START+notification()
        self.assertEqual(self.hook(body),{**self.expected,"source":"codex.Interrupt"})
        self.assertIsNone(self.probe(body))
        self.assertIsNone(self.hook(body+STOP))
        self.assertEqual(self.probe(body+STOP),self.expected)

    def test_status_probe_requires_explicit_continuation_and_target_event(self):
        for event in (EVENT,"b"*32):
            body=(START+record("item_completed",thread_id=THREAD,item={
                "type":"FunctionCallOutput","name":"send_message_to_thread","namespace":"codex_app",
                "kind":"delegation","output":f"<codex_delegation>\n  <source_thread_id>{OTHER}</source_thread_id>\n"
                f"  <input>{probe_notice(event)}</input>\n</codex_delegation>"})+STOP)
            self.assertIsNone(self.probe(body))
            self.assertEqual(sample(self.path,THREAD,EVENT,0,continuation=True),
                             self.expected if event==EVENT else None)

    def test_hook_requires_native_event_session_and_turn(self):
        body = START+notification()
        for payload in (None,{},[],{**HOOK,"hook_event_name":"Stop"},{**HOOK,"session_id":OTHER},
                        {**HOOK,"turn_id":"other"},{**HOOK,"turn_id":None},{**HOOK,"turn_id":""},
                        {**HOOK,"turn_id":" current"},{**HOOK,"turn_id":42}):
            with self.subTest(payload=payload):
                self.assertIsNone(self.hook(body,payload))
        for key in HOOK:
            self.assertIsNone(self.hook(body,{k:v for k,v in HOOK.items() if k != key}))

    def test_hook_ignores_duplicates_late_arrivals_and_completed_turns(self):
        body = START+notification()
        for trailing in (notification(),record("task_complete"),record("task_complete",None),
                         record("turn_aborted",reason="budget_limited"),record("task_started","next")):
            with self.subTest():
                self.assertIsNone(self.hook(body+trailing))
        prior = record("task_started","old")+notification(turn="old")+record("task_complete","old")
        self.assertIsNone(self.hook(prior+body))
        self.assertIsNotNone(self.hook(prior+body,offset=len(self.header+prior)))
        self.assertIsNone(self.hook(body,offset=len(self.header+START)))

    def test_hook_ignores_unbound_unreadable_and_forged_records(self):
        self.assertIsNone(interrupt(self.path,THREAD,EVENT,0,HOOK))
        for body in (b"corrupt\n", START+notification()[:-1], START+notification(turn="old"),
                     START+notification(role="AgentMessage"), START+notification(thread=OTHER),
                     START+notification(text=json.dumps(HOOK)), START+notification(text=notice("c"*32))):
            with self.subTest():
                self.assertIsNone(self.hook(body))
        self.header = row("session_meta",id=OTHER)
        self.assertIsNone(self.hook(START+notification()))

    def test_positive_exact_notification_and_native_interruption(self):
        self.assertEqual(self.probe(START+notification()+STOP),self.expected)
        self.assertEqual(self.probe(START+notification()+STOP,0),self.expected)
        self.assertEqual(resolve(THREAD,self.home),self.path)

    def test_suppresses_old_turns_before_fence_and_partial_appends(self):
        before = START+notification()+STOP
        self.assertIsNone(self.probe(before,len(self.header+before)))
        self.assertIsNone(self.probe(before,len(self.header)+1))
        self.assertIsNone(self.probe(before[:-1]))
        self.assertIsNone(self.probe(START+notification()[:-14]))
        self.assertEqual(self.probe(before+before,len(self.header+before)),self.expected)

    def test_wrong_turn_identity_missing_identifiers_and_non_user_messages(self):
        for item in (notification(thread=OTHER), notification(turn=None), notification(turn="old"),
                     notification(role="AgentMessage"), notification(text=notice("b"*32)),
                     notification(text="prefix "+notice(EVENT)), notification(text=STOP.decode()),
                     row("response_item",type="message",role="user",
                         content=[{"type":"input_text","text":notice(EVENT)}])):
            with self.subTest():
                self.assertIsNone(self.probe(START+item+STOP))
        self.assertIsNone(self.probe(notification()+STOP))
        self.assertIsNone(self.probe(record("task_started",None)+notification()+STOP))
        for turn in (None,"","old"):
            self.assertIsNone(self.probe(START+notification()+record("turn_aborted",turn,reason="interrupted")))

    def test_wrong_termination_kind_or_reason_is_not_a_user_stop(self):
        for reason in ("replaced","budget_limited","review_ended",None):
            self.assertIsNone(self.probe(START+notification()+record("turn_aborted",reason=reason)))
        self.assertIsNone(self.probe(START+notification()+record("task_complete")+STOP))
        self.assertIsNone(self.probe(START+notification()+record("task_started","next")+STOP))
        self.assertIsNone(self.probe(START+notification()+record("turn_aborted",thread_id=OTHER,
                                                              reason="interrupted")))

    def test_missing_ambiguous_wrong_thread_and_corrupt_files(self):
        with self.assertRaises(ValueError):
            resolve(THREAD,self.home)
        with self.assertRaises(OSError):
            sample(self.path,THREAD,EVENT,0)
        with self.assertRaises(ValueError):
            self.probe(b"invalid\n")
        with self.assertRaises(ValueError):
            self.probe(b"",999999)
        with self.assertRaises(ValueError):
            sample(self.path,OTHER,EVENT,0)
        with self.assertRaises(ValueError):
            resolve("../bad",self.home)
        copy = self.home/"archived_sessions"/self.path.name
        copy.parent.mkdir()
        copy.write_bytes(self.header)
        with self.assertRaises(ValueError):
            resolve(THREAD,self.home)
