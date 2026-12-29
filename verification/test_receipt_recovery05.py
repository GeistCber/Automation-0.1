"""Interrupt real ledger commits after a synthetic edition candidate was stored."""

from contextlib import closing
import json
import os
from pathlib import Path
import subprocess
import sys
from unittest import TestCase
from unittest.mock import patch

from kernel03.graph import encode
from kernel03.runtime import Runtime
from pull05 import bridge, scheduler
from pull05.broker import Broker
from verification import test_edition_restart05 as edition


def _child():
    event, review_token, crash = json.load(sys.stdin)
    home = Path.cwd()

    def run():
        if review_token is None:
            return bridge.reconcile(home, event)
        with closing(Broker(home, event)) as broker:
            return broker.decide(review_token, "approve")

    if crash:
        method = "claim" if review_token is None else "observe"
        commit = getattr(Runtime, method)

        def cut_power(*args, **kwargs):
            commit(*args, **kwargs)
            os._exit(73)

        with patch.object(Runtime, method, cut_power):
            run()
        raise AssertionError("commit not reached")

    with (
        patch.object(Runtime, "claim", side_effect=AssertionError("reissued an action")),
        patch("actions04.host.invoke", side_effect=AssertionError("repeated an external action")),
    ):
        print(encode(run()))


class ReceiptRecoveryTests(TestCase):
    def setUp(self):
        t = self.fixture = edition.EditionRestartTests()
        self.addCleanup(t.doCleanups)
        t.setUp()
        t.first = t.schedule()
        t.deliver(t.first)
        self.lease, reply = t.claim_confirm()
        self.answer = edition.answer_from_prompt(reply)
        saved = t.submit(self.lease, self.answer)
        self.candidate = saved["candidate"]
        with closing(Broker(t.home, t.first)) as b:
            self.model_token = b.rt.state()["entry"]
        edition.append(t.codex, edition.sim.execution(encode(saved)), edition.sim.DONE)

    def process(self, token=None, *, crash=False):
        t = self.fixture
        keep = ("SYSTEMROOT", "WINDIR", "TEMP", "TMP", "PATH", "COMSPEC", "PATHEXT")
        env = {k: os.environ[k] for k in keep if k in os.environ}
        env["PYTHONPATH"] = os.pathsep.join(map(str, (t.client, edition.ROOT)))
        command = "from verification.test_receipt_recovery05 import _child; _child()"
        proc = subprocess.run(
            [sys.executable, "-B", "-S", "-X", "utf8", "-c", command],
            env=env,
            cwd=t.home,
            input=encode([t.first, token, crash]).encode(),
            capture_output=True,
            timeout=20,
        )
        self.assertEqual(proc.returncode, 73 if crash else 0, proc.stderr.decode("utf-8"))
        if not crash:
            return json.loads(proc.stdout)

    def interrupted(self, phase, status):
        t = self.fixture
        with closing(Broker(t.home, t.first)) as b:
            b.audit()
            m, state = b.meta(), b.rt.state()
            self.assertEqual((m["phase"], state["pending"]["status"]), (phase, status))
            self.assertEqual((m["turn"], m["candidate"]), (edition.sim.TURN, self.candidate))
            self.assertEqual(state["facts"]["answer"], self.answer)
            self.assertEqual(state["entry"], state["pending"]["token"])
            return state

    def finish(self, interrupted_token):
        t = self.fixture
        record = bridge.close_batch(t.home, t.first, self.candidate)
        self.assertEqual(record["status"], "merged")
        replay = bridge.close_batch(t.home, t.first, self.candidate)
        self.assertEqual(replay, {**record, "status": "duplicate"})
        t.check_copy(self.answer, self.candidate, record["receipt"])
        with closing(Broker(t.home, t.first)) as b:
            events = b.status()["events"]
            for kind in (
                "claimed",
                "confirmed",
                "stored",
                "native_receipt_verified",
                "verified",
                "decision",
            ):
                self.assertEqual(events.count(kind), 1, kind)
            for token in (self.model_token, interrupted_token):
                kinds = [r["kind"] for r in b.rt.history() if r["detail"].get("token") == token]
                self.assertEqual(kinds, ["issued", "received", "transition"])
        with scheduler.Scheduler(t.home) as queue:
            child = queue.get(record["next"])
            self.assertEqual((child["trigger"], child["parent"]), ("result", t.first))
            self.assertEqual(child["payload"]["receipt"], record["receipt"])
            self.assertEqual(child["target"], edition.AG)
            self.assertCountEqual(
                [event for (event,) in queue.db.execute("SELECT event FROM wake_events")],
                [t.first, record["next"]],
            )

    def test_local_proof_issued_before_crash_continues_same_turn(self):
        t = self.fixture
        self.process(crash=True)
        state = self.interrupted("checking", "issued")
        self.assertNotIn("proof", state["facts"])
        review = self.process()
        self.assertEqual(review["status"], "review")
        self.assertEqual((review["turn"], review["candidate"]), (edition.sim.TURN, self.candidate))
        report = t.control("report")
        self.assertEqual(report["answer"], self.answer)
        t.control("decide", "--choice", "approve", "--token", report["review_token"])
        self.finish(state["entry"])

    def test_human_receipt_survives_crash_before_advance(self):
        t = self.fixture
        self.assertEqual(bridge.reconcile(t.home, t.first)["status"], "review")
        token = t.control("report")["review_token"]
        self.process(token, crash=True)
        state = self.interrupted("review", "received")
        self.assertEqual(state["entry"], token)
        self.assertEqual(
            state["pending"]["payload"],
            {"decision": "approve", "actor": "operator", "reviewed_hash": self.candidate},
        )
        for key, choice in ((self.lease, "approve"), (token, "reject")):
            t.cli("decide", "--event", t.first, "--choice", choice, "--token", key, error="令牌")
            self.assertEqual(self.interrupted("review", "received"), state)
        with self.assertRaisesRegex(ValueError, "明确批准"):
            bridge.close_batch(t.home, t.first, self.candidate)
        self.assertEqual(self.process(token)["phase"], "closed")
        self.finish(token)
