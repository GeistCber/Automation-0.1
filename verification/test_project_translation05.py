"""Install the release in private copies. No original inputs, account, queue or desktop."""

from copy import deepcopy
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from kernel03.graph import encode, load
from verification.translation_lab05 import EXPECTED, NAME, ROOT, SOURCE, Lab, exclusive


def material(home):
    # A different work, section, segment count, page mapping and glossary.
    book = dict(
        source="fixture",
        outline=[dict(id="essay", paragraphs=["前一段。"])],
        cursor=dict(section="essay", pdf="7", printed="iv"),
        glossary={"example": "示例", "other": "其他"},
    )
    pages = [
        dict(pdf=7, printed="iv", wikitext="A\n1. note"),
        dict(pdf=8, printed="v", wikitext="B"),
    ]
    item = dict(title="ref/32", revisions=[dict(slots=dict(main=dict(content="C")))])
    inputs = {
        "brief": ("work.md", b"brief"),
        "book": ("book.json", encode(book).encode()),
        "source": ("pages.json", encode(dict(pages=pages)).encode()),
        "parallel": ("other.json", encode(dict(query=dict(pages=[item]))).encode()),
        "aux": ("notes.md", b"A\nB"),
    }
    names = load(ROOT / "config/translation/translation.json")["instructions"]
    for key in ("formal", "project", "handover", "supplement", "auxiliary_index"):
        inputs[key] = (names[key], key.encode() + b" \r\n")
    files = {}
    for key, (path, raw) in inputs.items():
        base = home if key == "brief" else home / "input"
        exclusive(base / path, raw)
        files[key] = dict(path=path, sha256=sha256(raw).hexdigest())
    return dict(
        profile="redacted-formal",
        root="input",
        section="essay",
        first=2,
        last=3,
        pages=[7, 8],
        parallel_pages=[32, 32],
        terms=["example"],
        issues=[dict(file="aux", line=2, note="编号待核")],
        files=files,
    )


def proposal():
    return dict(
        paragraphs=["示例<i>甲</i>。", '<m pdf="8" print="v"/>乙<fn n="1">注</fn>。'],
        issues=["aux 第2行编号待核"],
        notes=["注号已保留"],
    )


class TranslationPackageTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory(prefix="project05-")
        self.addCleanup(tmp.cleanup)
        self.lab = Lab(Path(tmp.name))
        self.task = material(self.lab.home)

    def start(self):
        definition = self.lab.definition(self.task)
        opened = self.lab.run("open", plan=definition)
        self.assertEqual(opened["pin"]["digest"], EXPECTED)
        self.event = opened["event"]
        self.reply = self.lab.run("receive", event=self.event)
        self.source = self.reply["source"]

    def attachment(self, doc):
        exclusive(self.lab.home / "candidate.json", encode(doc).encode())
        return self.lab.run("row", event=self.event)

    def submit(self, row):
        value = dict(attempt=self.source["attempt"], batch="essay.P2-3", rows=[row])
        return self.lab.run("submit", event=self.event, token=self.reply["token"], answer=value)

    def test_standalone_install_different_section_and_restart(self):
        self.assertEqual(
            load(SOURCE / "1.0.0/config.json")["sources"],
            load(ROOT / "config/translation/translation.json")["instructions"],
        )
        self.assertEqual(set(self.lab.rules("list")), {"edition", NAME})
        self.assertFalse((self.lab.code / "extensions/chapter-lab").exists())
        self.start()
        self.assertEqual(self.source["batch"]["id"], "essay.P2-3")
        self.assertEqual(self.source["glossary"], {"example": "示例"})
        self.assertEqual(self.source["markers"], [dict(pdf="8", print="v")])
        self.assertEqual(
            (self.lab.home / "reading/primary-1.txt").read_bytes(),
            b"PDF 7 AT iv\r\n1|A\r\n2|1. note\r\nPDF 8 AT v\r\n1|B\r\n",
        )
        row = self.attachment(proposal())
        self.assertEqual(len(row["segments"]), 2)
        self.assertIn("摘要", self.submit(dict(row, segments=row["segments"][::-1]))["rejected"])
        self.assertEqual(self.submit(row)["status"], "stored")
        self.assertEqual(self.submit(row)["status"], "duplicate")
        status = self.lab.run("readback", event=self.event)
        self.assertEqual((status["phase"], status["queue"]), ("submitted", "delivered"))
        self.assertEqual(status["events"].count("stored"), 1)
        self.assertTrue(status["offline_proof_rejected"])

    def test_changed_raw_line_endings_rejected_before_submission(self):
        self.start()
        row = self.attachment(proposal())
        path = self.lab.home / "input" / self.task["files"]["formal"]["path"]
        path.rename(self.lab.home / "prior")
        exclusive(path, b"formal \n")
        self.assertIn("材料字节已变", self.submit(row)["rejected"])

    def test_descriptor_change_after_authorization_rejected(self):
        plan = self.lab.definition(self.task)
        plan["scope"][0]["sha256"] = "0" * 64
        self.assertIn("批次说明与授权摘要不符", self.lab.run("open", plan=plan)["rejected"])

    def test_path_traversal_rejected_even_for_same_bytes(self):
        self.task["files"]["aux"]["path"] = "../input/notes.md"
        self.assertIn(
            "相对路径", self.lab.run("open", plan=self.lab.definition(self.task))["rejected"]
        )

    def test_missing_term_never_shortens_the_request(self):
        self.task["terms"].append("absent")
        self.assertIn(
            "术语缺失", self.lab.run("open", plan=self.lab.definition(self.task))["rejected"]
        )

    def test_excess_reading_material_is_rejected_without_truncation(self):
        raw = b"x" * (256 * 1024)
        exclusive(self.lab.home / "input/long.md", raw)
        self.task["files"]["aux"] = dict(path="long.md", sha256=sha256(raw).hexdigest())
        result = self.lab.run("open", plan=self.lab.definition(self.task))
        self.assertIn("完整阅读材料超限", result["rejected"])
        self.assertFalse((self.lab.home / "reading").exists())

    def test_noncontiguous_batch_rejected(self):
        self.task.update(first=3, last=4)
        self.assertIn("断点", self.lab.run("open", plan=self.lab.definition(self.task))["rejected"])

    def test_reject_bad_xml_wrong_page_missing_issue_and_oversize(self):
        self.start()
        correct = proposal()
        for i, (field, values, error) in enumerate(
            [
                ("paragraphs", ["甲"], "段数"),
                ("paragraphs", ["甲", "乙<i>"], "XML"),
                ("paragraphs", ["甲", "乙<fn>注</fn>"], "脚注"),
                ("paragraphs", ["甲", '<m pdf="8" print="6"/>乙'], "页标"),
                ("paragraphs", ["甲", "乙<cmd/>"], "未知段落标记"),
                ("issues", ["第12行编号待核"], "交接疑点"),
                ("issues", ["aux 第12行编号待核"], "交接疑点"),
                ("issues", ["other 第2行编号待核"], "交接疑点"),
                ("issues", ["aux 第2页编号待核"], "交接疑点"),
                ("notes", ["x" * 65536], "超限"),
            ]
        ):
            with self.subTest(case=i):
                bad = deepcopy(correct)
                bad[field] = values
                result = self.attachment(bad)
                (self.lab.home / "candidate.json").rename(self.lab.home / f"bad-{i}")
                self.assertIn(error, result["rejected"])

    def test_no_implicit_original_or_preloaded_answer(self):
        exclusive(self.lab.home / "candidate.json", encode(proposal()).encode())
        result = self.lab.run("open", plan=self.lab.definition(self.task))
        self.assertIn("建单前不可放入候选", result["rejected"])
