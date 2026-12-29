"""Offline delivery tests. Real SQLite, 0.4 graph and validator, synthetic copy only."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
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
            issue(self.home,next_event)
            self.assertEqual(send.call_count,2)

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
