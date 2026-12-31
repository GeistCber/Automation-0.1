"""Formal single-batch gates, real artifact reads and interruption recovery in private copies."""

from contextlib import closing
from importlib import import_module
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from unittest import TestCase

from jobs.edition.preview import preview
from kernel03.graph import encode, load
from verification.formal_batch05 import ACTORS, DRAFT, FIXED, LINES, FormalLab, intent, opinion
from verification.preview_project05 import inventory
from verification.translation_lab05 import EXPECTED, NAME, VERSION


class FormalTests(TestCase):
    def start(self, **options):
        tmp = TemporaryDirectory(prefix="project05-")
        self.addCleanup(tmp.cleanup)
        self.test = FormalLab(Path(tmp.name), **options)
        self.home = self.test.home
        self.run_step = self.test.run
        self.base = inventory(self.home / "base")
        self.addCleanup(self.assert_base_unchanged, self.home, self.base)

    def assert_base_unchanged(self, home, base):
        self.assertEqual(base, inventory(home / "base"))

    def denied(self, match, action, **params):
        result = self.run_step(action, denied=True, **params)
        self.assertRegex(result["denied"], match)

    def draft(self, text=FIXED, previous=None):
        self.event = self.run_step("queue", previous=previous)
        self.view = self.run_step("submit", event=self.event, paragraphs=text)
        return self.event

    def reviewed(self, choice="pass"):
        self.report = opinion(self.view, choice)
        self.vote = self.run_step("review", event=self.event, packet=self.report)
        self.approval = dict(
            intent(self.view, self.vote, "approver"),
            decision="approve" if choice == "pass" else choice,
        )
        self.write = intent(self.view, self.vote, "writer")

    def decide(self, choice="pass"):
        self.reviewed(choice)
        return self.run_step("decide", event=self.event, packet=self.approval)

    def merge(self):
        result = self.run_step("merge", event=self.event, packet=self.write)
        self.request = dict(actor=ACTORS["compiler"], receipt=result["receipt"])
        return result

    def test_return_revision_merge_interrupt_readback_and_no_successor(self):
        self.start()
        first = self.draft(DRAFT)
        self.assertEqual(self.view["preview"]["blockers"], ["§2 缺指定术语 current"])
        self.denied("阻断", "review", event=first, packet=opinion(self.view, "pass"))
        self.decide("return")
        original = self.approval
        self.denied("批准", "merge", event=first, packet=self.write)
        self.denied("暂停", "queue", previous=first)
        self.run_step("resume", event=first)
        self.denied("指定", "queue", previous="0" * 32)
        last = self.draft(previous=first)
        self.assertNotEqual(first, last)
        self.assertEqual(self.run_step("queue", previous=first), last)
        diff = self.view["preview"]
        self.assertEqual(diff["parent"], original["candidate"])
        self.assertEqual([row["changed"] for row in diff["rows"]], [True, False])
        self.assertEqual([row["before"] for row in diff["rows"]], DRAFT)
        self.assertEqual([row["after"] for row in diff["rows"]], FIXED)
        self.assertEqual(diff["blockers"], [])
        self.reviewed()
        self.denied("版本", "decide", event=last, packet=dict(original, decision="approve"))
        self.run_step("decide", event=last, packet=self.approval)
        saved = self.merge()
        self.assertEqual(saved, self.merge())
        self.assertEqual(saved["through"], 3)
        self.denied("未回读", "finish", event=last)
        work = self.home / "edition"
        before = inventory(work)
        self.run_step("interrupt", exit_code=73, event=last, packet=self.request)
        after = inventory(work)
        self.assertEqual(set(after) - set(before), {Path("book.docx")})
        paused = self.run_step("status", event=last)
        self.assertFalse(paused["batch_complete"])
        self.assertEqual(
            paused["missing"], ["pdf", "chapter_table", "compile_record", "handover", "checkpoint"]
        )
        snapshot = preview(self.home / "base", home=self.home)
        self.assertEqual(snapshot["issues"], [])
        self.assertEqual(snapshot["next_check"]["action"], "check_delivery")
        self.assertEqual(snapshot["orders"][1]["previous"], [first])
        self.denied("未回读", "finish", event=last)
        result = self.run_step("deliver", event=last, packet=self.request)
        self.assertEqual(result["completed_now"], paused["missing"])
        self.assertTrue(result["batch_complete"])
        self.assertFalse(result["project_complete"])
        files = inventory(work)
        self.assertEqual({k: files[k] for k in after}, after)
        replay = self.run_step("deliver", event=last, packet=self.request)
        self.assertEqual(replay["completed_now"], [])
        self.assertEqual(files, inventory(work))
        self.assertEqual(saved, self.merge())
        self.assertIsNone(self.run_step("finish", event=last))
        prior = self.run_step("counts", event=first)
        current = self.run_step("counts", event=last)
        for counts in (prior, current):
            self.assertEqual((counts["events"], counts["claims"], counts["stored"]), (2, 1, 1))
            self.assertIsNone(counts["child"])
        self.assertEqual((prior["merged"], prior["decision"]["outcome"]), (0, "stop"))
        self.assertEqual((current["merged"], current["results"], current["delivered"]), (1, 1, 1))
        self.assertEqual(current["decision"]["evidence"], saved["receipt"])
        book = load(work / "book.json")
        self.assertEqual(book["outline"][0]["paragraphs"][1:], FIXED)
        self.assertEqual(book["cursor"]["next"], LINES[-1])
        self.assertEqual(
            set(load(work / "ledger.json")["accepted_tasks"]), {"m1", saved["receipt"]}
        )
        self.assertEqual(load(work / "handover.json")["cursor"], book["cursor"])
        self.assertEqual(load(work / "approval.json")["candidate"], current["candidate"])
        self.assertEqual(load(self.home / "candidate-1.json")["paragraphs"], DRAFT)
        report = preview(self.home)
        self.assertEqual(report["status"], "observed")
        formal = report["tracks"]["formal"]
        self.assertEqual((formal["delivery_gap"], formal["delivered_through"]), ([], 3))
        for key in ("auxiliary", "deep_review"):
            self.assertEqual(report["tracks"][key], preview(self.home / "base")["tracks"][key])

    def test_missing_opinion_weak_review_wrong_approval_and_legacy_bypasses(self):
        self.start()
        event = self.draft()
        self.denied("审校", "direct", event=event)
        for changes in (
            dict(omissions=" "),
            dict(reviewer="model"),
            dict(semantic=""),
            dict(target="0" * 64),
            dict(terms=""),
            dict(blockers=["缺译"]),
        ):
            self.denied(
                "审校|阻断",
                "review",
                event=event,
                packet=dict(opinion(self.view, "pass"), **changes),
            )
        self.reviewed()
        self.assertEqual(self.run_step("review", event=event, packet=self.report), self.vote)
        self.denied("冲突", "review", event=event, packet=dict(self.report, terms="改动"))
        self.denied("角色", "direct", event=event)
        for k in ("candidate", "target", "base", "actor", "review"):
            self.denied("版本", "decide", event=event, packet=dict(self.approval, **{k: "a" * 64}))
        self.denied("批准", "merge", event=event, packet=self.write)
        self.assertEqual(self.run_step("counts", event=event)["phase"], "review")
        self.run_step("decide", event=event, packet=self.approval)
        self.denied("角色", "legacy_merge", event=event)
        self.denied("角色", "merge", event=event, packet=dict(self.write, actor="model"))
        self.denied("版本", "merge", event=event, packet=dict(self.write, candidate="a" * 64))
        self.assertEqual(self.run_step("counts", event=event)["results"], 0)
        self.assertFalse((self.home / "edition").exists())

    def test_returned_paragraphs_cannot_be_reissued_as_revision(self):
        self.start()
        first = self.draft(DRAFT)
        self.decide("return")
        self.run_step("resume", event=first)
        second = self.run_step("queue", previous=first)
        self.denied("换号", "submit", event=second, paragraphs=DRAFT)
        self.assertEqual(self.run_step("counts", event=second)["stored"], 0)

    def test_wrong_note_prevents_approval_and_rejection_is_final(self):
        self.start()
        event = self.draft([FIXED[0], FIXED[1].replace('n="1"', 'n="3"')])
        self.assertIn("注号", self.view["preview"]["blockers"][0])
        self.denied("阻断", "review", event=event, packet=opinion(self.view, "pass"))
        self.decide("reject")
        self.run_step("resume", event=event)
        self.denied("驳回", "queue", previous=event)
        self.denied("批准", "merge", event=event, packet=self.write)

    def test_changed_base_source_and_candidate_never_write(self):
        self.start()
        event = self.draft()
        self.decide()
        for file in ("input/book.json", "input/pages.json", "candidate-1.json"):
            path = self.home / file
            old = path.read_bytes()
            path.write_bytes(old + b" ")
            self.denied("材料|候选", "merge", event=event, packet=self.write)
            path.write_bytes(old)
            self.assertEqual(self.run_step("counts", event=event)["results"], 0)
        self.assertFalse((self.home / "edition").exists())

    def test_committed_merge_before_any_book_file_reuses_same_receipt(self):
        self.start()
        event = self.draft()
        self.decide()
        self.run_step("after_commit", event=event, exit_code=74, packet=self.write)
        self.assertFalse((self.home / "edition").exists())
        before = self.run_step("status", event=event)
        self.assertTrue(before["merged"])
        self.assertEqual(before["next_check"], "verify_manuscript_files")
        self.assertFalse(before["batch_complete"])
        self.denied(
            "恢复合入文件",
            "deliver",
            event=event,
            packet=dict(actor=ACTORS["compiler"], receipt=before["receipt"]),
        )
        self.assertEqual(self.merge()["receipt"], before["receipt"])
        self.assertEqual(self.run_step("counts", event=event)["merged"], 1)
        self.run_step("deliver", event=event, packet=self.request)
        self.assertEqual(self.run_step("counts", event=event)["results"], 1)

    def test_prior_return_record_rechecked_before_revision_approval(self):
        self.start()
        first = self.draft(DRAFT)
        self.decide("return")
        self.run_step("resume", event=first)
        last = self.draft(previous=first)
        self.reviewed()
        with closing(sqlite3.connect(self.home / f"native05-{first}.sqlite3")) as db, db:
            db.execute("DELETE FROM delivery WHERE kind='formal_review'")
        self.denied("退修", "decide", event=last, packet=self.approval)
        counts = self.run_step("counts", event=last)
        self.assertEqual((counts["phase"], counts["results"]), ("review", 0))

    def test_unprintable_candidate_blocks_before_frozen_decision(self):
        self.start()
        event = self.draft([FIXED[0] + "\U00020000", FIXED[1]])
        self.assertIn("校样不支持此字符", self.view["preview"]["blockers"])
        self.denied("阻断", "review", event=event, packet=opinion(self.view, "pass"))
        self.assertFalse((self.home / "edition").exists())

    def test_interrupted_reopen_rejects_unknown_files_and_bad_receipts(self):
        self.start()
        event = self.draft()
        self.decide()
        self.merge()
        self.run_step("interrupt", event=event, packet=self.request, exit_code=73)
        outputs = self.home / "edition"
        for name in ("book.json", "approval.json", "ledger.json", "book.docx"):
            path = outputs / name
            data = path.read_bytes()
            path.write_bytes(data + b"x")
            self.denied("变化|摘要", "deliver", event=event, packet=self.request)
            self.assertFalse((outputs / "book.pdf").exists())
            path.write_bytes(data)
        (outputs / "book.pdf").write_bytes(b"unknown")
        self.denied("冲突", "deliver", event=event, packet=self.request)
        self.assertEqual((outputs / "book.pdf").read_bytes(), b"unknown")
        with closing(sqlite3.connect(self.home / f"native05-{event}.sqlite3")) as db, db:
            db.execute("DELETE FROM delivery WHERE kind='product'")
        self.denied("回执", "deliver", event=event, packet=self.request)
        self.assertEqual(self.run_step("counts", event=event)["merged"], 1)

    def test_paused_or_unauthorized_cannot_compile(self):
        self.start()
        event = self.draft()
        self.decide()
        self.run_step("pause", event=event)
        self.denied("暂停", "merge", event=event, packet=self.write)
        self.run_step("resume", event=event)
        self.merge()
        for changes in (dict(actor="model"), dict(receipt="0" * 64)):
            self.denied("交付人", "deliver", event=event, packet=dict(self.request, **changes))
        self.run_step("pause", event=event)
        self.denied("暂停", "deliver", event=event, packet=self.request)
        self.assertFalse((self.home / "edition/book.docx").exists())
        self.run_step("resume", event=event)
        self.run_step("deliver", event=event, packet=self.request)
        (self.home / "edition/handover.json").write_bytes(b"tampered")
        self.denied("摘要", "finish", event=event)
        self.denied("摘要", "deliver", event=event, packet=self.request)

    def test_target_hard_link_is_never_followed(self):
        self.start()
        event = self.draft()
        self.decide()
        self.merge()
        target = self.test.root / "other.docx"
        target.write_bytes(b"unrelated")
        (self.home / "edition/book.docx").hardlink_to(target)
        self.denied("链接", "deliver", event=event, packet=self.request)
        self.assertEqual(target.read_bytes(), b"unrelated")
        self.assertEqual(self.run_step("counts", event=event)["delivered"], 0)

    def test_baseline_delivery_gap_prevents_queue(self):
        self.start(compiled=0)
        self.denied("交付", "queue")
        self.assertFalse(any(self.home.glob("native05-*.sqlite3")))

    def test_wrong_release_rejected_before_dispatch(self):
        self.start()
        self.test.plan["scope"][0]["release"] = "f" * 64
        self.denied("选择正式包", "queue")
        self.assertFalse(any(self.home.glob("native05-*.sqlite3")))

    def test_exact_request_and_one_byte_overrun(self):
        self.start()
        self.draft()
        size = self.view["sizes"]["request"]
        self.start(budget=size)
        self.draft()
        self.assertEqual(self.view["sizes"]["request"], size)
        self.start(budget=size - 1)
        event = self.run_step("queue")
        self.denied("材料预算超限", "submit", event=event, paragraphs=FIXED)
        self.assertFalse((self.home / "candidate-1.json").exists())

    def test_original_intake_keeps_its_protocol_when_formal_selected(self):
        from verification.test_project_translation05 import proposal
        from verification.translation_lab05 import Lab, exclusive

        self.start()
        old = self.test
        plan = load(
            Path(__file__).resolve().parents[1] / "packages/project-translation/definition.json"
        )
        spec = old.plan["scope"][0]
        plan["scope"] = [dict(batch=spec["batch"], sha256=spec["sha256"])]
        opened = Lab.run(old, "open", plan=plan)
        self.assertEqual(opened["pin"]["digest"], EXPECTED)
        event = opened["event"]
        reply = Lab.run(old, "receive", event=event)
        doc = dict(proposal(), paragraphs=FIXED)
        exclusive(self.home / "candidate.json", encode(doc).encode())
        row = Lab.run(old, "row", event=event)
        answer = dict(attempt=reply["source"]["attempt"], batch=spec["batch"], rows=[row])
        Lab.run(old, "submit", event=event, answer=answer, token=reply["token"])
        self.denied("新正式单批", "status", event=event)
        self.assertTrue(Lab.run(old, "readback", event=event)["offline_proof_rejected"])
        self.assertEqual(
            old.rules("select", "--business", NAME, "--version", VERSION, "--expected", EXPECTED)[
                "digest"
            ],
            EXPECTED,
        )


class TemplateTests(TestCase):
    def test_font_descriptor_and_real_paragraphs_required(self):
        template = import_module("packages.project-translation.formal_template")
        book = dict(outline=[dict(id="essay", paragraphs=FIXED)])
        pdf = template.render("pdf", book)
        template.verify("pdf", pdf, book)
        with self.assertRaisesRegex(ValueError, "PDF"):
            template.verify("pdf", pdf.replace(b"/FontDescriptor", b"/NotADescriptor"), book)
        wrong = dict(outline=[dict(id="essay", paragraphs=DRAFT)])
        for role in ("docx", "pdf"):
            with self.assertRaises(ValueError):
                template.verify(role, template.render(role, book), wrong)
