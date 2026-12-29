"""Offline mechanics only. No location of a real book, host or queue is configured here."""

from unittest import TestCase
from unittest.mock import patch

from kernel03.graph import encode, load
from verification import book_queue05 as queue
from verification.replay_chapter05 import _inspect


class ChapterReplayTests(TestCase):
    def setUp(self):
        self.names = load(queue.SAMPLE / queue.VERSION / "files.json")
        self.inputs = {name: b"offline" for name in self.names}
        self.inputs[self.names[0]] = encode(
            dict(
                outline=[dict(id="resp-4", paragraphs=["前文"] * 83)],
                cursor={"section": "resp-4"},
                glossary={"test": "样例"},
            )
        ).encode()
        self.batch = [f'合成对照第{n}段<fn n="译注">离线</fn>' for n in range(84, 105)]

    def test_local_queue_reopens_and_stops_at_storage_without_approval(self):
        rows, proof = queue.replay(self.inputs, self.batch)
        self.assertEqual(rows, self.batch)
        self.assertEqual((proof["phase"], proof["stored"]), ("submitted", 1))
        self.assertEqual(proof["prior_open_questions"][0]["line"], 12)
        self.assertFalse(proof["native"] or proof["approved"] or proof["merged"])
        self.assertEqual(proof["attachment_bytes"], len(encode(rows).encode()))
        self.assertEqual(proof["input_bytes"], sum(map(len, self.inputs.values())))
        self.assertTrue(proof["pause_persisted"] and proof["stale_rejected"])
        self.assertEqual(proof["duplicate"], "duplicate")

    def test_source_leakage_paths_or_oversize_blocked_before_queue_creation(self):
        key = self.names[-1]
        with patch.object(queue, "_worker", side_effect=AssertionError("unexpected handoff")):
            for extra in (
                {"../other.md": b"text"},
                {key: b"x" * (2 * 1024 * 1024)},
                {key: self.batch[-1].encode()},
                {key: encode(self.batch).encode()},
            ):
                with self.assertRaises(ValueError):
                    queue.replay({**self.inputs, **extra}, self.batch)

    def test_compare_distinguishes_note_body_marker_and_format(self):
        copy = list(self.batch)
        copy[0] = copy[0].replace("离线", "修订")
        copy[1] = copy[1].replace("合成", "另一")
        copy[3] += '<m pdf="278" print="248"/>'
        copy[4] = "<i>合成</i>" + copy[4][2:]
        changes = _inspect(self.batch, copy)
        self.assertEqual([r["paragraph"] for r in changes if not r["exact"]], [84, 85, 87, 88])
        self.assertEqual([r["paragraph"] for r in changes if not r["notes_equal"]], [84])
        self.assertEqual([r["paragraph"] for r in changes if not r["body_equal"]], [85])
        self.assertFalse(changes[3]["marks_equal"])
        self.assertFalse(changes[4]["emphasis_count_equal"])
        with self.assertRaises(ValueError):
            _inspect(self.batch, copy[:-1])
