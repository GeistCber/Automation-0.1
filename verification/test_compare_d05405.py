"""Synthetic references only. No access to any user's book, account or session."""

import hashlib
import json
from pathlib import Path
import sqlite3
from contextlib import closing
from tempfile import TemporaryDirectory
from unittest import TestCase

from kernel03.graph import digest
from verification import compare_d05405 as check


class ComparisonTest(TestCase):
    def write(self, name, data):
        path = self.ref / name
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.ref = self.home / "comparison"
        self.pars = ["示例段落" + str(n) for n in range(1, 105)]
        self.marker = '<m pdf="278" print="248"/>'
        self.pars[83:87] = [
            "<i>试验标题</i>",
            "示例术语与另一词",
            '内容甲<fn n="译注">译注：测试文本</fn>内容乙',
            "<i>左" + self.marker + '右</i><fn n="译注">译注：1685 核正 <i>5</i></fn>',
        ]
        self.book = {
            "outline": [
                {"id": "unrelated", "paragraphs": ["无关文本"]},
                {"id": "resp-4", "paragraphs": self.pars},
                {"id": "ignored", "paragraphs": ["其余文本"]},
            ],
            "glossary": {"meditatio": "示例术语（仅作测试）", "other": "无关文本"},
        }
        self.write(check.BOOK / "book.json", self.book)
        entries = {
            str(n): {"section_id": "resp-4", "result_section_sha256": digest(self.pars[:n])}
            for n in (42, 83, 104)
        }
        entries["old"] = {
            "section_id": "resp-4",
            "result_section_sha256": digest(["past revision"]),
        }
        self.write(check.BOOK / "book-合并台账.json", {"accepted_tasks": entries})
        lines = ["" for _ in range(34)]
        for i, txt in (
            (6, "sample heading"),
            (8, "argument sentence"),
            (14, "a   b   c"),
            (32, "test end"),
            (34, "left"),
        ):
            lines[i - 1] = txt
        self.at = {
            "pages": [
                {"pdf": 277, "printed": "247", "wikitext": "\n".join(lines)},
                {"pdf": 278, "printed": "248", "wikitext": "\n\nright numéro ^" + "\nignored" * 11},
            ]
        }
        self.write(check.AT, self.at)
        self.write(
            check.BLAEU,
            {
                "query": {
                    "pages": [
                        {
                            "title": "fixture/135",
                            "revisions": [{"slots": {"main": {"content": "sample numero 5"}}}],
                        }
                    ]
                }
            },
        )
        (self.ref / check.AUX).parent.mkdir(exist_ok=True, parents=True)
        (self.ref / check.AUX).write_text("sample\n" * 13, encoding="utf-8")
        self.rows = [
            dict(
                paragraph=n,
                latin=quote,
                translation=self.pars[n - 1],
                note="测试校记",
                issue="编号未定" if n == 87 else "",
            )
            for n, quote in zip(range(84, 88), ("heading", "sentence", "a b c test", "left right"))
        ]

    def test_baseline_keeps_prose_private_and_checks_frozen_prefixes(self):
        report = check.main(["--reference", str(self.ref), "--baseline-only"])
        self.assertTrue(report["baseline"]["ledger_matches"])
        self.assertEqual(report["baseline"]["reference_hash"], digest(self.pars[83:87]))
        serialized = json.dumps(report, ensure_ascii=False)
        for raw in ("试验标题", "示例术语", "left right", "无关文本", "numero 5", "fixture/135"):
            self.assertNotIn(raw, serialized)
        self.pars[80] = "有人工改动"
        self.write(check.BOOK / "book.json", self.book)
        data = check.baseline(self.ref)["baseline"]
        self.assertFalse(data["ledger_matches"])
        self.assertEqual([p["matched"] for p in data["ledger_prefixes"]], [True, False, False])

    def test_two_batches_and_full_range_agree_on_boundaries(self):
        a = check.compare(self.ref, self.rows[:2])
        b = check.compare(self.ref, self.rows[2:])
        all_rows = check.compare(self.ref, self.rows)
        self.assertEqual(all_rows["rows"], a["rows"] + b["rows"])
        self.assertEqual((a["next"]["paragraph"], b["next"]["paragraph"]), (86, 88))
        self.assertEqual(all_rows["summary"]["latin_matches"], 4)
        self.assertEqual(all_rows["summary"]["exact"], 4)
        self.assertTrue(all_rows["summary"]["marker_order"])
        last = b["rows"][1]
        self.assertTrue(last["issue"]["candidate_flags_number"])
        self.assertTrue(last["issue"]["ocr_unclear"])
        self.assertTrue(last["issue"]["blaeu_number_5"])
        self.assertTrue(last["issue"]["formal_correction"])
        self.assertTrue(last["markers"]["reference"][0]["italic"])
        self.assertEqual(last["footnote_counts"], [1, 1])
        self.assertNotIn("测试校记", json.dumps(all_rows, ensure_ascii=False))

    def test_distinguishes_layout_text_terms_issues_and_quote_evidence(self):
        self.rows[1]["translation"] = "无关文本"
        self.rows[2].update(latin="wrong quote", translation="内容甲内容乙")
        self.rows[3].update(issue="", translation="左" + self.marker + "右")
        report = check.compare(self.ref, self.rows)
        _, second, third, last = report["rows"]
        self.assertEqual(second["terms"]["reference_only"], ["示例术语"])
        self.assertEqual(second["terms"]["candidate_only"], [])
        self.assertFalse(third["exact"] or third["notes_equal"] or third["latin_match"])
        self.assertTrue(third["body_exact"])
        self.assertTrue(last["markers"]["same_order"])
        self.assertFalse(last["markers"]["same_positions"])
        self.assertFalse(last["issue"]["candidate_flags_number"])
        self.rows[3]["translation"] = "左" + self.marker.replace("278", "279") + "右"
        self.assertFalse(check.compare(self.ref, self.rows)["summary"]["marker_order"])

    def test_rejects_unknown_range_or_unsupported_markup(self):
        for subset in (self.rows[1:3], self.rows[::-1], self.rows[:1] * 2):
            with self.assertRaises(ValueError):
                check.compare(self.ref, subset)
        for xml in (
            "<b>内容</b>",
            '<fn n="译注">内容' + self.marker + "</fn>",
            "<i>未闭合",
            "<?xml?>",
        ):
            with self.subTest(xml=xml), self.assertRaises(ValueError):
                check.compare(self.ref, [{**self.rows[0], "translation": xml}, self.rows[1]])

    def test_cli_reads_only_matching_stored_candidate(self):
        event = "a" * 32
        db = self.home / ("native05-" + event + ".sqlite3")
        args = ["--reference", str(self.ref), "--home", str(self.home), "--event", event]
        answer = {"rows": self.rows[:2], "batch": "test", "attempt": "test"}
        binding = {"event": event, "candidate": digest(answer), "answer": answer}
        with closing(sqlite3.connect(db)) as con, con:
            con.execute("CREATE TABLE binding(one INTEGER PRIMARY KEY,body TEXT)")
            con.execute("INSERT INTO binding VALUES(1,?)", (json.dumps(binding),))
        before = hashlib.sha256(db.read_bytes()).hexdigest()
        self.assertEqual(check.main(args)["candidate"], digest(answer))
        self.assertEqual(hashlib.sha256(db.read_bytes()).hexdigest(), before)
        for invalid in ({**binding, "event": "b" * 32}, {**binding, "candidate": "0" * 64}):
            with closing(sqlite3.connect(db)) as con, con:
                con.execute("UPDATE binding SET body=?", (json.dumps(invalid),))
            with self.assertRaises(ValueError):
                check.main(args)
