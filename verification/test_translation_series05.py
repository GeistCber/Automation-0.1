"""Isolation, version and evidence boundaries for opt-in same-session scheduling."""

from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from kernel03.graph import encode, load
from verification import translation_lab05 as lab
from verification.translation_series05 import Series, candidate, exercise


class SameSessionTests(TestCase):
    def installation(self):
        temp = TemporaryDirectory(prefix="project05-")
        self.addCleanup(temp.cleanup)
        return Path(temp.name)

    def test_three_batches_restart_each_host_separately(self):
        for host in ("codex", "antigravity"):
            with self.subTest(host=host):
                result = exercise(self.installation(), host)
                self.assertTrue(result["simulated"])
                self.assertEqual(len({r["receipt"] for r in result["batches"]}), 3)
                self.assertEqual(len({r["prefix"] for r in result["batches"]}), 3)

    def test_contract_must_be_explicit_in_both_plan_and_release(self):
        series = Series(self.installation())
        original = series.plan
        self.assertEqual(series.run("check"), original)
        for change in (
            dict(same_session=True),
            dict(same_session=lab.EXPECTED),
            dict(native=False),
            dict(allowed_hosts=["codex", "antigravity"]),
            dict(events=["manual"]),
            dict(sequence=original["sequence"][:1]),
            dict(scope=original["sequence"][1]["scope"]),
            dict(sequence=original["sequence"][::2]),
            dict(sequence=original["sequence"] * 2),
        ):
            with self.subTest(change=list(change)):
                series.plan = dict(original, **change)
                self.assertIn("rejected", series.run("check"))
        series.plan = deepcopy(original)
        series.plan["sequence"][1]["host"] = "antigravity"
        self.assertIn("未获授权", series.run("check")["rejected"])
        series.plan = dict(original)
        del series.plan["same_session"]
        self.assertIn("业务契约", series.run("check")["rejected"])
        series.plan = load(lab.ROOT / "extensions/business05/edition-plan.json")
        series.plan["sequence"][1]["host"] = series.plan["sequence"][0]["host"]
        self.assertIn("独立接续者", series.run("check")["rejected"])

    def test_rejection_stops_chain_without_merge_or_successor(self):
        series = Series(self.installation())
        event = series.run("queue")
        self.assertIn("candidate", series.run("submit", event=event))
        self.assertEqual(series.run("reject", event=event), "closed")
        row = series.run("row", event=event)
        self.assertEqual((row["hold"], row["decision"]["outcome"]), ("stop", "stop"))
        self.assertIsNone(row["child"])
        trace = series.run("trace", event=event)
        self.assertEqual(len(trace), 1)
        self.assertNotIn("receipt", trace[0])

    def test_immediate_parent_and_route_are_mandatory(self):
        series = Series(self.installation())
        first = series.run("queue")
        series.run("submit", event=first)
        series.run("approve", event=first)
        child = series.run("finish", event=first)
        row = series.run("row", event=child)
        payload = row["payload"]
        for name, value in (
            ("stage", 2),
            ("stage", True),
            ("stage", -1),
            ("receipt", "0" * 64),
            ("routes", [payload["thread"]]),
            ("thread", "other"),
            ("instruction", "更改后继指令"),
            ("package05", dict(payload["package05"], digest=lab.EXPECTED)),
        ):
            with self.subTest(name=name, value=value):
                series.run("tamper", event=child, changes={name: value})
                self.assertIn("rejected", series.run("prepare", event=child))
                series.run("tamper", event=child, changes={name: payload[name]})
        self.assertIsInstance(series.run("prepare", event=child), str)
        series.run("ambiguous", event=child)
        self.assertIn("唯一", series.run("prepare", event=child)["rejected"])
        self.assertFalse((series.home / f"native05-{child}.sqlite3").exists())

    def test_earlier_paragraphs_cannot_be_replaced_between_batches(self):
        series = Series(self.installation())
        event = series.run("queue")
        for _ in range(2):
            self.assertIn("candidate", series.run("submit", event=event))
            self.assertIsInstance(series.run("approve", event=event), str)
            event = series.run("finish", event=event)
        self.assertIsInstance(series.run("prepare", event=event), str)
        path = series.home / "batches/essay.P2-3/candidate.json"
        saved = path.rename(series.root / "original")
        lab.exclusive(path, encode(candidate(2)).encode())
        self.assertIn("合入成果不符", series.run("prepare", event=event)["rejected"])
        path.rename(series.root / "altered")
        saved.rename(path)
        self.assertIsInstance(series.run("prepare", event=event), str)
        self.assertEqual(series.run("row", event=event)["state"], "pending")

    def test_recheck_after_submission_and_recover_exact_release(self):
        series = Series(self.installation())
        first = series.run("queue")
        series.rollback()
        self.assertIn("已锁定扩展", series.run("migrate", event=first)["rejected"])
        folder = series.code / "extensions" / lab.NAME / "1.2.0"
        folder.rename(series.root / "missing")
        self.assertIn("candidate", series.run("submit", event=first))
        self.assertTrue(folder.is_dir())
        series.run("approve", event=first)
        child = series.run("finish", event=first)
        self.assertIn("candidate", series.run("submit", event=child))
        series.run("tamper", event=child, changes={"instruction": "伪造追加要求"})
        self.assertIn("前序决定", series.run("approve", event=child)["rejected"])
        self.assertIsNone(series.run("row", event=child)["child"])
        series.run("tamper", event=child, changes={"instruction": ""})
        self.assertIsInstance(series.run("approve", event=child), str)
