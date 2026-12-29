"""Use the real two-batch CLI fixture, with synthetic texts and an isolated path mirror."""

from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from jobs.edition import adapter, compare, inplace
from kernel03.graph import digest, load
from pull05.broker import Broker
from verification import edition_copy_fixture as fixture, test_edition_restart05 as restart


def _original_layout(home, client):
    checkpoint = fixture.write_copy(home, client)
    config = load(checkpoint)
    root = home / "哲学著作首版中译"
    for key, relative in (("source", compare.AT), ("D054", compare.AUX), ("book", inplace.BOOK)):
        origin = root / config["refs"][key]
        target = root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        if key == "book":
            book = load(origin)
            book["source"] = compare.AT.as_posix()
            book["outline"].insert(0, {"id": "earlier", "paragraphs": ["原有译文"]})
            book["outline"].append({"id": "later", "paragraphs": ["后续章节"]})
            content = json.dumps(book, ensure_ascii=False, indent=2).replace("\n", "\r\n")
            target.write_bytes(content.encode("utf-8-sig"))
        else:
            target.write_bytes(origin.read_bytes())
        config["refs"][key] = relative.as_posix()
        config["file_sha256"][key] = sha256(target.read_bytes()).hexdigest()
    fixture._write(checkpoint, config)
    return checkpoint


def _hashes(*roots):
    return {
        p: sha256(p.read_bytes()).hexdigest()
        for root in roots
        for p in root.rglob("*")
        if p.is_file()
    }


class InplaceTests(TestCase):
    def test_approved_receipts_replay_on_disposable_mirror_only(self):
        task = restart.EditionRestartTests()
        self.addCleanup(task.doCleanups)
        with patch.object(restart, "write_copy", _original_layout):
            task.setUp()
        home = task.home
        roots = (home / "哲学著作首版中译", home.parent / "reference")
        old = _hashes(*roots)
        task.first = task.schedule()
        child, parent = task.first_batch(interrupt=True)
        first = inplace.rehearse(home, task.first, parent["candidate"])
        self.assertEqual(first["copy_cursor"], {"last": 85, "next": 86})
        self.assertEqual(first["batches"][0]["receipt"], parent["receipt"])
        self.assertEqual(first["formal_write"], "blocked")
        task.second_batch(child, parent, interrupt=True)
        with closing(Broker(home, child)) as b:
            key = b.meta()["candidate"]
            merged = b.meta()["merged"]
            rows = b.sql.execute(
                "SELECT body FROM stops.copy_paragraphs ORDER BY paragraph"
            ).fetchall()
        approved = [json.loads(row[0])["translation"] for row in rows]
        self.assertEqual(approved[1], parent["last_paragraph"])
        self.assertIn(adapter.PAGE, approved[-1])
        with self.assertRaisesRegex(ValueError, "当前候选"):
            inplace.rehearse(home, child, parent["candidate"])
        with self.assertRaisesRegex(ValueError, "游标"):
            inplace.rehearse(home, task.first, parent["candidate"])

        args = ["--home", str(home), "--event", child, "--candidate", key]
        frozen = _hashes(home)
        real_replace = Path.replace
        captures = []

        def interrupted(source, target):
            self.assertTrue(target.as_posix().endswith("/" + inplace.TARGET.as_posix()))
            self.assertFalse(target.is_relative_to(home.parent))
            real_replace(source, target)
            captures.append(target.read_bytes())
            if len(captures) == 2:
                raise OSError("模拟第二批换文件后中断")

        with patch.object(Path, "replace", interrupted), self.assertRaisesRegex(OSError, "中断"):
            inplace.main(args)
        report = inplace.main(args)
        self.assertEqual(report, inplace.main(args))
        self.assertEqual(report["batches"][0], first["batches"][0])
        self.assertEqual(report["copy_cursor"], {"last": 87, "next": 88})
        self.assertEqual(report["batches"][1]["unresolved"], [87])
        self.assertEqual(report["batches"][1]["receipt"], merged)
        self.assertEqual(report["formal_write"], "blocked")
        source = home / inplace.TARGET
        raw = source.read_bytes()
        anchor = json.dumps(fixture.PREVIOUS, ensure_ascii=False).encode("utf-8")
        at = raw.index(anchor) + len(anchor)
        for n, (image, replay) in enumerate(zip(captures, (first, report), strict=True), 1):
            delta = b"".join(
                b",\r\n        " + json.dumps(s, ensure_ascii=False).encode("utf-8")
                for s in approved[: 2 * n]
            )
            self.assertEqual(image, raw[:at] + delta + raw[at:])
            self.assertEqual(replay["preview_sha256"], sha256(image).hexdigest())
            expected = load(source)["outline"][1]["paragraphs"] + approved[: 2 * n]
            self.assertEqual(replay["batches"][-1]["section_sha256"], digest(expected))
        self.assertEqual(_hashes(*roots), old)
        self.assertEqual(_hashes(home), frozen)
        with closing(Broker(home, child)) as b:
            self.assertEqual(b.status()["events"].count("merged"), 1)
            self.assertEqual(b.sql.execute("SELECT COUNT(*) FROM stops.results").fetchone(), (2,))
            b.sql.execute("UPDATE stops.copy_paragraphs SET body='{}' WHERE paragraph=85")
            b.sql.commit()
        with self.assertRaisesRegex(ValueError, "副本译段"):
            inplace.main(args)
        self.assertEqual(_hashes(*roots), old)

    def test_reject_ambiguous_layout_unapproved_paths_and_wrong_prefix(self):
        with self.assertRaisesRegex(ValueError, "临时实验副本"):
            inplace.rehearse(Path.cwd().anchor, "event", "candidate")
        item = {"id": "resp-4", "paragraphs": ["旧译"] * 83}
        with self.assertRaisesRegex(ValueError, "位置"):
            inplace._extend(json.dumps({"outline": [item]}).encode(), 85, ["新"])
        other = {**item, "id": "other"}
        raw = json.dumps({"outline": [other, item]}, indent=2).encode()
        with self.assertRaisesRegex(ValueError, "唯一定位"):
            inplace._extend(raw, 83, ["新"])
