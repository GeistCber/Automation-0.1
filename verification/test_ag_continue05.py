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


THREAD="11111111-1111-4111-8111-111111111111"
OTHER="22222222-2222-4222-8222-222222222222"
HOST="antigravity"


def record(kind,idx,body=""):
    value={"type":kind,"step_index":idx,"content":body,"status":"DONE"}
    return (json.dumps(value,ensure_ascii=False)+"\n").encode()


def message(text,idx=38):
    return record("SYSTEM_MESSAGE",idx,"<SYSTEM_MESSAGE>\n[Message] timestamp=now "
                  "sender=system priority=MESSAGE_PRIORITY_HIGH content="+text+"\n</SYSTEM_MESSAGE>")


class ContinuationTest(TestCase):
    def setUp(self):
        temp=TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home=Path(temp.name).resolve()
        seed=demo_seed()
        del seed["grants"]["sample.review"]
        seed["grants"]["codex.review"]="model"
        seed.update(mode="live",model_limit=1)
        source=seed["fixed"]["source"]
        source["mode"]="live"
        source["batch"].update(id="resp-4/D054/L11-12",lines=[11,12])
        source["rows"]=[{**source["rows"][0],"line":n} for n in (11,12)]
        seed["base"]={"batch":source["batch"]}
        for stub in (patch.object(broker,"seed_from_copy",return_value=seed),
                     patch.object(broker,"handoff_from_copy",return_value={"view":{},"expected":{}}),
                     patch.object(broker.Broker,"check_material")):
            stub.start()
            self.addCleanup(stub.stop)
        self.event=broker.create(self.home,HOST,THREAD,instruction="原演示")
        self.args=(self.home,self.event,THREAD,1)
        self.b=broker.Broker(self.home,self.event)
        self.addCleanup(self.b.close)
        self.path=self.home/THREAD/".system_generated/logs/transcript.jsonl"
        self.path.parent.mkdir(parents=True)
        self.history=record("USER_INPUT",36,"演示准备")
        self.path.write_bytes(self.history)
        monitor.arm(self.home,self.event,brain=self.home,probe_seconds=180)
        self.send=Mock(return_value={"status":"sidecar_queued"})
        self.b.notify(self.send)
        self.original=self.history+message(notice(self.event),37)
        self.path.write_bytes(self.original)

    def test_outbox_one_clarification_then_scoped_cancel(self):
        from pull05.hook import specification
        spec=specification(self.home,self.b.meta())
        self.assertIn(self.event,next(iter(spec.values()))["Stop"][0]["command"])
        from pull05.delivery import clarification,channel
        from pull05.hook import process
        with closing(channel(self.home)) as db, db:
            db.execute("INSERT INTO app VALUES(1,?,1,'listening')",(THREAD,))
            db.execute("INSERT INTO notices VALUES(?,'sent_unconfirmed')",(self.event,))
        with patch("pull05.delivery.signal",return_value="pending") as enqueue:
            response=ag.main(["prepare","--home",str(self.home),"--event",self.event,
                              "--thread",THREAD,"--generation","1","--quota-confirmed","--send"])
            self.assertEqual(response["clarification"],"pending")
            enqueue.assert_called_once_with(self.home,"continue/"+self.event)
        prompt=clarification(self.home,THREAD,self.event)
        with self.assertRaises(ValueError):
            clarification(self.home,THREAD,self.event)
        self.path.write_bytes(self.original+message(prompt))
        self.b.handle("claim",{"event":self.event},HOST,THREAD)
        data=dict(hookEventName="Stop",conversationId=THREAD,rootConversationId=THREAD,
                  fullyIdle=False,transcriptPath=str(self.path),terminationReason="USER_CANCELED")
        self.assertTrue(process(self.home,HOST,THREAD,self.event,1,data,10.))
        self.assertEqual(self.b.status()["stop"]["proof"]["turn"],"step-38")
        self.assertTrue(self.b.blocked())

    def test_clarification_checks_thread_and_intervening_work(self):
        from pull05.delivery import clarification
        ag.prepare(*self.args)
        with self.assertRaises(ValueError):
            clarification(self.home,OTHER,self.event)
        self.path.write_bytes(self.original+record("USER_INPUT",38,"intervening"))
        with self.assertRaises(ValueError):
            clarification(self.home,THREAD,self.event)
        self.assertNotIn("clarification_sending",self.b.status()["events"])

    def test_patch_once_without_claim_or_redispatch(self):
        before=self.b.meta()
        state=self.b.rt.state()
        result=ag.prepare(*self.args)
        with closing(broker.Broker(self.home,self.event)) as reopened:
            after=reopened.meta()
            self.assertEqual(state,reopened.rt.state())
            self.assertEqual(reopened.notify(self.send)["status"],"suppressed")
            self.assertEqual(self.send.call_count,1)
        for name in ("event","generation","thread","revision","claims","phase","notify","lease"):
            self.assertEqual(before[name],after[name])
        watch=after["watch"]
        proof=watch["agy_continuation"]
        self.assertEqual(proof["original_step"],37)
        self.assertEqual(proof["original_instruction"],"原演示")
        self.assertEqual(watch["offset"],len(self.history))
        self.assertEqual(proof["offset"],len(self.original))
        self.assertEqual((proof["probe_seconds"],watch["probe_seconds"]),(180,0))
        self.assertEqual(after["instruction"],ag.INSTRUCTION)
        self.assertIn("progress",result["prompt"])
        self.assertNotIn(notice(self.event),result["prompt"])
        self.assertEqual(result["prompt"],ag.continuation_prompt(self.event))
        with self.assertRaises(ValueError):
            ag.prepare(*self.args)
        self.assertEqual(self.b.status()["events"].count("agy_continue_prepared"),1)

    def test_operator_quota_confirmation_is_required(self):
        before=self.b.meta()
        argv=["prepare","--home",str(self.home),"--event",self.event,
              "--thread",THREAD,"--generation","1"]
        with redirect_stderr(StringIO()),self.assertRaises(SystemExit):
            ag.main(argv)
        self.assertEqual(self.b.meta(),before)
        self.assertEqual(ag.main(argv+["--quota-confirmed"])["event"],self.event)

    def test_concurrent_preparation_only_grants_one_prompt(self):
        gate=Barrier(2,timeout=8)
        def attempt():
            gate.wait()
            try:
                return ag.prepare(*self.args)["prompt"]
            except ValueError:
                return None
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures=[pool.submit(attempt) for _ in range(2)]
            values=[future.result(timeout=12) for future in futures]
        self.assertEqual(values.count(ag.continuation_prompt(self.event)),1)
        self.assertEqual(values.count(None),1)

    def test_unrelated_generation_claim_or_hold_refused(self):
        for thread,generation in ((OTHER,1),(THREAD,2)):
            with self.assertRaises(ValueError):
                ag.prepare(self.home,self.event,thread,generation)
        with self.b.sql:
            self.b.sql.execute("INSERT INTO stops.holds VALUES(?,?,?)",(self.b.scope,"other","manual_hold"))
        with self.assertRaises(ValueError):
            ag.prepare(*self.args)
        self.assertEqual(self.b.meta()["watch"]["probe_seconds"],180)

    def test_already_claimed_refused(self):
        self.b.handle("claim",{"event":self.event},HOST,THREAD)
        with self.assertRaises(ValueError):
            ag.prepare(*self.args)

    def test_original_notification_must_be_unique_and_idle(self):
        for history in (self.history,self.original[:-1],self.history+message(notice("0"*32)),
                        self.original+message(notice(self.event)),
                        self.original+record("USER_INPUT",38),
                        self.original+record("GENERIC",38),
                        self.original+record("PLANNER_RESPONSE",38,"上次已处理")):
            self.path.write_bytes(history)
            with self.assertRaises(ValueError):
                ag.prepare(*self.args)
        self.assertNotIn("agy_continuation",self.b.meta()["watch"])

    def test_match_continuation_during_work_without_final_answer(self):
        extra=message(ag.prepare(*self.args)["prompt"])
        watch=self.b.meta()["watch"]
        self.assertIsNone(ag.continuation_turn(self.path,watch,self.event))
        self.path.write_bytes(self.original+extra+record("PLANNER_RESPONSE",39)+record("GENERIC",40))
        self.assertEqual(ag.continuation_turn(self.path,watch,self.event),"step-38")
        self.assertIsNone(ag.continuation_turn(self.path,watch,"0"*32))
        self.assertIsNone(ag.continuation_turn(self.path,{**watch,"generation":2},self.event))
        self.assertIsNone(ag.continuation_turn(self.home/"unknown",watch,self.event))
        self.assertEqual(self.b.status()["claims"],0)

    def test_ambiguous_replaced_partial_or_replayed_record_refused(self):
        text=ag.prepare(*self.args)["prompt"]
        extra=message(text)
        watch=self.b.meta()["watch"]
        for changed in (self.original+extra[:-1],self.original+extra+extra,
                        self.original+message(text,37),self.original+message(text+"改"),
                        self.original+extra+record("USER_INPUT",39),
                        self.original+extra+message(notice(self.event),39),
                        self.original.replace(b"now",b"old")+extra):
            self.path.write_bytes(changed)
            self.assertIsNone(ag.continuation_turn(self.path,watch,self.event))
