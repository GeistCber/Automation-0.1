"""Offline delivery tests. Real SQLite, 0.4 graph and validator, synthetic copy only."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
from unittest import TestCase
from unittest.mock import Mock, patch

from actions04.demo import demo_seed
from jobs.descartes import Review
from kernel03.graph import digest
from pull05 import broker
from pull05.events import Inbox
from pull05 import hook, monitor
from pull05.delivery import notice
from automation05 import issue, follow, tools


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
        seed["base"] = {"batch":source["batch"]}
        job = Review(None)
        job.pairs = {r["line"]: r for r in source["rows"]}
        self.ack = dict(instance="example", revision=26, previous_executor="codex-app-server",
                        last_batch="earlier", stop_reason="manual_hold", next_batch="sample",
                        last_effect="last")
        self.view = dict(instance="example", revision=26, previous_executor="codex-app-server",
                         batches=[{"id":"earlier"}, source["batch"]], last_stop={"reason":"manual_hold"},
                         receipts=[{"batch_id":"earlier", "effect_id":"last"}])
        self.answer = {"attempt":source["attempt"], "batch":source["batch"]["id"], "rows":[{
            **source["rows"][0], "verdict":"证据不足", "note":"离线样例文字过短，缺少语境，不能确认译文的准确性。"}]}
        for stub in (patch.object(broker, "seed_from_copy", return_value=seed),
                     patch.object(broker, "handoff_from_copy", return_value={"view":self.view,"expected":self.ack}),
                     patch.object(broker.Broker, "check_material", return_value=job)):
            stub.start()
            self.addCleanup(stub.stop)
        self.event = broker.create(self.home, CODEX, THREAD)
        self.b = self.open_broker()

    def open_broker(self):
        obj = broker.Broker(self.home,self.event)
        self.addCleanup(obj.close)
        return obj

    def call(self, name, host=CODEX, thread=THREAD, **args):
        return self.b.handle(name, {"event":self.event, **args}, host, thread)

    def confirmed(self):
        token = self.call("claim")["token"]
        self.call("confirm",token=token,ack=self.ack)
        return token

    def synthetic_watch(self):
        # Exercise only the broker. No rollout, host configuration or desktop is accessed.
        with self.b.transaction() as m:
            m["watch"] = {k:m[k] for k in ("host","thread","generation")}
        self.b.notify(Mock(return_value={"status":"queued"}))
        return {"source":"codex.turn_aborted","reason":"interrupted","turn":"synthetic-turn"}

    def test_notification_is_not_a_claim_and_replay_is_suppressed(self):
        send = Mock(return_value={"status":"queued"})
        self.assertEqual(self.b.notify(send)["status"],"queued")
        self.assertEqual(broker.create(self.home,CODEX,THREAD,event=self.event),self.event)
        with self.assertRaises(ValueError):
            broker.create(self.home,CODEX,OTHER,event=self.event)
        reopened = self.open_broker()
        self.assertEqual(reopened.notify(send)["status"],"suppressed")
        send.assert_called_once_with(CODEX,THREAD,self.event)
        self.assertEqual(reopened.status()["claims"],0)
        self.assertEqual(reopened.rt.state()["pending"]["status"],"ready")

    def test_uncertain_delivery_never_retries_automatically(self):
        send = Mock(side_effect=TimeoutError("no reply"))
        with self.assertRaises(TimeoutError):
            self.b.notify(send)
        reopened = self.open_broker()
        self.assertEqual(reopened.status()["notify"],"unknown")
        self.assertEqual(reopened.notify(send)["status"],"suppressed")
        self.assertEqual(send.call_count,1)
        self.assertEqual(reopened.status()["claims"],0)

    def test_concurrent_claim_has_one_winner_and_one_issued_event(self):
        gate = Barrier(2,timeout=10)

        def compete():
            with closing(broker.Broker(self.home,self.event)) as obj:
                gate.wait()
                try:
                    return obj.handle("claim",{"event":self.event},CODEX,THREAD)["token"]
                except ValueError:
                    return None

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(compete) for _ in range(2)]
            winners = [f.result(timeout=15) for f in futures]
        self.assertEqual(winners.count(None),1)
        self.assertEqual(self.b.status()["claims"],1)
        self.assertEqual(self.b.status()["events"].count("claimed"),1)
        self.assertEqual(self.b.rt.audit()["issued"],2)  # prepare and one model action

    def test_crash_after_issue_does_not_issue_another_model_action(self):
        original = self.b.rt.claim

        def interrupted(rev):
            original(rev)
            raise RuntimeError("stopped between durable writes")

        with patch.object(self.b.rt,"claim",side_effect=interrupted), self.assertRaises(RuntimeError):
            self.call("claim")
        self.b = self.open_broker()
        with self.assertRaises(ValueError):
            self.call("claim")
        self.assertEqual(self.b.rt.audit()["issued"],2)
        self.assertEqual(self.b.status()["claims"],1)
        self.assertEqual(self.b.notify(Mock())["status"],"suppressed")
        self.b.control("pause")
        with self.assertRaises(ValueError):
            self.b.control("resume")
        self.assertEqual(self.b.rt.state()["mode"],"paused")
        self.assertTrue(self.b.blocked())
        self.b.control("resume",text="已核对领取中断且未交付工作单")
        self.assertTrue(self.confirmed())
        self.assertEqual(self.b.audit()["issued"],2)

    def test_wrong_host_thread_event_token_and_ack_are_refused(self):
        for host,thread in ((AGY,THREAD),(CODEX,OTHER)):
            with self.assertRaises(ValueError):
                self.call("claim",host,thread)
        with self.assertRaises(ValueError):
            self.call("claim",event="0"*32)
        self.assertEqual(self.b.status()["claims"],0)
        first = self.call("claim")
        self.assertEqual(first["view"],self.view)
        self.assertNotIn("work",first)
        self.assertNotIn("expected",first)
        token = first["token"]
        for supplied,ack in (("wrong",self.ack),(token,{**self.ack,"stop_reason":"quota"}),
                             (token,{**self.ack,"revision":26.0})):
            with self.assertRaises(ValueError):
                self.call("confirm",token=supplied,ack=ack)
        with self.assertRaises(ValueError):
            self.call("submit",token=token,answer=self.answer)
        self.assertEqual(self.b.status()["phase"],"claimed")

    def test_paused_lease_rejected_after_restart_and_explicit_rebinding(self):
        token = self.confirmed()
        self.b.control("pause")
        self.b = self.open_broker()
        self.assertEqual(self.b.notify(Mock())["status"],"suppressed")
        with self.assertRaises(ValueError):
            self.call("submit",token=token,answer=self.answer)
        with self.assertRaises(ValueError):
            self.call("claim")
        self.b.control("resume",host=AGY,thread=OTHER)
        with self.assertRaises(ValueError):
            self.call("claim")
        fresh = self.call("claim",AGY,OTHER)["token"]
        self.assertNotEqual(fresh,token)
        self.call("confirm",AGY,OTHER,token=fresh,ack=self.ack)
        with self.assertRaises(ValueError):
            self.call("submit",AGY,OTHER,token=token,answer=self.answer)
        self.call("submit",AGY,OTHER,token=fresh,answer=self.answer)
        self.assertEqual(self.b.status()["generation"],2)
        self.assertEqual(self.b.rt.audit()["issued"],2)

    def test_correction_requires_reconfirmation_and_reaches_the_review(self):
        token = self.confirmed()
        self.b.control("correct",text="保留原拼写")
        with self.assertRaises(ValueError):
            self.call("submit",token=token,answer=self.answer)
        order = self.call("confirm",token=token,ack=self.ack)
        self.assertEqual(order["instruction"],"保留原拼写")
        self.call("submit",token=token,answer=self.answer)
        self.b.verify(THREAD,"observed-turn")
        self.assertEqual(self.b.rt.state()["facts"]["evidence"]["instruction"],"保留原拼写")

    def test_duplicate_conflict_and_human_review_boundary(self):
        token = self.confirmed()
        row = self.answer["rows"][0]
        wrong = {**self.answer,"rows":[{**row,"latin":"invalid quotation"}]}
        with self.assertRaises((ValueError,AssertionError,RuntimeError)):
            self.call("submit",token=token,answer=wrong)
        self.assertEqual(self.b.status()["phase"],"confirmed")
        self.assertEqual(self.call("submit",token=token,answer=self.answer)["status"],"stored")
        self.assertEqual(self.call("submit",token=token,answer=self.answer)["status"],"duplicate")
        other = {**self.answer,"rows":[{**row,"verdict":"疑有出入"}]}
        with self.assertRaises(ValueError):
            self.call("submit",token=token,answer=other)
        self.b.control("pause")
        self.b = self.open_broker()
        with self.assertRaises(ValueError):
            self.b.control("resume",host=AGY,thread=OTHER)
        self.assertEqual(self.b.control("resume")["phase"],"submitted")
        with self.assertRaises(ValueError):
            self.call("claim")
        for thread,turn in ((OTHER,"record"),(THREAD,"")):
            with self.assertRaises(ValueError):
                self.b.verify(thread,turn)
        state = self.b.verify(THREAD,"observed-turn")
        self.assertEqual((state["phase"],state["stage"]),("review","human"))
        self.assertEqual(self.b.verify(THREAD,"observed-turn"),state)
        # Pausing a stored result revoked the lease even though verification resumed.
        with self.assertRaises(ValueError):
            self.call("submit",token=token,answer=self.answer)
        self.assertEqual(self.b.status()["events"].count("stored"),1)
        facts = self.b.rt.state()["facts"]
        self.assertNotIn("decision",facts)
        self.assertEqual(facts["proof"]["candidate"],digest(self.answer))
        self.assertEqual(facts["proof"]["matched_quotes"],2)
        self.assertEqual(self.b.rt.audit()["received"],3)

    def test_stop_from_window_invalidates_token_and_blocks_replay(self):
        token=self.confirmed()
        self.assertEqual(self.call("stop",token=token)["status"],"paused")
        self.assertEqual(self.open_broker().notify(Mock())["status"],"suppressed")
        with self.assertRaises(ValueError):
            self.call("submit",token=token,answer=self.answer)
        self.b.control("resume",host=AGY,thread=OTHER)
        with self.assertRaises(ValueError):
            self.call("stop",token=token)
        self.assertNotEqual(self.call("claim",AGY,OTHER)["token"],token)

    def test_native_stop_requires_current_watch_and_exact_interruption(self):
        proof = self.synthetic_watch()
        token = self.confirmed()
        before = self.b.rt.state()
        watch = self.b.meta()["watch"]
        for wrong in (None,{**watch,"host":AGY},{**watch,"thread":OTHER},{**watch,"generation":2}):
            with self.subTest(watch=wrong):
                with self.b.transaction() as m:
                    if wrong is None:
                        m.pop("watch")
                    else:
                        m["watch"] = wrong
                with self.assertRaises(ValueError):
                    self.b.native_stop(THREAD,1,proof)
        with self.b.transaction() as m:
            m["watch"] = watch
        for thread,generation,record in (
                (OTHER,1,proof),(THREAD,2,proof),(THREAD,1,{**proof,"turn":" "}),
                (THREAD,1,{**proof,"reason":"timeout"}),
                (THREAD,1,{**proof,"source":"antigravity.Stop","reason":"USER_CANCELED"})):
            with self.subTest(thread=thread,generation=generation,record=record), self.assertRaises(ValueError):
                self.b.native_stop(thread,generation,record)
        self.assertEqual(self.b.rt.state(),before)
        self.assertEqual(self.b.meta()["lease"],token)
        self.assertFalse(self.b.blocked())

    def test_native_pause_survives_reopen_and_rejects_old_token_on_same_thread(self):
        proof = self.synthetic_watch()
        old = self.confirmed()
        before = self.b.rt.state()
        self.assertTrue(self.b.native_stop(THREAD,1,proof))
        self.b.close()
        self.b = self.open_broker()
        self.assertFalse(self.b.native_stop(THREAD,1,proof))
        paused = self.b.status()
        self.assertEqual((paused["phase"],paused["runtime_mode"]),("paused","paused"))
        self.assertEqual(paused["revision"],before["rev"]+1)
        self.assertEqual(paused["events"].count("native_stop"),1)
        self.assertEqual(self.b.rt.state()["last_stop"]["proof"],proof)
        self.assertEqual(self.b.rt.state()["pending"]["status"],"held")
        self.assertIsNone(self.b.meta()["lease"])
        self.assertTrue(paused["blocked"])
        self.assertEqual(self.b.audit()["issued"],2)
        for name,args in (("claim",{}),("confirm",{"token":old,"ack":self.ack}),
                          ("submit",{"token":old,"answer":self.answer})):
            with self.subTest(action=name), self.assertRaises(ValueError):
                self.call(name,**args)
        self.assertEqual(self.b.status(),paused)
        self.assertNotIn("answer",self.b.meta())
        self.b.control("resume")
        self.assertFalse(self.b.blocked())
        self.assertEqual(self.b.rt.state()["entry"],before["entry"])
        self.assertEqual(self.b.rt.state()["facts"],before["facts"])
        fresh = self.confirmed()
        self.assertNotEqual(fresh,old)
        with self.assertRaises(ValueError):
            self.b.native_stop(THREAD,1,proof)
        with self.assertRaises(ValueError):
            self.call("stop",token=old)
        with self.assertRaises(ValueError):
            self.call("submit",token=old,answer=self.answer)
        self.call("submit",token=fresh,answer=self.answer)
        self.b.verify(THREAD,"next-turn")
        self.assertEqual(self.b.rt.state()["facts"]["evidence"]["generation"],2)
        self.assertEqual(self.b.audit()["issued"],3)  # prepare, one model action, verify

    def test_native_stop_rolls_back_runtime_lease_and_scope_together(self):
        proof = self.synthetic_watch()
        token = self.confirmed()
        before = self.b.status()
        with patch.object(self.b,"log",side_effect=RuntimeError("interrupted")), self.assertRaises(RuntimeError):
            self.b.native_stop(THREAD,1,proof)
        self.b = self.open_broker()
        self.assertEqual(self.b.status(),before)
        self.assertEqual(self.b.meta()["lease"],token)
        self.assertTrue(self.b.native_stop(THREAD,1,proof))
        self.assertEqual(self.b.audit()["events"],before["revision"]+1)

    def ag_fixture(self):
        event=broker.create(self.home,AGY,OTHER)
        obj=broker.Broker(self.home,event)
        self.addCleanup(obj.close)
        path=self.home/OTHER/".system_generated/logs/transcript.jsonl"
        path.parent.mkdir(parents=True)
        path.write_bytes(b'{"type":"USER_INPUT"}\n')
        data=dict(hookEventName="Stop",conversationId=OTHER,rootConversationId=OTHER,
                  fullyIdle=False,transcriptPath=str(path),terminationReason="USER_CANCELED")
        def invoke(generation=1,**delta):
            return hook.process(self.home,AGY,OTHER,event,generation,{**data,**delta},10.)
        invoke(terminationReason="NO_TOOL_CALL",fullyIdle=True)
        self.assertIn("hook_control",obj.status()["events"])
        monitor.arm(self.home,event,brain=self.home)
        obj.notify(Mock(return_value={"status":"sent_unconfirmed"}))
        with path.open("a",encoding="utf8") as f:
            row=dict(type="SYSTEM_MESSAGE",step_index=17,content=(
                "<SYSTEM_MESSAGE>\n[Message] timestamp=now sender=system priority=MESSAGE_PRIORITY_HIGH content="+
                notice(event)+"\n</SYSTEM_MESSAGE>"))
            f.write(json.dumps(row)+"\n")
        obj.handle("claim",{"event":event},AGY,OTHER)
        return obj,invoke,path

    def test_stop_callback_only_own_top_level_generation_and_cancel(self):
        obj,invoke,path=self.ag_fixture()
        for delta in (dict(hookEventName="PreInvocation"),dict(conversationId=THREAD),
                      dict(rootConversationId=THREAD),dict(transcriptPath=str(self.home)),
                      dict(generation=2),dict(fullyIdle="true"),
                      *(dict(terminationReason=r) for r in ("NO_TOOL_CALL","ERROR","MAX_TOKEN_BUDGET_EXCEEDED"))):
            self.assertIsNone(invoke(**delta))
            self.assertEqual(obj.status()["phase"],"claimed")
        self.assertTrue(invoke(executionNum=0))
        self.assertFalse(invoke(executionNum=0))
        proof=obj.status()["stop"]["proof"]
        self.assertEqual((proof["turn"],proof["fully_idle"]),("step-17",False))
        self.assertEqual(obj.status()["events"].count("revoked"),1)
        self.assertEqual(obj.rt.state()["pending"]["status"],"held")
        obj.control("resume")
        self.assertIsNone(invoke())
        self.assertFalse(obj.blocked())

    def test_hook_spec_only_for_pending_generation_no_credentials(self):
        command=hook.specification(self.home,self.b.meta())["hooks"]["Interrupt"][0]["hooks"][0]
        self.assertEqual(command["timeout"],3)
        self.assertIn(THREAD,command["command"])
        self.assertTrue(command["command"].endswith(self.event+" 1"))
        self.call("claim")
        with self.assertRaises(ValueError):
            hook.specification(self.home,self.b.meta())
        self.b.control("pause")
        self.b.control("resume",host=AGY,thread=OTHER)
        spec=hook.specification(self.home,self.b.meta())
        command=next(iter(spec.values()))["Stop"][0]["command"]
        self.assertIn(OTHER,command)
        self.assertNotIn(THREAD,command)
        self.assertTrue(command.endswith(self.event+" 2"))

    def test_interrupt_hook_then_observer_only_one_stop(self):
        path=self.home/"sessions"/("rollout-token-"+THREAD+".jsonl")
        path.parent.mkdir()
        def emit(kind,**body):
            with path.open("a",encoding="utf8") as f:
                f.write(json.dumps({"type":kind,"payload":body})+"\n")
        emit("session_meta",id=THREAD)
        monitor.arm(self.home,self.event,codex_home=self.home)
        self.b.notify(Mock(return_value={"status":"queued"}))
        emit("event_msg",type="task_started",turn_id="t1")
        emit("event_msg",type="item_completed",thread_id=THREAD,turn_id="t1",
             item={"type":"UserMessage","content":[{"type":"text","text":notice(self.event)}]})
        self.call("claim")
        payload={"hook_event_name":"Interrupt","session_id":THREAD,"turn_id":"t1"}
        self.assertTrue(hook.process(self.home,CODEX,THREAD,self.event,1,payload,10.))
        emit("event_msg",type="turn_aborted",turn_id="t1",reason="interrupted")
        self.assertEqual(monitor.check(self.open_broker()),"paused")
        self.assertEqual(self.b.status()["events"].count("native_stop"),1)
        self.assertEqual(self.b.status()["stop"]["proof"]["source"],"codex.Interrupt")

    def test_ambiguous_cancel_kept_for_operator(self):
        obj,invoke,path=self.ag_fixture()
        with path.open("ab") as f:
            f.write(b'{"type":"USER_INPUT"}\n')
        invoke()
        self.assertEqual(obj.status()["stop"]["reason"],"reconcile_cancel")
        self.assertTrue(obj.blocked())
        self.assertNotIn("native_stop",obj.status()["events"])
        with self.assertRaises(ValueError):
            obj.control("resume")

    def test_previously_issued_other_lease_frozen_on_same_batch(self):
        token=self.confirmed()
        obj,invoke,path=self.ag_fixture()
        self.assertTrue(invoke())
        self.assertFalse(self.b.status()["lease_active"])
        with self.assertRaises(ValueError):
            self.call("submit",token=token,answer=self.answer)
        self.assertNotIn("stored",self.b.status()["events"])

    def test_native_stop_racing_submission_preserves_only_an_already_stored_result(self):
        proof = self.synthetic_watch()
        token = self.confirmed()
        gate = Barrier(2,timeout=10)

        def compete(stop):
            with closing(broker.Broker(self.home,self.event)) as obj:
                gate.wait()
                if stop:
                    return obj.native_stop(THREAD,1,proof)
                try:
                    reply = obj.handle("submit",{"event":self.event,"token":token,
                                                "answer":self.answer},CODEX,THREAD)
                except ValueError:
                    return "revoked"
                return reply["status"]

        with ThreadPoolExecutor(max_workers=2) as pool:
            stopped,submitted = [pool.submit(compete,x) for x in (True,False)]
            self.assertTrue(stopped.result(timeout=15))
            outcome = submitted.result(timeout=15)
        self.assertIn(outcome,("stored","revoked"))
        m = self.b.meta()
        self.assertEqual(m["phase"],"paused")
        self.assertEqual(m["held"],"submitted" if outcome=="stored" else "confirmed")
        self.assertEqual(m.get("answer"),self.answer if outcome=="stored" else None)
        self.assertEqual(self.b.status()["events"].count("stored"),int(outcome=="stored"))
        self.assertEqual(self.b.audit()["issued"],2)
        with self.assertRaises(ValueError):
            self.call("submit",token=token,answer=self.answer)

    def test_scope_blocks_other_host_and_new_event_but_not_other_batch(self):
        proof = self.synthetic_watch()
        self.confirmed()
        self.b.native_stop(THREAD,1,proof)
        retry = broker.create(self.home,AGY,OTHER,instruction="same work, new event")
        with closing(broker.Broker(self.home,retry)) as other:
            send = Mock()
            self.assertTrue(other.blocked())
            self.assertEqual(other.notify(send)["status"],"suppressed")
            send.assert_not_called()
            with self.assertRaises(ValueError):
                other.handle("claim",{"event":retry},AGY,OTHER)
            with self.assertRaises(ValueError):
                other.control("resume")
            self.assertTrue(self.b.blocked())
        seed = deepcopy(broker.seed_from_copy(self.home))
        seed["base"]["batch"]["id"] = "another-batch"
        seed["fixed"]["source"]["batch"]["id"] = "another-batch"
        with patch.object(broker,"seed_from_copy",return_value=seed):
            separate = broker.create(self.home,CODEX,OTHER)
        with closing(broker.Broker(self.home,separate)) as other:
            self.assertFalse(other.blocked())
            self.assertEqual(other.notify(Mock(return_value={"status":"queued"}))["status"],"queued")

    def test_busy_thread_defers_another_event_and_no_notification_before_due(self):
        next_event=broker.create(self.home,CODEX,THREAD)
        with Inbox(self.home/"inbox05.sqlite3") as box:
            box.put("first","external",{},event=self.event)
            box.put("second","manual",{},event=next_event)
            future=broker.create(self.home,CODEX,OTHER)
            box.put("future","timer",{},event=future,due=4900000000)
        with patch("automation05.codex_queue",return_value={"status":"queued"}) as send:
            self.assertEqual(issue(self.home,future)["delivery"],"deferred_or_already_dispatched")
            issue(self.home,self.event)
            self.assertEqual(issue(self.home,next_event)["delivery"],"busy_deferred")
            self.assertEqual(send.call_count,1)
            self.b.control("pause")
            self.assertEqual(issue(self.home,next_event)["delivery"],"suppressed")
            self.assertEqual(send.call_count,1)
            with Inbox(self.home/"inbox05.sqlite3") as box:
                self.assertEqual(box.get(next_event)["state"],"pending")

    def test_tool_rejects_wrong_environment_and_early_request(self):
        fn=tools(self.home,CODEX)
        with patch.dict("os.environ",CODEX_THREAD_ID=THREAD),self.assertRaises(ValueError):
            fn("claim",{"event":self.event})
        self.b.notify(Mock(return_value={"status":"queued"}))
        with patch.dict("os.environ",CODEX_THREAD_ID=OTHER),self.assertRaises(ValueError):
            fn("claim",{"event":self.event})
        with patch.dict("os.environ",CODEX_THREAD_ID=THREAD):
            self.assertIn("view",fn("claim",{"event":self.event}))

    def test_verified_result_causes_only_one_followup(self):
        with self.assertRaises(ValueError):
            follow(self.home,self.b,CODEX,OTHER,"check")
        token=self.confirmed()
        self.call("submit",token=token,answer=self.answer)
        self.b.verify(THREAD,"native-ui")
        with patch("automation05.codex_queue",return_value={"status":"queued"}) as send:
            first=follow(self.home,self.b,CODEX,OTHER,"check")
            again=follow(self.home,self.b,CODEX,OTHER,"check")
            self.assertEqual(first["event"],again["event"])
            send.assert_called_once()
        with closing(broker.Broker(self.home,first["event"])) as child:
            self.assertEqual(child.seed["predecessor"]["candidate"],digest(self.answer))

    def test_modified_material_cannot_be_submitted(self):
        token=self.confirmed()
        with patch.object(self.b,"check_material",side_effect=ValueError("输入有变化")):
            with self.assertRaises(ValueError):
                self.call("submit",token=token,answer=self.answer)
        self.assertNotIn("answer",self.b.meta())

    def test_explicit_decision_binds_exact_candidate(self):
        token=self.confirmed()
        self.call("submit",token=token,answer=self.answer)
        self.b.verify(THREAD,"native-ui")
        with self.assertRaises(ValueError):
            self.b.decide(token,"approve")
        key=self.b.rt.state()["entry"]
        self.assertEqual(self.b.decide(key,"reject")["stage"],"rejected")
        with self.assertRaises(ValueError):
            self.b.decide(key,"approve")
        self.assertEqual(self.b.audit()["received"],4)
        self.assertEqual(self.b.status()["events"].count("decision"),1)

    def test_claim_budget_is_frozen(self):
        for _ in range(self.b.rules["max_claims"]):
            self.call("claim")
            self.b.control("pause")
            self.b.control("resume")
        with self.assertRaises(ValueError):
            self.call("claim")

    def test_interrupted_verification_reuses_the_stored_answer_and_original_turn(self):
        token = self.confirmed()
        self.call("submit",token=token,answer=self.answer)
        with patch.object(self.b.rt,"advance",side_effect=RuntimeError("interruption")):
            with self.assertRaises(RuntimeError):
                self.b.verify(THREAD,"observed-turn")
        self.b = self.open_broker()
        self.assertEqual(self.b.status()["phase"],"checking")
        self.assertEqual(self.b.rt.state()["pending"]["status"],"received")
        with self.assertRaises(ValueError):
            self.b.verify(THREAD,"wrong-turn")
        self.assertEqual(self.b.verify(THREAD,"observed-turn")["phase"],"review")
        self.assertEqual(self.call("submit",token=token,answer=self.answer)["status"],"duplicate")
        self.assertEqual(self.b.rt.audit()["received"],3)
        self.assertEqual(self.b.status()["events"].count("verified"),1)
