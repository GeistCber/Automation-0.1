"""Ensure the review jobs work without the verification tools on the import path."""

import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from textwrap import dedent
from unittest import TestCase

ROOT = Path(__file__).resolve().parents[1]


class EditionIsolationTests(TestCase):
    def run_isolated(self, *args: str) -> str:
        """Start outside the checkout without PYTHONPATH, site packages or a live project."""
        with TemporaryDirectory() as cwd:
            result = subprocess.run(
                [sys.executable, "-I", "-S", "-B", "-X", "utf8", *args],
                cwd=cwd,
                capture_output=True,
                encoding="utf-8",
                timeout=20,
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def test_business_jobs_do_not_require_verification_modules(self):
        # Block the package inside a fresh interpreter to catch both eager and lazy imports.
        probe = dedent(
            """
            import sys
            from pathlib import Path
            from types import SimpleNamespace

            sys.path.insert(0, sys.argv[1])
            sys.modules["verification"] = None
            from jobs.descartes import BASE, Review
            from jobs.edition.memory import compare_candidate
            from kernel03.graph import digest

            assert BASE == Path(sys.argv[1])
            review = Review(None)
            review.pairs = {}
            assert review.request({"id": "sample", "lines": [], "AT_VII": "", "PA": ""}, "test")

            # Reach the reference reader with no actual reference files or credentials.
            answer = {"rows": [{"paragraph": 84}, {"paragraph": 85}]}
            candidate = {"answer": answer, "candidate": digest(answer)}
            try:
                compare_candidate(SimpleNamespace(home=Path.cwd() / "work"), candidate)
            except ValueError as error:
                assert "对照材料" in str(error), str(error)
            else:
                raise AssertionError("missing reference accepted")
            """
        )
        self.run_isolated("-c", probe, str(ROOT))

    def test_preview_and_comparison_still_run_as_scripts(self):
        scripts = ROOT / "verification"
        preview = self.run_isolated(str(scripts / "preview.py"), "--cases")
        self.assertIn("模拟阶段顺序核对通过", preview)
        self.assertIn("未连接项目", preview)
        help_text = self.run_isolated(str(scripts / "compare_d05405.py"), "--help")
        self.assertIn("--baseline-only", help_text)
        self.assertIn("--event", help_text)
