"""Exercise the public entry points with temporary data and no installed packages."""

import json
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from textwrap import dedent
from unittest import TestCase

import automation05
from pull05.events import Inbox

ROOT = Path(__file__).resolve().parents[1]
HOST_SCRIPT = ROOT / "automation05.py"


class CommandLineTests(TestCase):
    def test_legacy_reservation_accepts_m_keyword(self):
        """Existing Python clients can still supply the binding as m=."""
        with TemporaryDirectory() as tmp, Inbox(":memory:") as box:
            event = box.put("inventory", "manual", {})
            binding = {"generation": 1, "event": event, "thread": "local-test"}
            self.assertTrue(automation05.reserve_thread(box=box, home=Path(tmp), m=binding))
            saved = box.db.execute("SELECT event FROM occupied WHERE thread=?", ("local-test",))
            self.assertEqual(saved.fetchone()[0], event)

    def invoke(self, *args: str, cwd: Path = ROOT, status: int = 0) -> str:
        """Capture the same UTF-8 streams that a registered host would read."""
        result = subprocess.run(
            [sys.executable, "-B", "-S", "-X", "utf8", *args],
            cwd=cwd,
            capture_output=True,
            encoding="utf-8",
            timeout=30,
        )
        self.assertEqual(result.returncode, status, result.stderr)
        if status:
            self.assertEqual(result.stdout, "")
            return result.stderr
        return result.stdout

    def test_default_matches_existing_script_from_another_directory(self):
        with TemporaryDirectory() as tmp:
            legacy = self.invoke(str(HOST_SCRIPT), cwd=Path(tmp))
            self.assertEqual(list(Path(tmp).iterdir()), [])

        current = self.invoke("-m", "automation")
        self.assertEqual(current, legacy)
        report = json.loads(current)
        self.assertTrue(report["重复事件合并"])
        self.assertTrue(report["重启后未重发"])
        self.assertEqual(report["延期前到期数"], 0)

    def test_primer_keeps_absolute_path_for_registered_hosts(self):
        with TemporaryDirectory() as tmp:
            home = Path(tmp).resolve()
            args = ("prime", "--home", str(home), "--host", "codex")
            output = self.invoke("-m", "automation", *args)
            self.assertEqual(output, self.invoke(str(HOST_SCRIPT), *args, cwd=home))
            self.assertIn(f'"{HOST_SCRIPT}" agent --home "{home}"', json.loads(output)["prompt"])
            self.assertEqual(list(home.iterdir()), [])

    def test_conflicting_delivery_modes_fail_before_creating_a_database(self):
        with TemporaryDirectory() as tmp:
            error = self.invoke(
                "-m",
                "automation",
                "wake",
                "--home",
                tmp,
                "--local-outbox",
                "--desktop-outbox",
                status=2,
            )
            self.assertIn("本机待领队列不能混用", error)
            self.assertEqual(list(Path(tmp).iterdir()), [])

    def test_exercise_does_not_import_legacy_entry_or_test_helpers(self):
        probe = dedent(
            """
            import sys
            sys.modules["automation05"] = None
            sys.modules["verification"] = None
            from automation.cli import run_cli
            run_cli()
            """
        )
        report = json.loads(self.invoke("-c", probe, "exercise"))
        self.assertEqual(report["delivery"], "mailbox")
        self.assertEqual(report["after_restart"], "paused")
        self.assertEqual(report["merge"], "merged")
        self.assertEqual(report["merge_replay"], "duplicate")
