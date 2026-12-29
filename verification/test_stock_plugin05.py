"""Install one unregistered business in a disposable checkout. No native host or live data."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from unittest import TestCase

from kernel03.graph import digest, encode, load
from pull05.exercise import FIRST, SAMPLES, count
from verification.compare_release05 import copy_checkout


NAME = "stock-check"
VERSION = "1.0.0"
EXPECTED = "393875af41df7ae4a06b46b2d8cd09a8a12b566050558ddf53447617b920763c"
SAMPLE = Path(__file__).resolve().parent / "release_samples"


class StockPluginTests(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        lab = Path(temp.name).resolve()
        self.client = lab / "checkout"
        self.home = lab / "work"
        self.home.mkdir()
        copy_checkout(self.client)
        shutil.copyfile(SAMPLES / "inventory.json", self.home / "inventory.json")
        self.source = SAMPLE / NAME / VERSION
        self.plan = SAMPLE / "stock-check-plan.json"
        self.assertEqual(digest(load(self.source / "manifest.json")), EXPECTED)

    def cli(self, *args, packet=None, error=None):
        # A fresh interpreter each time, with only the disposable installation on PYTHONPATH.
        keep = {"SYSTEMROOT", "WINDIR", "TEMP", "TMP", "PATH", "COMSPEC", "PATHEXT"}
        env = {k: v for k, v in os.environ.items() if k.upper() in keep}
        env["PYTHONPATH"] = str(self.client)
        if packet:
            env["CODEX_THREAD_ID"] = FIRST
        if args[0] != "rules":
            args = (*args, "--home", self.home)
        proc = subprocess.run(
            [sys.executable, "-B", "-S", "-X", "utf8", "-m", "automation", *args],
            cwd=self.home,
            env=env,
            input=encode(packet).encode() if packet else b"",
            capture_output=True,
            timeout=20,
        )
        diagnostic = proc.stderr.decode("utf-8")
        self.assertEqual(proc.returncode, 2 if error else 0, diagnostic)
        if error:
            self.assertIn(error, diagnostic)
            self.assertFalse(proc.stdout)
            return None
        return json.loads(proc.stdout) if proc.stdout else None

    def schedule(self, key, error=None):
        return self.cli(
            "relay",
            "schedule",
            "--plan",
            NAME,
            "--trigger",
            "manual",
            "--key",
            key,
            "--host",
            "codex",
            "--thread",
            FIRST,
            error=error,
        )

    def agent(self, action, error=None, **args):
        packet = {"name": action, "arguments": {"event": self.event, **args}}
        return self.cli("agent", "--host", "codex", packet=packet, error=error)

    def count_snapshot(self):
        # Derive the acknowledgment from the granted view, with no direct database access.
        grant = self.agent("claim")
        view = grant["view"]
        self.assertEqual(view["batches"][-1]["skus"], ["A01", "B02"])
        receipt = view["receipts"][-1]
        snapshot = load(self.home / "inventory.json")
        self.assertEqual(receipt["effect_id"], digest(snapshot))
        ack = dict(
            instance=view["instance"],
            revision=view["revision"],
            previous_executor=view["previous_executor"],
            last_batch=receipt["batch_id"],
            last_effect=receipt["effect_id"],
            stop_reason=view["last_stop"]["reason"],
            next_batch=view["batches"][-1]["id"],
        )
        token = grant["token"]
        reply = self.agent("confirm", token=token, ack=ack)
        prompt, material = reply["work"].split("\n")
        self.assertIn("按货号核算账实差异", prompt)
        self.assertEqual(json.loads(material)["items"], snapshot["items"])
        self.assertEqual(reply["terms"], load(self.plan)["terms"])
        answer = count(reply)
        self.assertEqual(answer["rows"], [{"sku": "A01", "delta": -2}, {"sku": "B02", "delta": 3}])
        wrong = dict(answer, rows=list(reversed(answer["rows"])))
        self.agent("submit", token=token, answer=wrong, error="货号顺序")
        saved = self.agent("submit", token=token, answer=answer)
        self.assertEqual(saved["status"], "stored")
        self.assertEqual(saved["candidate"], digest(answer))
        replay = self.agent("submit", token=token, answer=answer)
        self.assertEqual(replay, {"status": "duplicate", "candidate": digest(answer)})
        return answer

    def test_fresh_install_manual_count_close_disable_and_reopen(self):
        self.cli("plan", "install", "--definition", self.plan, error="未注册")
        install = self.cli("rules", "install", "--source", self.source, "--expected", EXPECTED)
        self.assertIsNone(install["default"])
        selected = self.cli(
            "rules",
            "select",
            "--business",
            NAME,
            "--version",
            VERSION,
            "--expected",
            EXPECTED,
        )
        self.assertEqual(selected["default"], VERSION)
        self.cli("plan", "install", "--definition", self.plan)
        self.cli("plan", "bind", "--host", "codex", "--thread", FIRST)
        self.event = self.schedule("count-1")["event"]
        event = ("--event", self.event)
        ticket = self.cli("scheduler", "show", *event)
        pin = ticket["payload"]["package05"]
        self.assertEqual((pin["id"], pin["version"], pin["digest"]), (NAME, VERSION, EXPECTED))
        self.assertEqual(ticket["state"], "pending")
        self.cli("scheduler", "presence", "--target", FIRST, "--state", "online")
        self.cli("scheduler", "run")
        delivery = self.cli("relay", "deliver", *event, "--remaining", "80")
        self.assertEqual(delivery["delivery"]["status"], "mailbox")
        answer = self.count_snapshot()
        self.cli("verify", *event, "--thread", FIRST, "--turn", "offline-stock-receipt")
        review = self.cli("report", *event)
        self.assertEqual(review["answer"], answer)
        self.assertEqual(review["business"], NAME)
        self.assertEqual(review["phase"], "review")
        merge = ("plan", "merge", *event, "--candidate", digest(answer))
        self.cli(*merge, error="明确批准")
        decision = self.cli(
            "decide", *event, "--token", review["review_token"], "--choice", "approve"
        )
        self.assertEqual(decision["stage"], "accepted")
        merged = self.cli(*merge)
        self.assertEqual(merged["status"], "merged")
        self.assertIsNone(self.cli("relay", "finish", *event)["next"])
        closed = self.cli("scheduler", "show", *event)
        self.assertEqual(closed["decision"]["outcome"], "accepted")
        self.assertEqual(closed["decision"]["evidence"], merged["receipt"])

        disabled = self.cli("rules", "disable", "--business", NAME)
        self.assertIsNone(disabled["default"])
        self.schedule("count-2", error="停用")
        self.assertEqual(self.schedule("count-1")["event"], self.event)
        self.assertEqual(len(self.cli("scheduler", "list")), 1)
        reopened = self.cli("report", *event)
        self.assertEqual(reopened["phase"], "closed")
        self.assertEqual(reopened["claims"], 1)
        self.assertEqual(reopened["events"].count("merged"), 1)
        saved = self.cli("plan", "result", *event)
        self.assertEqual(saved, {"receipt": merged["receipt"], "answer": answer})
        self.assertEqual(self.cli(*merge), {"receipt": merged["receipt"], "status": "duplicate"})
        self.assertEqual(self.cli("scheduler", "run"), [])
