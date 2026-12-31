"""Route checks for the opt-in package, including a frozen predecessor and a lost proof."""

from contextlib import closing
from copy import deepcopy
from importlib import import_module
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase

from kernel03.graph import digest, encode, load
from verification import host_matrix05 as matrix
from verification import host_readback05
from verification.test_volume05 import changed

plugin = import_module("packages.project-translation.route_plugin")
source = import_module("packages.project-translation.volume_source")


class ItineraryTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory(prefix="project05-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        project, charter, self.route = matrix.inputs("forward", digest("fixture"))
        self.vol = SimpleNamespace(
            project=project,
            charter=charter,
            root=self.root,
            rows=source.units(project["source"], project["chapters"]),
            adapter=SimpleNamespace(source=source),
        )

    def inspect(self, plan):
        (self.root / "route.json").write_bytes(encode(plan).encode())
        return plugin.itinerary(self.vol)

    def test_no_implicit_fallback_or_rebinding(self):
        self.assertEqual(self.inspect(self.route), self.route)
        for i, change in (
            (0, dict(host="antigravity")),
            (0, dict(thread=matrix.sim.SOURCE)),
            (1, dict(batch="east.P1-1")),
            (1, dict(host="other")),
            (2, dict(thread=matrix.sim.SOURCE)),
            (2, dict(thread="same title")),
            (2, dict(token="old")),
        ):
            with self.subTest(n=i, field=change), self.assertRaises(ValueError):
                plan = deepcopy(self.route)
                plan["steps"][i].update(change)
                self.inspect(plan)

    def test_owner_version_coverage_and_session_collision(self):
        steps = self.route["steps"]
        for change in (
            dict(owner="foreign"),
            dict(version=True),
            dict(charter=digest("other")),
            dict(steps=steps[:2]),
            dict(steps=steps + steps[-1:]),
            dict(steps=[]),
            dict(steps=[steps[0]] + [dict(row, thread=steps[0]["thread"]) for row in steps[1:]]),
        ):
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.inspect(dict(self.route, **change))

    def test_unselected_no_skill_does_not_change_book_or_installation(self):
        build = import_module("packages.project-translation.route_draft")
        package = self.root / build.VERSION
        release = build.create(package)
        manifest = load(package / "manifest.json")
        self.assertEqual(
            (release, manifest["skills"], manifest["business"]), (digest(manifest), {}, plugin.NAME)
        )
        self.assertEqual(set(p.name for p in self.root.iterdir()), {build.VERSION})
        with self.assertRaises(ValueError):
            build.create(package)
        book = import_module("packages.project-translation.final_draft")
        self.assertEqual(book.create(self.root / book.VERSION), build.BOOK)


class LostEvidenceTests(TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = TemporaryDirectory(prefix="project05-")
        cls.addClassCleanup(tmp.cleanup)
        cls.trial = t = matrix.Trial(Path(tmp.name), "forward")
        t.accept(t.begin(1))
        cls.before = t.step("next", 2)
        cls.home = t.root / "batch-0001"
        cls.first = t.batches[0]

    def test_actual_prior_missing_load_or_confirmation_blocks_next(self):
        path = self.home / f"native05-{self.first['event']}.sqlite3"
        for kind in ("skill_loaded", "confirmed", "claimed"):
            with self.subTest(kind=kind), changed(path):
                with closing(sqlite3.connect(path)) as db, db:
                    self.assertEqual(
                        db.execute("DELETE FROM delivery WHERE kind=?", (kind,)).rowcount, 1
                    )
                reason = "唯一 Skill" if kind == "skill_loaded" else "交接确认"
                self.trial.reject(
                    "missing-" + kind, reason, "prepare", 2, target=self.before["target"]
                )
                self.assertFalse((self.trial.root / "batch-0002").exists())
        self.assertEqual(self.trial.step("next", 2), self.before)

    def test_original_transcript_permit_and_review_must_match(self):
        def read():
            return host_readback05.order(
                self.trial.root, "codex", self.first, self.trial.scheme["release"]
            )

        verified = read()
        inbox = self.home / "inbox05.sqlite3"
        with changed(inbox), self.assertRaisesRegex(ValueError, "收件占位"):
            with closing(sqlite3.connect(inbox)) as db, db:
                db.execute("UPDATE occupied SET thread=?", (matrix.sim.SOURCE,))
            read()
        log = self.home / "synthetic.jsonl"
        with changed(log), self.assertRaises(ValueError):
            log.write_bytes(log.read_bytes().splitlines(keepends=True)[0])
            read()
        permit = (
            self.trial.site.code / "extensions" / ".local05" / f"skill-{self.first['event']}.json"
        )
        with changed(permit), self.assertRaises(ValueError):
            permit.write_bytes(encode(dict(load(permit), thread=matrix.sim.SOURCE)).encode())
            read()
        self.assertEqual(verified, read())
