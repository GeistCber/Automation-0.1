"""Offline transfer tests. No lane, account, UI, model or real archive is accessed."""

from contextlib import closing
import json
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory
from unittest import TestCase

from actions04.host import ROOT
from kernel03.graph import digest, load
from pull05 import broker, ownership, plan, transfer
from pull05.exercise import count, receive
from verification import test_broker05 as fixture


SOURCE = fixture.THREAD
TARGET = fixture.OTHER
ASSETS = ROOT.parent / "business05"
DEFINITION = ASSETS / "count-plan.json"


class TransferTest(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.src = self.root / "src"
        self.dst = self.root / "dst"
        self.file = self.root / "portable.json"
        self.plan = plan.read_definition(DEFINITION)
        for home in (self.src, self.dst):
            home.mkdir()
            copyfile(ASSETS / "inventory.json", home / "inventory.json")
            plan.install(home, self.plan)
        self.event = broker.create(self.src, "codex", SOURCE, **plan.options(self.plan))
        self.b = self.open(self.src)

    def open(self, home):
        obj = broker.Broker(home, self.event)
        self.addCleanup(obj.close)
        return obj

    def call(self, name, **kw):
        return self.b.handle(name, dict(event=self.event, **kw), "codex", SOURCE)

    def confirm(self):
        token = self.call("claim")["token"]
        self.call("confirm", token=token, ack=self.b.seed["fixed"]["handoff"]["expected"])
        return token

    def submit(self):
        token = self.confirm()
        s = self.b.seed["fixed"]["source"]
        answer = dict(
            attempt=s["attempt"],
            batch=s["batch"]["id"],
            rows=[{"sku": "A01", "delta": -2}, {"sku": "B02", "delta": 3}],
        )
        self.call("submit", token=token, answer=answer)
        return token

    def export(self):
        result = transfer.main(
            ["export", "--home", str(self.src), "--file", str(self.file), "--event", self.event]
        )
        self.sha = result["digest"]
        self.assertEqual(self.sha, digest(load(self.file)))

    def restore(self):
        return transfer.main(
            [
                "restore",
                "--home",
                str(self.dst),
                "--file",
                str(self.file),
                "--host",
                "antigravity",
                "--thread",
                TARGET,
                "--digest",
                self.sha,
                "--definition",
                str(DEFINITION),
            ]
        )

    def roundtrip(self):
        self.export()
        self.restore()
        return self.open(self.dst)

    def test_paused_rebind_no_new_attempt_until_explicit_resume(self):
        token = self.confirm()
        with self.b.transaction() as m:
            m["watch"] = {"host": "codex", "thread": SOURCE, "generation": 1, "path": str(self.src)}
        self.b.native_stop(
            SOURCE,
            1,
            {"source": "codex.Interrupt", "turn": "private-turn", "reason": "interrupted"},
        )
        x = self.roundtrip()
        snapshot = load(self.file)
        self.assertEqual(snapshot["format"], "business-checkpoint-05/1")
        self.assertNotIn("correction", snapshot)
        for secret in (
            SOURCE,
            TARGET,
            token,
            "private-turn",
            str(self.src),
            self.b.rt.state()["entry"],
        ):
            self.assertNotIn(secret, self.file.read_text("utf8"))
        self.assertTrue(self.b.blocked())
        self.assertTrue(x.blocked())
        self.assertEqual(x.status()["stop"]["reason"], "native_interrupt")
        self.assertEqual(x.rt.state()["pending"]["status"], "held")
        self.assertEqual(x.scope, self.b.scope)
        self.assertEqual(x.seed["definition05"], self.plan)
        self.assertNotEqual(x.rt.state()["entry"], self.b.rt.state()["entry"])
        self.assertIsNone(x.meta()["lease"])
        self.assertNotIn("watch", x.meta())
        self.assertEqual(x.notify(self.fail)["status"], "suppressed")
        with self.assertRaises(ValueError):
            x.handle("claim", {"event": self.event}, "antigravity", TARGET)
        y = self.open(self.dst)
        y.control("resume")
        self.assertFalse(y.blocked())
        with self.assertRaises(ValueError):
            y.handle("claim", {"event": self.event}, "codex", SOURCE)
        current = y.handle("claim", {"event": self.event}, "antigravity", TARGET)
        self.assertNotEqual(current["token"], token)
        self.assertEqual(y.meta()["claims"], 2)
        with self.assertRaises(ValueError):
            y.handle("confirm", {"event": self.event, "token": token}, "antigravity", TARGET)
        y.audit()

    def test_corrected_pause_rebind_preserves_work_but_not_submit_permission(self):
        lease, confirm = receive(self.b)
        original = count(confirm())
        self.b.control("correct", text="重新核对两项差异")
        revised = confirm()
        self.b.control("pause")
        x = self.roundtrip()
        snapshot = load(self.file)
        for secret in (lease, revised["submit_token"], "submit_token"):
            self.assertNotIn(secret, self.file.read_text("utf8"))
        self.assertEqual(snapshot["format"], "business-checkpoint-05/2")
        self.assertEqual(snapshot["correction"], self.b.meta()["correction"])
        self.assertTrue(x.blocked())
        x.control("resume")
        _, reconfirm = receive(x)
        resumed = reconfirm()
        self.assertEqual(resumed["instruction"], revised["instruction"])
        self.assertEqual(resumed["work"], revised["work"])
        fresh = resumed["submit_token"]
        self.assertNotEqual(fresh, revised["submit_token"])

        def submit(token, answer):
            args = dict(event=self.event, token=token, answer=answer)
            return x.handle("submit", args, "antigravity", TARGET)

        answer = count(resumed)
        with self.assertRaises(ValueError):
            submit(revised["submit_token"], answer)
        with self.assertRaises(ValueError):
            submit(fresh, original)
        self.assertEqual(submit(fresh, answer)["status"], "stored")
        self.assertEqual(submit(fresh, answer)["status"], "duplicate")
        x.audit()

    def test_invalid_correction_not_published_even_with_matching_file_digest(self):
        self.confirm()
        self.b.control("correct", text="复核差异")
        self.b.control("pause")
        self.export()
        data = load(self.file)
        for change in (
            {"format": "business-checkpoint-05/1"},
            {"instruction": "不同的指令"},
            {"correction": {**data["correction"], "submit_token": "forbidden"}},
            {"correction": {**data["correction"], "work_hash": digest("altered")}},
            {"obsolete_rows": []},
            {"obsolete_rows": ["not-a-digest"]},
            {"prior_attempts": [data["correction"]["attempt"]]},
        ):
            with self.subTest(change=change):
                altered = {**data, **change}
                self.file.write_text(json.dumps(altered), encoding="utf8")
                self.sha = digest(altered)
                with self.assertRaises(ValueError):
                    self.restore()
                self.assertFalse(broker.dbpath(self.dst, self.event).exists())
                self.assertFalse((self.dst / "stops05.sqlite3").exists())

    def test_submitted_requires_original_verification(self):
        old = self.submit()
        x = self.roundtrip()
        self.assertNotIn(old, self.file.read_text("utf8"))
        self.assertEqual(x.meta()["phase"], "submitted")
        self.assertEqual(x.meta()["answer"], self.b.meta()["answer"])
        self.assertIsNone(x.meta()["lease"])
        self.assertEqual(x.notify(self.fail)["status"], "suppressed")
        with self.assertRaises(ValueError):
            x.verify(TARGET, "no-fake-proof")
        with self.assertRaises(ValueError):
            x.handle("claim", {"event": self.event}, "antigravity", TARGET)
        with self.assertRaises(ValueError):
            self.restore()

    def test_rebound_mailbox_does_not_reuse_source_inbox(self):
        from pull05.dispatch import issue

        self.confirm()
        self.b.control("pause")
        x = self.roundtrip()
        self.assertEqual(
            issue(self.dst, self.event, local_outbox=True, remaining=90)["delivery"], "suppressed"
        )
        x.control("resume")
        with self.assertRaises(ValueError):
            issue(self.dst, self.event, local_outbox=True, remaining=90)
        plan.bind(self.dst, "antigravity", TARGET, self.dst)
        with self.assertRaises(ValueError):
            issue(self.dst, self.event, local_outbox=True, remaining=10)
        result = issue(self.dst, self.event, local_outbox=True, remaining=90)
        self.assertEqual(result["delivery"]["status"], "mailbox")
        self.assertNotEqual(result["ticket"], self.event)
        self.assertNotIn(SOURCE, result["message"])
        x.handle("claim", {"event": self.event}, "antigravity", TARGET)
        self.assertEqual(
            issue(self.dst, self.event, local_outbox=True, remaining=90)["delivery"], "suppressed"
        )

    def test_source_with_unresolved_scope_owner_cannot_be_split(self):
        self.b.control("pause")
        with self.b.transaction():
            self.b.sql.execute("INSERT INTO stops.owners VALUES(?,?,?)", (self.b.scope, "other", 1))
        with self.assertRaises(ValueError):
            self.export()
        self.assertFalse(self.file.exists())

    def legacy(self):
        self.event = broker.create(self.src, "codex", SOURCE, business="inventory")
        self.b = self.open(self.src)

    def test_other_live_legacy_work_cannot_be_omitted_from_export(self):
        self.legacy()
        self.submit()
        other = broker.create(self.src, "antigravity", TARGET, business="inventory")
        with closing(broker.Broker(self.src, other)) as second:
            second.handle("claim", {"event": other}, "antigravity", TARGET)
            with self.assertRaises(ValueError):
                self.export()
        self.assertFalse(self.file.exists())

    def test_legacy_review_fence_is_rebuilt_and_released_after_decision(self):
        self.legacy()
        self.submit()
        self.b.verify(SOURCE, "old-window")
        self.export()
        transfer.restore_snapshot(self.dst, self.file, self.sha, "antigravity", TARGET)
        x = self.open(self.dst)
        other = broker.create(self.dst, "codex", SOURCE, **plan.options(self.plan))
        with closing(broker.Broker(self.dst, other)) as second:
            with self.assertRaises(ValueError):
                second.handle("claim", {"event": other}, "codex", SOURCE)
            x.decide(x.rt.state()["entry"], "reject")
            self.assertTrue(second.handle("claim", {"event": other}, "codex", SOURCE)["token"])

    def test_conflicting_approval_in_scope_ledger_fails_closed(self):
        self.submit()
        self.b.verify(SOURCE, "old-window")
        self.b.decide(self.b.rt.state()["entry"], "approve")
        with self.b.transaction():
            self.b.sql.execute(
                "UPDATE stops.accepted SET candidate=? WHERE event=?",
                (digest("different result"), self.event),
            )
        with self.assertRaises(ValueError):
            self.export()
        self.assertFalse(self.file.exists())

    def test_paused_after_candidate_does_not_reassign(self):
        self.submit()
        self.b.control("pause")
        x = self.roundtrip()
        x.control("resume")
        self.assertEqual(x.meta()["phase"], "submitted")
        self.assertEqual(x.notify(self.fail)["status"], "suppressed")
        with self.assertRaises(ValueError):
            x.verify(TARGET, "still-no-proof")

    def test_review_requires_new_review_token(self):
        self.submit()
        self.b.verify(SOURCE, "private-turn")
        old = self.b.rt.state()["entry"]
        x = self.roundtrip()
        x.audit()
        self.assertEqual(x.meta()["phase"], "review")
        self.assertNotIn("private-turn", self.file.read_text("utf8"))
        self.assertNotIn(SOURCE, self.file.read_text("utf8"))
        self.assertNotIn(old, self.file.read_text("utf8"))
        self.assertNotIn("turn", x.meta())
        self.assertEqual(x.rt.state()["facts"]["evidence"]["channel"], "verified-transfer")
        with self.assertRaises(ValueError):
            x.decide(old, "approve")
        x.decide(x.rt.state()["entry"], "reject")
        self.assertEqual(x.rt.state()["stage"], "rejected")
        x.audit()

    def test_accepted_rebuilds_local_approval_fence_and_merged_refused(self):
        self.submit()
        self.b.verify(SOURCE, "private-turn")
        self.b.decide(self.b.rt.state()["entry"], "approve")
        x = self.roundtrip()
        self.assertEqual(x.rt.state()["stage"], "accepted")
        self.assertEqual(x.rt.state()["facts"]["reviewed_hash"], self.b.meta()["candidate"])
        with self.assertRaises(ValueError):
            x.decide(x.rt.state()["entry"], "reject")
        other = broker.create(self.dst, "codex", SOURCE, **plan.options(self.plan))
        with closing(broker.Broker(self.dst, other)) as another, self.assertRaises(ValueError):
            another.handle("claim", {"event": other}, "codex", SOURCE)
        ownership.merge(x, x.meta()["candidate"])
        with self.assertRaises(ValueError):
            transfer.export_snapshot(self.dst, self.event, self.root / "merged.json")

    def test_changed_target_or_mismatched_local_plan_is_not_published(self):
        self.b.control("pause")
        self.export()
        wrong = load(self.dst / "inventory.json")
        wrong["items"][0]["counted"] += 1
        (self.dst / "inventory.json").write_text(json.dumps(wrong), encoding="utf8")
        with self.assertRaises(ValueError):
            self.restore()
        self.assertFalse(broker.dbpath(self.dst, self.event).exists())
        copyfile(ASSETS / "inventory.json", self.dst / "inventory.json")
        plan.install(self.dst, {**self.plan, "version": 2}, expected=digest(self.plan))
        with self.assertRaises(ValueError):
            self.restore()
        self.assertFalse((self.dst / "stops05.sqlite3").exists())

    def test_inflight_blocked_and_secret_rejected(self):
        self.confirm()
        with self.assertRaises(ValueError):
            self.export()
        self.b.control("correct", text="private@example.invalid")
        self.b.control("pause")
        with self.assertRaises(ValueError):
            self.export()
        self.assertFalse(self.file.exists())

    def test_tamper_and_wrong_digest_refused(self):
        self.b.control("pause")
        self.export()
        changed = load(self.file)
        changed["claims"] = 2
        self.file.write_text(json.dumps(changed), encoding="utf8")
        with self.assertRaises(ValueError):
            self.restore()
        self.assertFalse(broker.dbpath(self.dst, self.event).exists())


class TranslationTransferTest(TestCase):
    def setUp(self):
        self.case = fixture.BrokerTest()
        self.case.setUp()
        self.addCleanup(self.case.doCleanups)
        self.target = self.case.home / "target"
        self.target.mkdir()

    def move(self):
        c = self.case
        file = c.home / "export.json"
        value = transfer.export_snapshot(c.home, c.event, file)
        raw = file.read_text("utf8")
        for secret in (SOURCE, "private-translation-turn", "Exemplum.", "离线演示文本。"):
            self.assertNotIn(secret, raw)
        transfer.restore_snapshot(self.target, file, value["digest"], "antigravity", TARGET)
        obj = broker.Broker(self.target, c.event)
        self.addCleanup(obj.close)
        return obj

    def test_translation_quotes_reconstructed_in_target(self):
        c = self.case
        c.call("submit", token=c.confirmed(), answer=c.answer)
        c.b.verify(SOURCE, "private-translation-turn")
        x = self.move()
        self.assertEqual(x.meta()["answer"], c.answer)
        x.audit()

    def move_legacy_correction(self, *, submitted):
        c = self.case
        c.confirmed()
        # Old orders retained the same attempt after a correction and reconfirmation.
        with c.b.transaction() as m:
            m["instruction"] = "保留尚未解决的疑点"
            c.b.log("correct", generation=m["generation"], instruction=m["instruction"])
            c.b.log("confirmed", ack=digest(c.ack))
            if submitted:
                c.b._submit(m, {"answer": c.answer})
        c.b.control("pause")
        source = c.b.meta()
        x = self.move()
        self.assertEqual(c.b.meta(), source)
        self.assertTrue(x.blocked())
        x.control("resume")
        return x

    def test_legacy_pending_correction_binds_before_the_delivery_log_is_left_behind(self):
        x = self.move_legacy_correction(submitted=False)
        _, confirm = receive(x)
        current = confirm()
        self.assertEqual(current["instruction"], "保留尚未解决的疑点")
        self.assertEqual(x.meta()["correction"]["revision"], 1)
        args = dict(event=self.case.event, token=current["submit_token"], answer=self.case.answer)
        with self.assertRaises(ValueError):
            x.handle("submit", args, "antigravity", TARGET)
        args["answer"] = {**self.case.answer, "attempt": current["correction"]["attempt"]}
        with self.assertRaisesRegex(ValueError, "旧稿"):
            x.handle("submit", args, "antigravity", TARGET)
        x.audit()

    def test_legacy_stored_correction_preserves_the_original_candidate(self):
        x = self.move_legacy_correction(submitted=True)
        self.assertEqual(x.meta()["phase"], "submitted")
        self.assertNotIn("correction", x.meta())
        self.assertEqual(x.meta()["answer"], self.case.answer)
        self.assertEqual(x.meta()["candidate"], digest(self.case.answer))
        x.audit()

    def test_corrected_translation_review_retains_revised_candidate_and_evidence(self):
        c = self.case
        token = c.confirmed()
        c.b.control("correct", text="保留原文疑点")
        current = c.call("confirm", token=token, ack=c.ack)
        revision = c.b.meta()["correction"]
        row = {**c.answer["rows"][0], "note": "原文只有一个示例，疑点保留至获得段落上下文后复核。"}
        answer = {**c.answer, "attempt": revision["attempt"], "rows": [row]}
        c.call("submit", token=current["submit_token"], answer=answer)
        c.b.verify(SOURCE, "private-translation-turn")
        x = self.move()
        self.assertNotIn(current["submit_token"], (c.home / "export.json").read_text("utf8"))
        self.assertEqual(x.meta()["answer"], answer)
        self.assertEqual(x.meta()["candidate"], digest(answer))
        self.assertEqual(x.rt.state()["facts"]["evidence"]["correction"], revision)
        x.decide(x.rt.state()["entry"], "approve")
        x.audit()

    def test_rebinding_keeps_old_translation_blocked_even_with_current_attempt(self):
        c = self.case
        token = c.confirmed()
        c.b.control("correct", text="具体说明缺少哪种语境")
        c.call("confirm", token=token, ack=c.ack)
        with self.assertRaises(ValueError):
            c.call("submit", token=token, answer=c.answer)
        c.b.control("pause")
        x = self.move()
        self.assertTrue(x.meta()["obsolete_rows"])
        self.assertEqual(x.meta()["obsolete_rows"], c.b.meta()["obsolete_rows"])
        self.assertNotIn(c.answer["rows"][0]["note"], (c.home / "export.json").read_text("utf8"))
        x.control("resume")
        _, confirm = receive(x)
        current = confirm()
        args = dict(event=c.event, token=current["submit_token"])
        replay = {**c.answer, "attempt": x.meta()["correction"]["attempt"]}
        with self.assertRaises(ValueError):
            x.handle("submit", dict(args, answer=replay), "antigravity", TARGET)
        note = "缺少前后命题之间的推理语境，无法确定译文是否准确。"
        revised = {**replay, "rows": [{**replay["rows"][0], "note": note}]}
        result = x.handle("submit", dict(args, answer=revised), "antigravity", TARGET)
        self.assertEqual(result["status"], "stored")
        x.audit()

    def test_review_only_survives_pause_and_rebind(self):
        c = self.case
        token = c.confirmed()
        with c.b.transaction() as m:
            m["watch"] = {"review_only": True}
        c.call("progress", token=token, line=1, latin="Exemplum.", chinese="离线演示文本。")
        c.b.control("pause")
        x = self.move()
        self.assertEqual(x.meta()["transfer05"]["progress"][0]["line"], 1)
        self.assertEqual(x.status()["events"].count("progress_imported"), 1)
        self.assertNotIn("review_progress", x.status()["events"])
        x.control("resume")
        args = {"event": c.event}
        token = x.handle("claim", args, "antigravity", TARGET)["token"]
        x.handle("confirm", dict(args, token=token, ack=c.ack), "antigravity", TARGET)
        with self.assertRaises(ValueError):
            x.handle("submit", dict(args, token=token, answer=c.answer), "antigravity", TARGET)
