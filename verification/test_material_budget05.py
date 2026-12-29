"""Budget the exact two-batch CLI materials. The desktop transcripts are synthetic."""

from contextlib import closing, contextmanager
from copy import deepcopy
from unittest import TestCase
from unittest.mock import patch

from kernel03.graph import digest, encode
from pull05 import bridge, plan
from pull05.broker import Broker, dbpath
from pull05.scheduler import Scheduler
from verification import test_edition_restart05 as spec


# UTF-8 lengths measured on the independent 07 fixture, not model token counts.
FIRST, CORRECTED = 4410, 4829
SECOND, RESUMED = 6150, 6410
CHANGE = "重新核查译注"


def revise_limit(task, cap):
    updated = deepcopy(task.definition)
    updated["version"] += 1
    updated["limits"]["max_request_bytes"] = cap
    plan.install(task.home, updated, expected=digest(task.definition))
    task.definition = updated


@contextmanager
def queued(cap=None):
    task = spec.EditionRestartTests()
    try:
        task.setUp()
        if cap is not None:
            revise_limit(task, cap)
        task.first = task.schedule()
        yield task
    finally:
        task.doCleanups()


def wire_bytes(view, response):
    return len(encode([view, response]).encode("utf-8"))


class MaterialBudgetTests(TestCase):
    def check_wait(self, task, event, needed, cap):
        with self.assertRaisesRegex(ValueError, "预算") as caught:
            task.deliver(event)
        for count in (needed, cap):
            self.assertIn(str(count), str(caught.exception))
        self.assertFalse(dbpath(task.home, event).exists())
        with Scheduler(task.home) as queue:
            row = queue.get(event)
            self.assertEqual((row["state"], row["hold"]), ("uncertain", "wait"))
            self.assertIsNotNone(row["attempt"])
            self.assertEqual(len(queue.box.attempts(event)), 1)
            slots = queue.db.execute("SELECT event,target,scope,local FROM slots")
            self.assertEqual(list(map(tuple, slots)), [(event, row["target"], row["scope"], 1)])
        return row

    def test_failure_before_publication_keeps_one_attempt_and_frozen_limit(self):
        for cap in (3200, 4000, FIRST - 1):
            with self.subTest(cap=cap), queued(cap) as task:
                original = self.check_wait(task, task.first, FIRST, cap)
                self.assertEqual(task.schedule(), task.first)
                self.assertEqual(
                    bridge.pump(task.home, "codex", spec.sim.TARGET, expected=task.first),
                    {"status": "held"},
                )
                revise_limit(task, 24576)
                task.cli(
                    "scheduler",
                    "resume",
                    "--scope",
                    original["scope"],
                    "--evidence",
                    "复核原事件仍受原计划上限约束",
                )
                self.assertEqual(self.check_wait(task, task.first, FIRST, cap), original)
                task.signal.assert_not_called()

    def test_exact_first_budget_and_default_release_the_complete_original_response(self):
        for cap in (FIRST, None):
            with self.subTest(cap=cap), queued(cap) as task:
                task.deliver(task.first)
                token, reply = task.claim_confirm()
                with closing(Broker(task.home, task.first)) as broker:
                    view = broker.seed["fixed"]["handoff"]["view"]
                    self.assertEqual(wire_bytes(view, reply), FIRST)
                    self.assertEqual(len(reply["work"].encode()), 2132)
                    self.assertEqual(broker.meta()["claims"], 1)
                task.submit(token, spec.answer_from_prompt(reply))

    def test_legacy_order_without_a_claim_is_rechecked_before_spending_one(self):
        with queued(4000) as task:
            # Simulate an old projection only for creation. A fresh, unpatched
            # interpreter must recheck the exact response on every claim attempt.
            with patch("pull05.material.confirmation", return_value=None):
                task.deliver(task.first)
            before = task.control("audit")
            for legacy in (True, False):
                task.agent("claim", legacy=legacy, error="预算")
            after = task.control("audit")
            self.assertEqual(after["phase"], "ready")
            self.assertEqual(after["claims"], 0)
            self.assertFalse(after["lease_active"])
            self.assertEqual(after["revision"], before["revision"])
            self.assertEqual(after["events"], before["events"])

    def test_legacy_claim_is_revoked_on_over_budget_confirmation(self):
        with queued(4000) as task:
            # Persist the old claimed state without changing the plan or editing a DB.
            with patch("pull05.material.confirmation", return_value=None):
                task.deliver(task.first)
                with closing(Broker(task.home, task.first)) as broker:
                    grant = broker.handle("claim", {"event": task.first}, "codex", spec.sim.TARGET)
                    ack = broker.seed["fixed"]["handoff"]["expected"]
            task.agent("confirm", token=grant["token"], ack=ack, error="预算")
            status = task.control("audit")
            self.assertEqual(status["phase"], "paused")
            self.assertEqual(status["stop"]["reason"], "material_budget")
            self.assertEqual(status["claims"], 1)
            self.assertFalse(status["lease_active"])
            self.assertEqual(status["events"].count("revoked"), 1)
            self.assertNotIn("confirmed", status["events"])
            task.agent("confirm", token=grant["token"], ack=ack, error="令牌失效")
            with closing(Broker(task.home, task.first)) as broker:
                self.assertIsNone(broker.meta()["lease"])
                self.assertEqual(broker.rt.state()["pending"]["status"], "held")

    def test_over_budget_correction_revokes_existing_lease_and_retains_instruction(self):
        with queued(CORRECTED - 1) as task:
            task.deliver(task.first)
            token, reply = task.claim_confirm()
            task.cli("correct", "--event", task.first, "--text", CHANGE, error="预算")
            status = task.control("audit")
            self.assertEqual((status["phase"], status["runtime_mode"]), ("paused", "paused"))
            self.assertEqual(status["stop"]["reason"], "material_budget")
            self.assertEqual(status["instruction"], CHANGE)
            self.assertEqual(status["correction"]["revision"], 1)
            self.assertEqual(status["events"].count("revoked"), 1)
            self.assertEqual(status["claims"], 1)
            self.assertFalse(status["lease_active"])
            task.agent(
                "submit", token=token, answer=spec.answer_from_prompt(reply), error="令牌失效"
            )
            with closing(Broker(task.home, task.first)) as broker:
                self.assertIsNone(broker.meta()["lease"])
                self.assertNotIn("submit_token", broker.meta())
                self.assertNotIn("candidate", broker.meta())
                self.assertEqual(broker.rt.state()["pending"]["status"], "held")

    def test_exact_correction_budget_includes_new_submission_permit(self):
        with queued(CORRECTED) as task:
            task.deliver(task.first)
            token, original = task.claim_confirm()
            with closing(Broker(task.home, task.first)) as broker:
                ack = broker.meta()["ack"]
                view = broker.seed["fixed"]["handoff"]["view"]
            task.control("correct", "--text", CHANGE)
            reply = task.agent("confirm", token=token, ack=ack)
            self.assertEqual(wire_bytes(view, reply), CORRECTED)
            self.assertEqual(reply["instruction"], CHANGE)
            self.assertNotEqual(reply["submit_token"], token)
            self.assertNotEqual(reply["work"], original["work"])
            self.assertEqual(reply, task.agent("confirm", token=token, ack=ack))

    def test_second_batch_failure_does_not_replay_or_erase_the_approved_parent(self):
        with queued(SECOND - 1) as task:
            child, parent = task.first_batch(interrupt=False)
            row = self.check_wait(task, child, SECOND, SECOND - 1)
            self.assertEqual(row["parent"], task.first)
            self.assertEqual(row["payload"]["receipt"], parent["receipt"])
            task.signal.assert_not_called()
            with closing(Broker(task.home, task.first)) as broker:
                broker.audit()
                self.assertEqual(broker.meta()["merged"], parent["receipt"])
                self.assertEqual(broker.status()["events"].count("merged"), 1)
                cursor = broker.sql.execute("SELECT last,next FROM stops.copy_cursor").fetchall()
                self.assertEqual(cursor, [(85, 86)])

    def test_resume_one_byte_short_preserves_the_original_hold_progress_and_generation(self):
        with queued(RESUMED - 1) as task:
            child, parent = task.first_batch(interrupt=False)
            task.deliver(child)
            key, reply = task.claim_confirm(parent)
            with closing(Broker(task.home, child)) as broker:
                self.assertEqual(wire_bytes(broker.seed["fixed"]["handoff"]["view"], reply), SECOND)
            pair = task.pairs[11]
            task.agent(
                "progress", token=key, line=11, latin=pair["latin"][:16], chinese=pair["chinese"]
            )
            task.pause(key, spec.answer_from_prompt(reply))
            before = task.control("audit")
            with closing(Broker(task.home, child)) as broker:
                progress = broker.progress_history(broker.meta())
                self.assertTrue(progress)
            task.cli("resume", "--event", child, error="预算")
            after = task.control("audit")
            for field in ("phase", "runtime_mode", "stop", "generation", "claims", "revision"):
                self.assertEqual(after[field], before[field])
            self.assertEqual(after["phase"], "paused")
            self.assertFalse(after["lease_active"])
            with closing(Broker(task.home, child)) as broker:
                self.assertEqual(broker.progress_history(broker.meta()), progress)
                self.assertEqual(broker.rt.state()["pending"]["status"], "held")
            self.assertEqual(task.signal.call_count, 1)

    def test_exact_resume_budget_keeps_the_full_work_and_receipts(self):
        with queued(RESUMED) as task:
            child, parent = task.first_batch(interrupt=False)
            task.second_batch(child, parent, interrupt=True)
