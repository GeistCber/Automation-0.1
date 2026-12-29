"""Cross-process corrections on a temporary two-batch copy with simulated host I/O."""

from unittest import TestCase

from verification import test_edition_restart05 as edition


class CorrectionTests(TestCase):
    def setUp(self):
        # Reuse the CLI fixture without inheriting or rediscovering its test methods.
        self.flow = edition.EditionRestartTests()
        self.addCleanup(self.flow.doCleanups)
        self.flow.setUp()
        self.flow.first = self.flow.schedule()

    def correct(self, claim, ack, previous, text):
        t = self.flow
        stale = edition.answer_from_prompt(previous)
        old_key = previous.get("submit_token", claim)
        t.control("correct", "--text", text)
        t.agent("submit", token=old_key, answer=stale, error="失效")
        reply = t.agent("confirm", token=claim, ack=ack)
        self.assertEqual(t.agent("confirm", token=claim, ack=ack), reply)
        self.assertEqual(reply["instruction"], text)
        change = reply["correction"]
        self.assertEqual(set(change), {"revision", "attempt", "work_hash", "instruction_hash"})
        self.assertNotEqual(change["attempt"], stale["attempt"])
        self.assertEqual(
            reply["work"], previous["work"].replace(stale["attempt"], change["attempt"], 1)
        )
        for key in ("terms", "predecessor", "prior_open_questions"):
            self.assertEqual(reply[key], previous[key])
        permit = reply["submit_token"]
        self.assertNotIn(permit, (old_key, claim))
        t.agent("submit", token=old_key, answer=stale, error="失效")
        t.agent("submit", token=permit, answer=stale, error="纠正")
        self.assertIsNone(t.control("audit")["candidate"])
        return reply

    def test_two_corrections_reject_prior_answers_and_pass_only_approved_text_to_child(self):
        t = self.flow
        t.deliver(t.first)
        claim, original = t.claim_confirm()
        ack = t.control("report")["ack"]
        first = self.correct(claim, ack, original, "重核首批末句。")
        final = self.correct(claim, ack, first, "补全首批末句，保留异文。")
        self.assertGreater(final["correction"]["revision"], first["correction"]["revision"])
        permit = final["submit_token"]
        t.agent("submit", token=permit, answer=edition.answer_from_prompt(original), error="纠正")
        answer = edition.answer_from_prompt(final)
        answer["rows"][-1]["translation"] += "修订后的首批末句。"
        t.agent("submit", token=claim, answer=answer, error="失效")
        saved = t.submit(permit, answer)
        record = t.approve_close(answer, saved)
        parent = {
            "event": t.first,
            "host": "codex",
            "batch": answer["batch"],
            "candidate": saved["candidate"],
            "receipt": record["receipt"],
            "last_paragraph": answer["rows"][-1]["translation"],
        }
        t.second_batch(record["next"], parent, interrupt=False)

    def test_corrected_batch_survives_pause_with_new_permit_and_same_material(self):
        t = self.flow
        event, parent = t.first_batch(interrupt=False)
        t.deliver(event)
        claim, original = t.claim_confirm(parent)
        ack = t.control("report")["ack"]
        reply = self.correct(claim, ack, original, "补齐末段校记，保留条号疑点。")
        pair = t.pairs[11]
        progress = t.agent(
            "progress", token=claim, line=11, latin=pair["latin"][:16], chinese=pair["chinese"]
        )
        self.assertEqual(progress["status"], "matched")
        old_key = reply["submit_token"]
        answer = edition.answer_from_prompt(reply)
        answer["rows"][-1]["note"] += "补校后条号仍待核。"
        t.pause(old_key, answer)
        self.assertEqual(t.control("resume")["generation"], 2)
        t.deliver(event, 2)
        new_claim = t.agent("claim", legacy=True)["token"]
        self.assertNotEqual(new_claim, claim)
        resumed = t.agent("confirm", token=new_claim, ack=ack)
        permit = resumed["submit_token"]
        self.assertNotIn(permit, (old_key, new_claim))
        resume = resumed["resume"]
        self.assertEqual(resume["progress"]["matched"], [{"line": 11, "pairs": 1}])
        self.assertEqual(resumed, {**reply, "submit_token": permit, "resume": resume})
        t.agent("submit", token=old_key, answer=answer, error="失效")
        t.agent("submit", token=permit, answer=edition.answer_from_prompt(original), error="纠正")
        saved = t.submit(permit, answer)
        record = t.approve_close(answer, saved)
        self.assertEqual(record["state"], "copy_complete")
        self.assertIsNone(record["next"])
