"""Exercise the unmodified graph with an isolated fake ACP transport."""

from contextlib import closing
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import unittest

from actions04.demo import demo_seed
from actions04.host import Host, ROOT
from actions04.providers import ProviderHost
from jobs.handoff04 import ACP_PACKAGES, check_evidence
from kernel03.graph import digest, load
from kernel03.runtime import Runtime


class ProviderTest(unittest.TestCase):
    def setUp(self):
        self.host = ProviderHost()
        self.graph = load(ROOT / "review.json")
        self.seed = demo_seed()
        self.seed.update(mode="live", model_limit=1)
        self.seed["fixed"]["source"]["mode"] = "live"
        del self.seed["grants"]["sample.review"]
        self.seed["grants"]["codex.review"] = "model"
        self.ack = {
            "instance": "old",
            "revision": 2,
            "previous_executor": "codex-app-server",
            "last_batch": "previous",
            "next_batch": "sample",
            "stop_reason": "manual_hold",
            "last_effect": "last",
        }
        self.view = {"revision": 2}
        self.memory = {"view": self.view, "expected": self.ack}
        self.seed["fixed"]["handoff"] = self.memory
        self.bound = self.host.bind(self.seed, self.graph, providers=ACP_PACKAGES)
        self.answer = {
            "attempt": "sample",
            "batch": "sample",
            "rows": [
                {
                    "line": 1,
                    "latin": "Exemplum.",
                    "chinese": "离线演示文本。",
                    "verdict": "证据不足",
                    "note": "本地样例的原文过短，现有上下文不足以作出完整判断。",
                }
            ],
        }
        self.evidence = {
            "binding": {
                "adapter": "antigravity-acp",
                "transport": "acp-stdio",
                "version": "1",
                "model": "gemini-test",
                "thread": "test",
                "server_pid": 1,
            },
            "handoff": {"request": "test/rpc-3", "ack": self.ack, "view_digest": digest(self.view)},
            "transport": {
                "turn": "test/rpc-4",
                "status": "completed",
                "observed": ["session/update:agent_message_chunk", "session/prompt:end_turn"],
            },
        }

    def test_graph_and_contract_remain_identical(self):
        default = Host().bind(self.seed, self.graph)
        self.assertEqual(default, self.host.bind(self.seed, self.graph))
        self.assertEqual(self.bound["contract"], default["contract"])
        self.assertEqual(self.graph, load(ROOT / "review.json"))
        for slot in ("text.prepare", "human.review"):
            self.assertEqual(self.bound["packages"][slot], default["packages"][slot])
        for slot, package in ACP_PACKAGES.items():
            self.assertEqual(self.bound["packages"][slot]["spec"]["id"], package)

    def test_provider_cannot_change_effect_or_borrow_an_unrelated_slot(self):
        for spec in (
            {"codex.review": "antigravity.verify"},
            {"bad.slot": "antigravity.review"},
            {"human.review": "antigravity.review"},
            {"text.verify": "text.prepare"},
        ):
            with self.subTest(spec=spec), self.assertRaises(ValueError):
                self.host.bind(self.seed, self.graph, providers=spec)
        del self.seed["fixed"]["handoff"]
        with self.assertRaises(ValueError):
            self.host.bind(self.seed, self.graph, providers=ACP_PACKAGES)

    def test_local_receipt_check_binds_ack_and_view(self):
        for field, change in (
            ("view_digest", "other"),
            ("request", "old/rpc-3"),
            ("ack", {**self.ack, "last_effect": "wrong"}),
        ):
            evidence = deepcopy(self.evidence)
            evidence["handoff"][field] = change
            with self.subTest(field=field), self.assertRaises(ValueError):
                check_evidence(self.memory, evidence)

    def test_provider_selected_once_and_durable_across_process_boundary(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "state.db"
            with closing(Runtime(path, create=True)) as db:
                db.initialize(self.bound, self.graph)
                db.control("resume")
                ready = self.host.step(db)
                with patch("actions04.host.invoke") as invoke:
                    with self.assertRaises(ValueError):
                        Host().step(db, live=True)
                    with self.assertRaises(ValueError):
                        self.host.step(db)
                    self.assertEqual(db.state(), ready)
                    invoke.assert_not_called()
                    invoke.return_value = {"answer": self.answer, "evidence": self.evidence}
                    done = self.host.step(db, live=True)
                    invoke.assert_called_once()
                    program, spec, packet = invoke.call_args.args
                    self.assertEqual(program, ROOT / "antigravity.review" / "run.py")
                    self.assertEqual(spec["effect"], "model")
                    self.assertEqual(set(packet["inputs"]), {"request", "handoff"})
                    self.assertEqual(done["stage"], "verify")
                db.control("pause")
            with closing(Runtime(path)) as db:
                host = ProviderHost()
                db.control("resume")
                human = host.step(db)
                self.assertEqual(human["stage"], "human")
                self.assertEqual(human["facts"]["proof"]["matched_quotes"], 2)
                self.assertEqual(host.step(db), human)
                with self.assertRaises(ValueError):
                    host.decide(db, ready["entry"], "approve", "operator")
                self.assertEqual(db.graph(human), self.graph)
                self.assertEqual(db.audit()["issued"], 3)
