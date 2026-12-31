"""Adversarial serial reopens of isolated volumes only, with no active endpoints."""

from contextlib import closing, contextmanager
from importlib import import_module
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from kernel03.graph import digest, encode, load
from verification import volume05 as v


@contextmanager
def changed(path):
    """Restore the exact bytes of a closed synthetic fixture after a single negative case."""
    original = v.lab.ordinary(path).read_bytes()
    try:
        yield
    finally:
        path.write_bytes(original)


class VolumeChainTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = TemporaryDirectory(prefix="project05-")
        cls.addClassCleanup(tmp.cleanup)
        cls.test = v.VolumeLab(Path(tmp.name))
        cls.receipts = v.cycle(cls.test)
        cls.root = cls.test.root

    def test_complete_source_to_incremental_proofs(self):
        trace = self.receipts["batches"]
        self.assertEqual(
            [step["proposal"]["batch"] for step in trace], ["bank.P1-2", "bank.P3-3", "east.P1-2"]
        )
        source = [r for step in trace for r in step["proposal"]["selection"]]
        self.assertEqual([r["pages"] for r in source], [[4, 5], [5, 6], [6], [7], [7]])
        self.assertEqual(
            [r["text"] for r in source],
            [
                "The tide carries seeds to shore.",
                'Reeds bend in the wind.<fn n="1">An old chart calls this North Bank.</fn>',
                "At night the tide ebbs again.",
                "The tide returns from the east.",
                'A boat lands.<fn n="1">Its name is carved into a board.</fn>',
            ],
        )
        self.assertEqual([r["notes"] for r in source], [[], ["1"], [], [], ["1"]])
        self.assertEqual(len({r["anchor"] for r in source}), 5)
        for i, (step, stop) in enumerate(zip(trace, [2, 3, 5], strict=True), 1):
            home = self.root / f"batch-{i:04d}"
            ledger = load(home / "edition/ledger.json")["accepted_tasks"]
            self.assertEqual(set(ledger), {t["seal"]["receipt"] for t in trace[:i]})
            self.assertEqual(step["seal"]["event"], ledger[step["seal"]["receipt"]]["event"])
            cursor = load(home / "checkpoint.json")["cursor"]
            self.assertEqual(cursor["last"], source[stop - 1]["anchor"])
            self.assertEqual(cursor["next"], source[stop]["anchor"] if stop < 5 else "")
            self.assertEqual(step["counts"]["merged"], 1)
        self.assertFalse((self.root / "batch-0004").exists())
        self.assertFalse(self.receipts["end"]["project_complete"])
        self.assertEqual(self.test.step("next"), self.receipts["end"])

    def test_sealed_files_and_missing_approval_details_stop_replay(self):
        first = self.receipts["batches"][0]["seal"]["event"]
        home = self.root / "batch-0001"
        path = home / f"native05-{first}.sqlite3"
        for kind in ("formal_review", "decision", "product", "formal_delivery", "merged"):
            with self.subTest(kind=kind), changed(path):
                with closing(sqlite3.connect(path)) as db, db:
                    cursor = db.execute(
                        "DELETE FROM delivery WHERE seq="
                        "(SELECT min(seq) FROM delivery WHERE kind=?)",
                        (kind,),
                    )
                    self.assertEqual(cursor.rowcount, 1)
                self.test.step("next", denied=True)
        for name in (
            "edition/book.pdf",
            "edition/ledger.json",
            "edition/approval.json",
            "base/book.json",
            "context.json",
            "candidate-1.json",
        ):
            with self.subTest(name=name), changed(home / name):
                (home / name).unlink()
                self.test.step("next", denied=True)
        self.assertEqual(self.test.step("next"), self.receipts["end"])

    def test_frozen_seam_evidence_and_ancestor_required_on_reopen(self):
        receipt = self.receipts["batches"][2]["seal"]
        packet = dict(event=receipt["event"])
        path = self.root / "batch-0002.boundary.json"
        with changed(path):
            path.write_bytes(encode(dict(load(path), evidence="事后替换的章界意见")).encode())
            self.test.step("status", 3, denied=True, **packet)
            self.test.step("next", 3, denied=True)
        with changed(path):
            path.unlink()
            self.test.step("status", 3, denied=True, **packet)
        path = self.root / "batch-0001.accepted.json"
        with changed(path):
            path.unlink()
            self.test.step("status", 3, denied=True, **packet)
            self.assertEqual(self.test.step("next")["action"], "reconcile")

    def test_wrong_pin_and_replaced_source_cannot_reopen(self):
        path = self.root / "project.json"
        job = import_module("packages.project-translation.volume_chain")
        with changed(path):
            body = load(path)
            body["source"]["pages"].pop()
            path.write_bytes(encode(body).encode())
            with self.assertRaisesRegex(ValueError, "摘要"):
                job._project(self.root, self.test.project_pin, self.test.pin)


class VolumeLimitsTests(unittest.TestCase):
    def installation(self, **overrides):
        tmp = TemporaryDirectory(prefix="project05-")
        self.addCleanup(tmp.cleanup)
        return v.VolumeLab(
            Path(tmp.name), sample_factory=lambda pin: dict(v.sample(pin), **overrides)
        )

    def test_lost_event_and_missing_material_never_requeue(self):
        test = self.installation()
        key = test.step("next")["target"]
        test.step("prepare", target=key)
        home = test.root / "batch-0001"
        scheduler = home / "scheduler05.sqlite3"
        empty = scheduler.read_bytes()
        event = test.step("enqueue", target=key)
        with changed(scheduler):
            scheduler.write_bytes(empty)
            self.assertIn("丢失", test.step("enqueue", denied=True, target=key)["denied"])
            self.assertEqual(scheduler.read_bytes(), empty)
        with changed(home / "base/book.json"):
            (home / "base/book.json").unlink()
            test.step("prepare", denied=True, target=key)
            self.assertFalse((home / "base/book.json").exists())
        with changed(test.root / "batch-0001.ready.json"):
            (test.root / "batch-0001.ready.json").unlink()
            test.step("prepare", denied=True, target=key)
        test.step("pause")
        test.step("enqueue", denied=True, target=key)
        test.step("resume")
        self.assertEqual(event, test.step("enqueue", target=key))

    def test_authorization_end_does_not_expose_adjacent_page_content(self):
        test = self.installation(through=1)
        view, event = v.offer(test, 1)
        home = test.root / "batch-0001"
        self.assertEqual(view["proposal"]["last"], 1)
        self.assertNotIn("Reeds", (home / "context.json").read_text("utf8"))
        _, data = v.approve(test, 1, event, v.TEXTS[:1], [])
        test.step("deliver", event=event, data=data)
        test.step("seal", event=event, actor=v.ACTORS["compiler"])
        self.assertIn("超出授权", test.step("next", denied=True)["denied"])
        test.step("enqueue", denied=True, target=view["target"])
        self.assertFalse((test.root / "batch-0002").exists())

    def test_one_byte_short_or_missing_page_budget_cannot_stage(self):
        size = len(b"The tide carries seeds to shore.")
        for pages, limit in [(2, size - 1), (1, size)]:
            test = self.installation(limits=dict(units=2, pages=pages, bytes=limit))
            self.assertIn("完整原文单元超限", test.step("next", denied=True)["denied"])
            self.assertFalse((test.root / "batch-0001").exists())
        test = self.installation(limits=dict(units=2, pages=2, bytes=size))
        self.assertEqual(test.step("next")["proposal"]["last"], 1)

    def test_missing_term_and_unauthorized_actor_block_writes(self):
        test = self.installation()
        view, event = v.offer(test, 1)
        test.step("enqueue", denied=True, target=digest(view["proposal"]["selection"]))
        test.step("submit", event=event, paragraphs=["海水带来种子。", v.TEXTS[1]])
        compare = test.step("compare", event=event)
        self.assertIn("tide", " ".join(compare["preview"]["blockers"]))
        packet = dict(
            target=compare["target"],
            reviewer=v.ACTORS["reviewer"],
            verdict="pass",
            semantic="内容",
            terms="术语",
            omissions="核对",
            blockers=[],
        )
        test.step("review", event=event, data=packet, denied=True)
        test.step("seal", event=event, actor=v.ACTORS["writer"], denied=True)
        self.assertFalse((test.root / "batch-0001/edition").exists())

    def test_original_single_release_remains_pinned(self):
        test = self.installation()
        build = import_module("packages.project-translation.formal_draft")
        release = test.root / build.VERSION
        pin = build.create(release)
        volume = import_module("packages.project-translation.volume_draft")
        self.assertEqual(pin, volume.SINGLE)
        test.rules("install", "--source", str(release), "--expected", pin)
        test.rules(
            "select", "--business", build.NAME, "--version", build.VERSION, "--expected", pin
        )
        self.assertEqual(test.step("next")["action"], "batch")
        self.assertEqual(load(release / "workflow.json")["version"], 2)
        self.assertEqual(load(test.root / volume.VERSION / "workflow.json")["version"], 3)

    def test_revision_and_previous_evidence_rechecked_at_next_approval(self):
        test = self.installation()
        first, draft = v.offer(test, 1)
        test.step("submit", event=draft, paragraphs=["海水带来种子。", v.TEXTS[1]])
        view = test.step("compare", event=draft)
        opinion = dict(
            reviewer=v.ACTORS["reviewer"],
            target=view["target"],
            verdict="return",
            semantic="原句为潮汐携带种子。",
            terms="未采用指定译法。",
            omissions="核对第一段。",
            blockers=["须把海水修订为潮汐。"],
        )
        review = test.step("review", event=draft, data=opinion)
        test.step(
            "decide",
            event=draft,
            data=dict(v.intent(view, review, "approver"), decision="return"),
        )
        test.step("resume")
        event = test.step("enqueue", target=first["target"], previous=draft)["event"]
        self.assertNotEqual(event, draft)
        _, delivery = v.approve(test, 1, event, v.TEXTS[:2], [])
        test.step("deliver", event=event, data=delivery)
        test.step("seal", event=event, actor=v.ACTORS["compiler"])
        home = test.root / "batch-0001"
        target = test.step("next", 2)["target"]
        with changed(home / "base/book.json"):
            (home / "base/book.json").unlink()
            test.step("prepare", 2, target=target, denied=True)
            self.assertFalse((test.root / "batch-0002").exists())
        _, second = v.offer(test, 2)

        def missing_proof(current, vote):
            self.assertEqual(current, second)
            for path in (home / f"native05-{draft}.sqlite3", home / "edition/book.docx"):
                with self.subTest(path=path.name), changed(path):
                    path.unlink()
                    test.step("decide", 2, event=second, data=vote, denied=True)
            path = home / f"native05-{event}.sqlite3"
            with changed(path):
                with closing(sqlite3.connect(path)) as db, db:
                    row = db.execute(
                        "DELETE FROM delivery WHERE kind='product' AND "
                        "json_extract(detail,'$.role')='pdf'"
                    )
                    self.assertEqual(row.rowcount, 1)
                test.step("decide", 2, event=second, data=vote, denied=True)
            self.assertFalse((test.root / "batch-0002/edition").exists())

        _, packet = v.approve(test, 2, second, v.TEXTS[2:3], [], before_vote=missing_proof)
        test.step("deliver", 2, event=second, data=packet)
        test.step("seal", 2, event=second, actor=v.ACTORS["compiler"])
        self.assertEqual(test.step("next", 2)["action"], "boundary")
