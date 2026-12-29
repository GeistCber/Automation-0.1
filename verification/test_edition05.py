"""Synthetic source fixtures only. Never read a user's library or dispatch a model."""

from contextlib import closing
from copy import deepcopy
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from jobs.edition.adapter import Edition, PAGE, _batch, _lines, _pages, _pairs
from jobs.translation import Translation
from kernel03.graph import encode, load
from kernel03.runtime import Runtime


RULES_DIGEST = "b7da950516ab2b571f04a1eed63fa6229368f15fc69c71c520cdbe76f903b1c9"


def source_pages():
    p = [""] * 42
    for pos in (6, 8, 12, 14, 19, 24, 29, 32, 34):
        p[pos - 1] = f"locus-{pos} lemma-{pos}"
    for i, word in (
        (14, "Itaque, quôd ea"),
        (19, "Et hsec unica"),
        (24, "Neque dici débet"),
        (29, "Et quamvis ignis"),
    ):
        p[i - 1] = word + " " + p[i - 1]
    for n in (36, 37, 38, 40, 42):
        p[n - 1] = f"apparatus-277-{n}"
    q = ["excluded-header", "", "locus-3", *([""] * 8), "locus-12", "", "Supereft facramentum"]
    q.extend([""] * (39 - len(q)))
    for n in (32, 34, 36, 38):
        q[n - 1] = f"apparatus-278-{n}"
    q[38] = "excluded-unrelated-note"
    return p, q


def material():
    p, q = source_pages()
    lines = [
        (1, '"pdf": 277,'),
        (2, '"wikitext": ' + json.dumps("\n".join(p))),
        (3, '"pdf": 278,'),
        (4, '"wikitext": ' + json.dumps("\n".join(q))),
    ]
    rows = _pages(lines)
    pairs = _pairs(rows, {i: f"辅助第{i}行文字" for i in range(6, 13)})
    book = {
        "cursor": {"section": "resp-4"},
        "glossary": {"sample": "示例"},
        "paragraph83": "原断点",
    }
    history = dict(
        instance="test-archive",
        revision=26,
        last_stop={"reason": "manual_hold"},
        review=dict(batch_id="old-quote", executor="old-reader", effect_id="q1"),
        issues=[{"line": 12, "note": "编号待核"}],
    )
    return book, rows, pairs, history


def synthetic_answer(source):
    # Exercise structural checks, without suggesting an answer to the live work order.
    body = "这是结构检查使用的合成文本" * 9
    paragraphs = {
        84: '<i>合成标题</i><fn n="译注">译注示例</fn>',
        85: body,
        86: body + '<fn n="译注">译注<i>示例</i></fn>',
        87: "<i>开头" + PAGE + "跨页</i>" + body + '<fn n="译注">译注<i>证据</i></fn>',
    }
    rows = [
        dict(
            paragraph=r["paragraph"],
            latin=r["latin"][:7],
            translation=paragraphs[r["paragraph"]],
            note="这里仅有结构测试所需的占位文字",
            issue="条号待核" if r["paragraph"] == 87 else "",
        )
        for r in source["rows"]
    ]
    return dict(attempt=source["attempt"], batch=source["batch"]["id"], rows=rows)


class EditionTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name).resolve()
        self.adapter = Edition()
        self.plan = {
            "sequence": [
                {"host": "codex", "scope": [84, 85]},
                {"host": "antigravity", "scope": [86, 87]},
            ]
        }
        self.parent = dict(
            event="a" * 32,
            host="codex",
            batch=_batch(0)["id"],
            candidate="c" * 64,
            receipt="f" * 64,
            last_paragraph="上次合入独立副本的末段" * 4,
        )
        self.data = material()
        fixture = patch("jobs.edition.adapter._read", return_value=self.data)
        fixture.start()
        self.addCleanup(fixture.stop)

    def seed(self, second=False):
        return self.adapter.seed_for(self.home, self.plan, self.parent if second else None)

    def test_both_batches_keep_the_reviewed_instructions_and_complete_source(self):
        """Check exact UTF-8 wording separately from the changing attempt and book content."""
        graph = load(self.adapter.flow_path)
        for index in (0, 1):
            with self.subTest(batch=index):
                seed = self.seed(bool(index))
                source = seed["fixed"]["source"]
                with closing(Runtime(self.home / f"batch-{index}.sqlite3", create=True)) as rt:
                    rt.initialize(self.adapter.bind(seed, graph), graph)
                    rt.control("resume")
                    state = self.adapter.prepare(rt)
                prompt = state["facts"]["request"]["prompt"]
                rules, body = prompt.split("\n", 1)
                self.assertEqual(hashlib.sha256(rules.encode("utf-8")).hexdigest(), RULES_DIGEST)
                self.assertEqual(body, encode({**source, "batch": source["batch"]["id"]}))
                material = json.loads(body)
                self.assertEqual(
                    [row["paragraph"] for row in material["rows"]],
                    [[84, 85], [86, 87]][index],
                )
                previous = self.parent["last_paragraph"] if index else self.data[0]["paragraph83"]
                self.assertEqual(material["previous"], previous)
                self.assertEqual(material["glossary"], self.data[0]["glossary"])
                self.assertEqual(material["cursor"], self.data[0]["cursor"])

    def test_handoff_instructions_preserve_review_and_translation_modes(self):
        """Review queued tasks before accepting intentional changes to these messages."""
        expected = {
            Edition: "44561518c45e20ac89b3e8b26ec1755b9560d9c7b026f8486f7779fdb2999746",
            Translation: "bd614ea945574dea123b8b68a4e8df703736a881c6ebacb3597af83eb183f87c",
        }
        for adapter, digest in expected.items():
            with self.subTest(business=adapter.name):
                messages = [
                    adapter.claim_status,
                    adapter.claim_next,
                    adapter.confirm_status,
                    adapter.confirm_next(False),
                    adapter.confirm_next(True),
                    adapter.progress_next,
                ]
                actual = hashlib.sha256(encode(messages).encode("utf-8")).hexdigest()
                self.assertEqual(actual, digest)

    def test_sliced_input_and_cross_page_boundary(self):
        first, second = self.seed(), self.seed(True)
        self.assertEqual(self.adapter.authorized_scope(first), [84, 85])
        self.assertEqual(self.adapter.authorized_scope(second), [86, 87])
        self.assertNotEqual(self.adapter.scope(first), self.adapter.scope(second))
        src = second["fixed"]["source"]
        self.assertEqual([p["line"] for p in src["pairs"]], list(range(8, 13)))
        self.assertEqual(src["rows"][1]["latin"], "locus-34 lemma-34 locus-3 locus-12")
        self.assertNotIn("excluded", encode(src))
        self.assertNotIn("apparatus", src["rows"][0]["latin"])
        self.assertNotIn("apparatus-277-40", encode(src))
        self.assertEqual([r["line"] for r in src["rows"][1]["apparatus"]], [32, 34, 36, 38])
        self.assertNotIn("apparatus", first["fixed"]["source"]["rows"][1])
        self.assertEqual(src["previous"], self.parent["last_paragraph"])
        self.assertEqual(src["glossary"], self.data[0]["glossary"])
        self.assertEqual(first["fixed"]["source"]["previous"], "原断点")
        self.assertEqual(second["issues"], self.data[-1]["issues"])

    def test_earlier_quote_receipt_and_first_edition_receipt_are_distinct(self):
        first = self.seed()["fixed"]["handoff"]
        second = self.seed(True)["fixed"]["handoff"]
        self.assertEqual(first["expected"]["last_batch"], "old-quote")
        self.assertEqual(second["expected"]["last_effect"], self.parent["receipt"])
        self.assertEqual(second["expected"]["previous_executor"], "codex")
        self.adapter.check_ack(second, second["expected"])
        with self.assertRaises(ValueError):
            self.adapter.check_ack(second, first["expected"])
        with self.assertRaises(ValueError):
            self.adapter.check_ack(second, {**second["expected"], "revision": True})

    def test_reject_wrong_host_scope_and_malformed_stage_link(self):
        for obj in (
            {"host": "antigravity"},
            {"batch": "wrong"},
            {"receipt": "invalid"},
            {"last_paragraph": "<b>invalid</b>"},
            {"candidate": None},
        ):
            with self.subTest(obj=obj), self.assertRaises(ValueError):
                self.adapter.seed_for(self.home, self.plan, {**self.parent, **obj})
        for bad in ([85, 84], [84, 84], [84, 85, 86], [86, 88], [84.0, 85]):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.adapter.check_scope(bad)
        self.plan["sequence"][1]["host"] = "codex"
        with self.assertRaises(ValueError):
            self.seed(True)

    def test_fingerprint_changed_material_and_wrong_ack_do_not_pass(self):
        path = self.home / "material"
        path.write_bytes(b"first\nlast\n")
        frozen = {
            "refs": {"sample": "material"},
            "file_sha256": {"sample": hashlib.sha256(path.read_bytes()).hexdigest()},
        }
        self.assertEqual(list(_lines(self.home, frozen, "sample")), [(1, "first"), (2, "last")])
        path.write_bytes(b"first\nchanged\n")
        with self.assertRaises(ValueError):
            list(_lines(self.home, frozen, "sample"))
        seed = deepcopy(self.seed())
        self.data[0]["glossary"]["sample"] = "变更"
        with self.assertRaises(ValueError):
            self.adapter.check(self.home, seed)

    def test_progress_confirms_auxiliary_pair_only(self):
        seed = self.seed(True)
        src = seed["fixed"]["source"]
        pair = src["pairs"][0]
        record = self.adapter.progress(src, pair)
        info = self.adapter.resume_info(seed, [record, record])
        self.assertEqual(info["matched"], [{"line": 8, "pairs": 1}])
        self.assertEqual(info["paragraphs"], [86, 87])
        for change in ({"line": 6}, {"chinese": "伪造的辅助引文"}, {"latin": "wrong excerpt"}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.adapter.progress(src, {**pair, **change})

    def test_title_note_and_marker_inside_emphasis_are_valid(self):
        for second in (False, True):
            seed = self.seed(second)
            src = seed["fixed"]["source"]
            answer = synthetic_answer(src)
            self.adapter.validate(self.adapter.check(self.home, seed), src, answer)
            proof = self.adapter.proof(src, answer)
            self.assertEqual(proof["verification"], "structure_and_quotes_only")
            self.assertEqual(proof["unresolved"], [87] if second else [])

    def test_wrong_marker_location_unknown_xml_and_missing_number_issue(self):
        src = self.seed(True)["fixed"]["source"]
        original = synthetic_answer(src)
        xml = original["rows"][1]["translation"]
        bare = xml.replace(PAGE, "")
        for value in (
            bare,
            PAGE + bare,
            bare + PAGE,
            xml + PAGE,
            xml.replace("278", "279"),
            bare + '<fn n="译注">译注' + PAGE + "</fn>",
            xml + "<script/>",
            xml + "<i>",
            xml + "<!---->",
            xml + "<br style='none'/>",
            xml + "<?unused?>",
            "<i>示例" + PAGE + "结束</i>" + '<fn n="译注">译注' + "字" * 100 + "</fn>",
        ):
            answer = deepcopy(original)
            answer["rows"][1]["translation"] = value
            with self.subTest(value=value[:40]), self.assertRaises(ValueError):
                self.adapter.validate(src, src, answer)
        for issue in ("", "无", "编号已经确认", "术语待查"):
            answer = deepcopy(original)
            answer["rows"][1]["issue"] = issue
            with self.subTest(issue=issue), self.assertRaises(ValueError):
                self.adapter.validate(src, src, answer)

    def test_reject_reorder_wrong_attempt_and_quote_only(self):
        source = self.seed()["fixed"]["source"]
        answer = synthetic_answer(source)
        for change in (
            {"attempt": "bad"},
            {"batch": "bad"},
            {"rows": []},
            {"rows": answer["rows"][::-1]},
            {"extra": "unexpected"},
        ):
            with self.subTest(change=list(change)), self.assertRaises(ValueError):
                self.adapter.validate(source, source, {**answer, **change})
        for change in (
            {"paragraph": 84.0},
            {"translation": "无标签的小标题"},
            {"note": "是"},
            {"latin": "invented"},
            {"translation": "<i>小标题</i>" + PAGE},
        ):
            variant = deepcopy(answer)
            variant["rows"][0].update(change)
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.adapter.validate(source, source, variant)

    def test_flow_stops_for_human_without_marking_semantics_as_verified(self):
        seed = self.seed(True)
        src = seed["fixed"]["source"]
        graph = load(self.adapter.flow_path)
        with closing(Runtime(self.home / "flow.sqlite3", create=True)) as rt:
            rt.initialize(self.adapter.bind(seed, graph), graph)
            rt.control("resume")
            state = self.adapter.prepare(rt)
            self.assertEqual(state["pending"]["action"], "edition.translate")
            payload = json.loads(state["facts"]["request"]["prompt"].splitlines()[-1])
            self.assertEqual(payload["previous"], self.parent["last_paragraph"])
            self.assertNotIn("translation", payload["rows"][0])
            answer = synthetic_answer(src)
            rt.step(lambda *_: {"answer": answer, "evidence": {"test": True}})
            self.adapter.validate(self.adapter.check(self.home, seed), src, answer)
            state = rt.step(lambda *_: {"proof": self.adapter.proof(src, answer)})
            self.assertEqual(state["pending"]["action"], "human.review")
            self.assertNotIn("decision", state["facts"])
            rt.audit()
