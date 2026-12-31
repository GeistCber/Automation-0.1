"""Boundary checks for the isolated volume reader and whole-unit budget."""

from copy import deepcopy
from importlib import import_module
from unittest import TestCase

reader = import_module("packages.project-translation.volume_source")


def part(section, number, text, end=True):
    return dict(section=section, number=number, text=text, end=end)


CHAPTERS = [dict(id="a", title="Upstream"), dict(id="b", title="Downstream")]
PAGES = [
    dict(pdf=7, printed="iv", parts=[part("a", 1, "The ", False)]),
    dict(pdf=8, printed="v", parts=[part("a", 1, 'current.<fn n="', False)]),
    dict(pdf=9, printed="vi", parts=[part("a", 1, '1">River ', False)]),
    dict(
        pdf=10,
        printed="1",
        parts=[
            part("a", 1, "flow.</fn>"),
            part("a", 2, 'Résumé.<fn n="2">Summary.</fn>'),
            part("b", 1, 'The current.<fn n="1">River flow.</fn>'),
        ],
    ),
]
LIMITS = dict(units=8, pages=4, bytes=1000)


class VolumeSourceTests(TestCase):
    def setUp(self):
        self.rows = reader.units(dict(pages=deepcopy(PAGES)), CHAPTERS)

    def test_split_sentence_attribute_and_note_with_shared_boundary_page(self):
        first, second, third = self.rows
        self.assertEqual(first["text"], 'The current.<fn n="1">River flow.</fn>')
        self.assertEqual(first["pages"], [7, 8, 9, 10])
        self.assertEqual(second["pages"], [10])
        self.assertEqual([r["notes"] for r in self.rows], [["1"], ["2"], ["1"]])
        self.assertEqual(first["text"], third["text"])
        self.assertNotEqual(first["anchor"], third["anchor"])
        pages = deepcopy(PAGES)
        pages[0]["printed"] = "iv-b"
        changed = reader.units(dict(pages=pages), CHAPTERS)
        self.assertNotEqual(first["anchor"], changed[0]["anchor"])
        self.assertEqual(self.rows[1:], changed[1:])
        pages = deepcopy(PAGES)
        pages[0]["parts"][0]["text"] = "The c"
        pages[1]["parts"][0]["text"] = 'urrent.<fn n="'
        moved = reader.units(dict(pages=pages), CHAPTERS)[0]
        self.assertEqual(first["text"], moved["text"])
        self.assertNotEqual(first["anchor"], moved["anchor"])

    def test_missing_page_incomplete_unit_and_chapter_order(self):
        for pages in ([], PAGES[1:2], PAGES[:-1], PAGES[::2], PAGES[::-1], PAGES + PAGES):
            with self.subTest(pages=pages), self.assertRaises(ValueError):
                reader.units(dict(pages=pages), CHAPTERS)
        extra = dict(id="c", title="Elsewhere")
        for chapters in ([], CHAPTERS[::-1], CHAPTERS + CHAPTERS, CHAPTERS + [extra]):
            with self.subTest(chapters=chapters), self.assertRaises(ValueError):
                reader.units(dict(pages=PAGES), chapters)

    def test_wrong_type_gap_or_wrong_join(self):
        for updates in (
            dict(section="b"),
            dict(number=2),
            dict(number=True),
            dict(text=" "),
            dict(text="two\nlines"),
            dict(end=0),
            dict(unexpected=True),
        ):
            pages = deepcopy(PAGES)
            pages[1]["parts"][0].update(updates)
            with self.subTest(updates=updates), self.assertRaises(ValueError):
                reader.units(dict(pages=pages), CHAPTERS)
        for updates in (dict(parts=[]), dict(pdf=True), dict(printed=""), dict(pdf=9)):
            pages = deepcopy(PAGES)
            pages[1].update(updates)
            with self.subTest(updates=updates), self.assertRaises(ValueError):
                reader.units(dict(pages=pages), CHAPTERS)

    def test_invalid_notes_and_unknown_markup(self):
        for bad in (
            'X<fn n="1">repeat</fn>',
            'X<fn n="3">jump</fn>',
            'X<fn n="2"> </fn>',
            'X<fn n="2">unterminated',
            'X<fn n="2"><fn n="3">nested</fn></fn>',
            '<fn n="2">missing body</fn>',
            "X<!-- hidden -->",
            "X<ref>other</ref>",
        ):
            pages = deepcopy(PAGES)
            pages[-1]["parts"][1]["text"] = bad
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                reader.units(dict(pages=pages), CHAPTERS)

    def test_authorization_and_chapter_transition(self):
        take = reader.select
        self.assertEqual(take(self.rows, 0, 3, LIMITS), self.rows[:2])
        self.assertEqual(take(self.rows, 0, 3, dict(LIMITS, units=1)), self.rows[:1])
        self.assertEqual(take(self.rows, 0, 1, LIMITS), self.rows[:1])
        self.assertEqual(take(self.rows, 1, 3, LIMITS), self.rows[1:2])
        self.assertEqual(take(self.rows, 2, 3, LIMITS), self.rows[2:])
        self.assertEqual(take(self.rows, 3, 3, LIMITS), [])
        for pair in ((-1, 3), (True, 2), (0, True), (0, 4), (2, 1), (1, 1), (0, 0)):
            with self.subTest(bounds=pair), self.assertRaisesRegex(ValueError, "授权"):
                take(self.rows, *pair, LIMITS)
        for bad in (None, {}, dict(LIMITS, pages=0), dict(LIMITS, units=True)):
            with self.subTest(limits=bad), self.assertRaisesRegex(ValueError, "预算"):
                take(self.rows, 0, 3, bad)

    def test_page_and_lf_joined_utf8_exact_budget(self):
        before = deepcopy(self.rows)
        one = len(self.rows[0]["text"].encode())
        both = len("\n".join(r["text"] for r in self.rows[:2]).encode())
        for size, count in ((one, 1), (both - 1, 1), (both, 2)):
            with self.subTest(size=size):
                chosen = reader.select(self.rows, 0, 3, dict(LIMITS, bytes=size))
                self.assertEqual(chosen, self.rows[:count])
        for limits in (dict(LIMITS, pages=3), dict(LIMITS, bytes=one - 1)):
            with self.subTest(limits=limits), self.assertRaisesRegex(ValueError, "超限"):
                reader.select(self.rows, 0, 3, limits)
        self.assertEqual(before, self.rows)
