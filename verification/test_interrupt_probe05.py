"""Offline command-entry tests. A synthetic rollout, registry and runtime share a scratch root."""

import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase, skipUnless
from unittest.mock import Mock, patch

from pull05 import interrupt_probe as probe
from verification import test_broker05 as fixtures


class ProbeTest(TestCase):
    def prepare(self, slot="fresh"):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.project = self.root / "项目工作区"
        self.project.mkdir()
        self.slot = slot
        self.home = self.root / slot
        self.home.mkdir()
        # Reuse the synthetic business data without inheriting the parent test suite.
        self.lab = fixtures.BrokerTest()
        self.addCleanup(self.lab.doCleanups)
        folder = SimpleNamespace(name=self.home, cleanup=lambda: None)
        with patch.object(fixtures, "TemporaryDirectory", return_value=folder):
            self.lab.setUp()
        self.event = self.lab.event
        self.b = self.lab.b
        self.env = {"CODEX_HOME": str(self.home), "TMP": str(self.root), "TEMP": str(self.root)}
        self.payload = {
            "hook_event_name": "Interrupt",
            "session_id": fixtures.THREAD,
            "turn_id": "t1",
            "cwd": str(self.project),
            "last_assistant_message": "private-synthetic-message-do-not-log",
        }

    def bind(self, **overrides):
        args = dict(
            slot=self.slot,
            project=self.project,
            thread=fixtures.THREAD,
            event=self.event,
            generation=1,
        )
        with patch("os.environ", self.env):
            probe.bind(self.root, **{**args, **overrides})

    def dispatch(self, slot="fresh"):
        self.prepare(slot)
        notify = self.b.notify

        def bind_before_delivery(send):
            self.bind()
            return notify(send)

        with patch.object(self.b, "notify", side_effect=bind_before_delivery):
            self.lab.codex_fixture("dual" if slot == "dual" else "hook", review_only=True)

    def listen(self, *, home=None, **changes):
        log = self.root / "entry.jsonl"
        offset = log.stat().st_size if log.exists() else 0
        env = {**self.env, "CODEX_HOME": str(home or self.home)}
        cmd = [
            sys.executable,
            "-I",
            "-S",
            "-B",
            "-X",
            "utf8",
            str(Path(probe.__file__).resolve()),
            "listen",
            str(self.root),
        ]
        result = subprocess.run(
            cmd,
            cwd=self.project,
            env=env,
            timeout=10,
            capture_output=True,
            input=json.dumps({**self.payload, **changes}).encode("utf-8"),
        )
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, b"", b""))
        with log.open("rb") as stream:
            stream.seek(offset)
            records = [json.loads(line) for line in stream]
        stages = [row["stage"] for row in records]
        self.assertEqual((stages[0], stages[-1]), ("entry", "exit"))
        return stages

    def test_matching_interrupt_commits_once_without_recording_private_payload(self):
        self.dispatch()
        self.assertIn("rejected", self.listen())  # No claimed turn yet.
        token = self.lab.confirmed()
        self.assertIn("committed", self.listen())
        paused = self.b.status()
        self.assertNotIn("committed", self.listen())
        self.assertEqual(self.b.status(), paused)
        self.lab.assert_single_pause("codex.Interrupt")
        rows = [json.loads(line) for line in (self.root / "entry.jsonl").read_bytes().splitlines()]
        self.assertEqual(sum(row["stage"] == "committed" for row in rows), 1)
        text = json.dumps(rows, ensure_ascii=False)
        for private in (
            token,
            self.payload["last_assistant_message"],
            self.project.name,
            fixtures.THREAD,
        ):
            self.assertNotIn(private, text)

    @skipUnless(os.name == "nt", "Windows extended paths")
    def test_reopened_extended_drive_path_is_same_file(self):
        self.dispatch("reopened")
        self.lab.confirmed()
        path = Path(self.b.meta()["watch"]["path"])
        extended = "\\\\?\\" + str(path)
        self.assertTrue(path.samefile(extended))
        self.assertTrue(probe.same_transcript(str(path), path))
        self.assertIn("committed", self.listen(transcript_path=extended))
        self.lab.assert_single_pause("codex.Interrupt")
        self.assertNotIn("committed", self.listen(transcript_path=str(path)))
        self.lab.assert_single_pause("codex.Interrupt")
        log = (self.root / "entry.jsonl").read_text("ascii")
        self.assertNotIn(path.name, log)
        matched = [
            r["transcript_form"]
            for r in map(json.loads, log.splitlines())
            if r["stage"] == "matched"
        ]
        self.assertEqual(matched, ["extended_drive", "ordinary"])

    def test_wrong_transcript_is_rejected_before_pause(self):
        self.dispatch("reopened")
        self.lab.confirmed()
        before = self.b.status()
        path = Path(self.b.meta()["watch"]["path"])
        other = self.root / path.name
        other.write_bytes(path.read_bytes())
        for name in (
            str(other),
            path.name,
            "",
            str(self.root / "missing"),
            "\\\\?\\UNC\\invalid\\share\\file",
        ):
            self.assertIn("rejected", self.listen(transcript_path=name))
            self.assertEqual(self.b.status(), before)
        self.assertIn("committed", self.listen(transcript_path=str(path)))

    def test_wrong_identity_project_region_or_hook_cannot_touch_lease(self):
        self.dispatch("reopened")
        self.lab.confirmed()
        other = self.root / "unrelated"
        other.mkdir()
        before = self.b.status()
        for wrong in (
            {"session_id": fixtures.OTHER},
            {"turn_id": "another-turn"},
            {"turn_id": ""},
            {"hook_event_name": "Stop"},
            {"cwd": str(other)},
            {"home": other},
        ):
            with self.subTest(field=next(iter(wrong))):
                self.assertIn("rejected", self.listen(**wrong))
                self.assertEqual(self.b.status(), before)
        self.assertIn("committed", self.listen())
        self.lab.assert_single_pause("codex.Interrupt")

    def test_dual_callback_after_unbind_does_not_pause(self):
        self.dispatch("dual")
        self.lab.confirmed()
        before = self.b.status()
        with patch("os.environ", self.env):
            probe.unbind(self.root, self.event)
        self.assertIn("rejected", self.listen())
        self.assertEqual(self.b.status(), before)

    def test_binding_cannot_follow_lease_into_new_generation_on_same_thread(self):
        self.dispatch("dual")
        self.lab.confirmed()
        previous = self.b.meta()["watch"]
        self.assertIn("committed", self.listen())
        self.b.control("resume")
        # Reuse even the same turn string to isolate the generation check.
        with self.b.transaction() as m:
            m["watch"] = {**previous, "generation": m["generation"]}
        self.b.notify(Mock(return_value={"status": "queued"}))
        self.lab.confirmed()
        before = self.b.status()
        self.assertEqual(before["generation"], 2)
        self.assertTrue(before["lease_active"])
        self.assertIn("rejected", self.listen())
        self.assertEqual(self.b.status(), before)

    def test_bind_rejects_out_of_scope_or_late_targets(self):
        self.prepare()
        for wrong in (
            {"slot": "unknown"},
            {"project": self.root / "missing"},
            {"thread": fixtures.OTHER},
            {"generation": 2},
        ):
            with self.subTest(field=next(iter(wrong))), self.assertRaises(ValueError):
                self.bind(**wrong)
        self.lab.codex_fixture("hook", review_only=True)
        self.lab.confirmed()
        with self.assertRaises(ValueError):
            self.bind()

    def test_active_case_requires_review_only_and_bound_channel(self):
        self.dispatch()
        self.lab.confirmed()
        watch = self.b.meta()["watch"]
        for overrides in ({"review_only": False}, {"channel": None}, {"turn": None}):
            with self.subTest(field=next(iter(overrides))):
                with self.b.transaction() as m:
                    m["watch"] = {**watch, **overrides}
                before = self.b.status()
                self.assertIn("rejected", self.listen())
                self.assertEqual(self.b.status(), before)
