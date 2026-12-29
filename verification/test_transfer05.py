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
