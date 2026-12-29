"""An isolated §83 work copy and separate §104 comparison ledger for CLI tests."""

import hashlib
import json
from pathlib import Path
import shutil

from jobs.edition import compare
from kernel03.graph import digest
from verification.test_edition05 import source_pages


ROOT = Path(__file__).resolve().parents[1]
GLOSSARY = {
    "meditatio": "沉思",
    "objectiones / responsiones": "异议与答辩",
    "ratio (rationes)": "理由",
    "fides / gratia": "信仰与恩典",
    "perceptio / percipere": "领会",
    "clare & distincte": "清楚且分明",
    "assensio (assensionem cohibere)": "暂缓同意",
    "voluntas / affectus / judicium": "意志、情感、判断",
    "usus vitae / contemplatio veritatis": "生活实践与真理观照",
}
CURSOR = {"section": "resp-4", "last": "§83", "next": "§84 合成标题"}
PREVIOUS = "第八十三段末句，临时副本的前文。"


def _write(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")


def write_copy(home: Path, client: Path) -> Path:
    """Only the packaged config root changes. Both CLIs import the same production code."""
    copy = home / "哲学著作首版中译"
    refs = {"book": "book.json", "source": "at.json", "D054": "D054.md"}
    paragraphs = [f"合成段落{n}" for n in range(1, 83)] + [PREVIOUS]
    book = {
        "source": refs["source"],
        "outline": [{"id": "resp-4", "paragraphs": paragraphs}],
        "glossary": {**GLOSSARY, "extra": "无关术语不得进入提示词"},
        "cursor": CURSOR,
    }
    _write(copy / refs["book"], book)
    p, q = source_pages()
    pages = [
        {"pdf": 277, "printed": "247", "wikitext": "\n".join(p)},
        {"pdf": 278, "printed": "248", "wikitext": "\n".join(q)},
    ]
    _write(copy / refs["source"], {"pages": pages})
    aux = "\n".join(f"辅助第{i}行文字" for i in range(1, 14))
    (copy / refs["D054"]).write_text(aux, encoding="utf-8")
    _write_reference(home.parent / "reference", book, pages, aux)

    checkpoint = client / "config" / "translation" / "checkpoint.json"
    hashes = {k: hashlib.sha256((copy / name).read_bytes()).hexdigest() for k, name in refs.items()}
    formal = {"cursor_sha256": digest(CURSOR), "next_heading": CURSOR["next"]}
    _write(checkpoint, {"refs": refs, "file_sha256": hashes, "domain": {"formal": formal}})
    for name in ("automation05.py", "config/__init__.py"):
        shutil.copyfile(ROOT / name, client / name)
    return checkpoint


def _write_reference(ref, book, pages, aux):
    paragraphs = book["outline"][0]["paragraphs"] + [f"对照段落{n}" for n in range(84, 105)]
    paragraphs[86] = '<i>左<m pdf="278" print="248"/>右</i>'
    ledger = {
        str(n): {"section_id": "resp-4", "result_section_sha256": digest(paragraphs[:n])}
        for n in (42, 83, 104)
    }
    outline = [{"id": "resp-4", "paragraphs": paragraphs}]
    _write(ref / compare.BOOK / "book.json", {**book, "outline": outline})
    _write(ref / compare.BOOK / "book-合并台账.json", {"accepted_tasks": ledger})
    _write(ref / compare.AT, {"pages": pages})
    revision = {"slots": {"main": {"content": "sample numero 5"}}}
    page = {"title": "fixture/135", "revisions": [revision]}
    _write(ref / compare.BLAEU, {"query": {"pages": [page]}})
    (ref / compare.AUX).parent.mkdir(parents=True, exist_ok=True)
    (ref / compare.AUX).write_text(aux, encoding="utf-8")
