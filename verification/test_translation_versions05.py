"""Offline regression for two simultaneous translation versions and a single correction."""

from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from kernel03.graph import encode
from verification.test_project_translation05 import material, proposal
from verification.translation_versions05 import NEXT, exercise


class TranslationVersionTests(TestCase):
    def test_prompt_switch_and_one_time_correction(self):
        draft = proposal()
        revised = dict(draft, notes=["脚注编号 1 已核对"])
        with TemporaryDirectory(prefix="project05-") as tmp:
            report = exercise(
                Path(tmp),
                lambda order: order.definition(material(order.home)),
                encode(draft).encode(),
                private=False,
                revised=encode(revised).encode(),
            )
        self.assertEqual(
            {n: r["version"] for n, r in report["orders"].items()},
            dict(pending="1.0.0", active="1.0.0", new=NEXT, back="1.0.0"),
        )
        self.assertEqual(report["correction"]["corrected_submission"], "synthetic")
        self.assertEqual(report["unchanged_submission"]["events"].count("stored"), 1)
        self.assertEqual(report["final_default"], "1.0.0")
        self.assertEqual(report["paragraphs"], 2)
        actions = [row["action"] for row in report["history"]]
        self.assertEqual(actions.count("removed"), 1)
        self.assertEqual(actions.count("retained"), 2)
        self.assertEqual(actions.count("disabled"), 1)
