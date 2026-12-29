"""Protocol checks for codex.review. No live model, CLI, account or book is used."""

import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

PACKAGE = Path(__file__).resolve().parents[1] / "extensions" / "actions04" / "codex.review"
SPEC = importlib.util.spec_from_file_location("codex_review04", PACKAGE / "run.py")
plugin = importlib.util.module_from_spec(SPEC)
with patch.object(sys, "path", sys.path.copy()):
    SPEC.loader.exec_module(plugin)


class CodexAction(unittest.TestCase):
    def setUp(self):
        self.request = {"prompt": "private-example", "schema": {"type": "object"}}
        self.packet = {"api": 1, "token": "entry-7", "inputs": {"request": self.request}}
        factory = patch.object(plugin, "Codex", autospec=True)
        self.constructor = factory.start()
        self.addCleanup(factory.stop)
        self.host = self.constructor.return_value.__enter__.return_value
        self.host.quota.return_value = 65
        self.binding = {
            "thread": "mock-thread",
            "model": "mock-model",
            "adapter": "codex-app-server",
            "ephemeral": True,
        }
        self.host.bind.return_value = self.binding
        self.transport = {
            "turn": "mock-turn",
            "status": "completed",
            "observed": ["turn/started", "item/completed:agentMessage", "turn/completed"],
        }

        def execute(request, started):
            started("mock-turn")
            return {"rows": []}, self.transport

        self.host.execute.side_effect = execute

    def invoke(self):
        out, err = io.StringIO(), io.StringIO()
        with (
            patch.object(sys, "stdin", io.StringIO(json.dumps(self.packet))),
            redirect_stdout(out),
            redirect_stderr(err),
        ):
            status = plugin.main()
        return status, out.getvalue(), err.getvalue()

    def test_fresh_thread_and_bound_turn(self):
        status, out, err = self.invoke()
        self.assertEqual((status, err), (0, ""))
        self.assertEqual(
            json.loads(out),
            {
                "token": "entry-7",
                "result": {
                    "answer": {"rows": []},
                    "evidence": {"binding": self.binding, "transport": self.transport},
                },
            },
        )
        self.assertEqual([c[0] for c in self.host.method_calls], ["quota", "bind", "execute"])
        self.assertEqual(self.host.execute.call_args.args[0], self.request)
        self.constructor.return_value.__exit__.assert_called_once()

    def test_no_quota_no_turn(self):
        for value in (0, None, True, 101):
            self.host.quota.return_value = value
            status, out, err = self.invoke()
            self.assertEqual((status, out), (2, ""))
            self.assertIn("额度", err)
        self.host.bind.assert_not_called()
        self.host.execute.assert_not_called()

    def test_existing_thread_refused(self):
        self.binding["ephemeral"] = False
        self.assertEqual(self.invoke()[0], 2)
        self.host.execute.assert_not_called()

    def test_reject_wrong_turn_incomplete_or_missing_agent_response(self):
        for changes in ({"turn": "other"}, {"status": "failed"}, {"observed": ["turn/completed"]}):
            with self.subTest(changes=changes), patch.dict(self.transport, changes):
                status, out, err = self.invoke()
                self.assertEqual((status, out), (2, ""))
                self.assertIn("勿重复派发", err)

    def test_timeout_no_retry_or_private_output(self):
        self.host.execute.side_effect = TimeoutError("private-example account-details")
        status, out, err = self.invoke()
        self.assertEqual((status, out), (2, ""))
        self.assertNotIn("private-example", err)
        self.assertNotIn("account-details", err)
        self.assertIn("勿重复派发", err)
        self.host.execute.assert_called_once()

    def test_extra_request_fields_refused_before_open(self):
        self.request["model"] = "unapproved"
        self.assertEqual(self.invoke()[0], 2)
        self.constructor.assert_not_called()

    def test_isolated_script_entry_from_other_directory(self):
        manifest = json.loads((PACKAGE / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["needs"], ["request"])
        self.assertEqual(manifest["writes"], {"answer": "object", "evidence": "object"})
        env = {k: os.environ[k] for k in ("SYSTEMROOT", "TEMP", "TMP") if k in os.environ}
        env["PATH"] = ""
        with tempfile.TemporaryDirectory() as cwd:
            p = subprocess.run(
                [sys.executable, "-I", "-S", "-B", "-X", "utf8", str(PACKAGE / "run.py")],
                cwd=cwd,
                input="{}",
                capture_output=True,
                encoding="utf-8",
                timeout=10,
                env=env,
            )
        self.assertEqual((p.returncode, p.stdout), (2, ""))
        self.assertIn("动作信封无效", p.stderr)
