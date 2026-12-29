"""Exercise the external host against kernel03 with no book, network or real model."""

import copy
import json
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from experiments.actions.__main__ import FLOW, PLUGINS, example, run
from experiments.actions.host import ActionHost, inspect_package, project
from kernel03.graph import load, validate
from kernel03.runtime import Runtime

MARK = "quotes.end_marks"
COUNT = "quotes.count_words"


class ActionPackages(unittest.TestCase):
    def setUp(self):
        self.base, self.native = example()
        self.host = ActionHost(PLUGINS, [MARK], self.native)
        self.flow = load(FLOW)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.file = self.folder / "case.sqlite3"

    def prepare(self, allowed=True):
        old = {
            "id": self.flow["id"],
            "version": 1,
            "start": "source",
            "states": {
                "source": self.flow["states"]["source"],
                "quotes": self.flow["states"]["quotes"],
                "review": {"label": "旧版复核", "wait": True},
                "done": self.flow["states"]["done"],
            },
            "edges": [
                self.flow["edges"][0],
                dict(self.flow["edges"][1], to="review"),
                {"id": "old", "from": "review", "on": "approved", "to": "done"},
            ],
        }
        seed = self.host.bind(self.base) if allowed else self.base
        with closing(Runtime(self.file, create=True)) as rt:
            rt.initialize(seed, old)
            rt.control("resume")
            for _ in range(2):
                rt.step(self.host.worker if allowed else self.native)
            return rt.control("pause")

    def test_two_plugins_and_branch(self):
        plus = run([MARK, COUNT], FLOW.with_name("flow-plus.json"))
        self.assertEqual(
            plus["results"], {"marks_found": True, "marks_lines": [2], "latin_counts": [1, 1]}
        )
        self.assertEqual(plus["stage"], "human")
        self.assertFalse(plus["closed"])
        self.assertTrue(run([MARK], marked=False)["closed"])

    def test_discovery_never_runs_code_and_limits_projection(self):
        with patch("experiments.actions.host.subprocess.run") as proc:
            m = inspect_package(PLUGINS, MARK)["manifest"]
            self.assertFalse(proc.called)
        facts = {
            "candidate": {"rows": [{"line": 7, "latin": "A", "chinese": "甲", "note": "note"}]},
            "origin": "private",
        }
        self.assertEqual(project(m, facts), {"candidate.rows": [{"line": 7, "latin": "A"}]})

    def test_frozen_old_contract_will_not_gain_new_powers(self):
        paused = self.prepare(allowed=False)
        with closing(Runtime(self.file)) as rt:
            with self.assertRaisesRegex(ValueError, "未经授权"):
                rt.migrate(self.flow, "scan", paused["rev"])
            self.assertEqual(rt.state(), paused)

    def test_granted_migration_missing_disabled_changed_then_restored(self):
        old = self.prepare()
        with closing(Runtime(self.file)) as rt:
            args = (self.flow, "scan", old["rev"])
            preview = rt.migrate(*args)
            rt.migrate(*args, apply=preview["confirmation"])
            s = rt.control("resume")
        with closing(Runtime(self.file)) as rt:
            for host in (
                ActionHost(self.folder, [MARK], self.native),
                ActionHost(PLUGINS, [], self.native),
            ):
                with self.assertRaises(ValueError):
                    host.step(rt)
                self.assertEqual(rt.state(), s)
            changed = inspect_package(PLUGINS, MARK)
            changed["sha256"] = "0" * 64
            with patch("experiments.actions.host.inspect_package", return_value=changed):
                with self.assertRaisesRegex(ValueError, "变化"):
                    self.host.step(rt)
            self.assertEqual(rt.state(), s)
            after = self.host.step(rt)
            self.assertEqual(after["stage"], "human")
            self.assertEqual(after["facts"]["proof"], old["facts"]["proof"])
            self.assertEqual(self.host.step(rt), after)
            self.assertEqual(rt.audit()["issued"], 3)

    def test_builtin_evidence_cannot_be_replaced(self):
        base = copy.deepcopy(self.base)
        m = inspect_package(PLUGINS, MARK)
        m["manifest"]["outputs"] = {"proof": "str"}
        with patch("experiments.actions.host.inspect_package", return_value=m):
            with self.assertRaisesRegex(ValueError, "冲突"):
                self.host.bind(self.base)
        self.assertEqual(base, self.base)
        with self.assertRaisesRegex(ValueError, "未经授权"):
            validate(self.flow, ActionHost(PLUGINS, [], self.native).bind(self.base)["contract"])

    def test_bad_plugin_response_never_becomes_evidence(self):
        with closing(Runtime(self.file, create=True)) as rt:
            rt.initialize(self.host.bind(self.base), self.flow)
            rt.control("resume")
            self.host.step(rt)
            s = self.host.step(rt)
            wrong = {"token": s["entry"], "result": {"marks_found": 1, "marks_lines": []}}
            with patch(
                "experiments.actions.host.subprocess.run",
                return_value=SimpleNamespace(stdout=json.dumps(wrong), returncode=0),
            ):
                with self.assertRaisesRegex(ValueError, "类型错误"):
                    self.host.step(rt)
            failed = rt.state()
            self.assertEqual(failed["mode"], "paused")
            self.assertNotIn("marks_found", failed["facts"])
            self.assertEqual(self.host.step(rt), failed)
