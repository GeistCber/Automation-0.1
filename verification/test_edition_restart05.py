"""Legacy script → fresh module processes, real temporary ledgers, simulated host I/O."""

from contextlib import ExitStack, closing
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from jobs.edition import adapter
from kernel03.graph import digest, encode, load
from pull05 import bridge, plan, relay, scheduler
from pull05.broker import Broker
from pull05.exercise import SAMPLES
from verification import test_native_proof05 as sim
from verification.edition_chain05 import AG, append
from verification.edition_copy_fixture import CURSOR, GLOSSARY, PREVIOUS, ROOT, write_copy
from verification.edition_history_fixture import write_history
from verification.test_edition05 import RULES_DIGEST, material, synthetic_answer


INSTRUCTION = "逐段核对底本，保留未决异文。"
QUESTIONS = [{"line": 12, "note": "第12行编号待核，保留异文"}]
# From b0ad70d's edition-plan.json and synthetic material(), before this integration test.
# Freeze terms, full paragraphs (including apparatus) and pairs independently of the parser.
MATERIAL_HASHES = {
    "resp-4/D054/P84-85": "6735d9d42f385aa737f6a35ca58ab839a87ba3aa920b79ebc711c9b1579e6a25",
    "resp-4/D054/P86-87": "28dfdabcb696018d424fb808025747fcb8d2550a31e084201d385ebe34d60ed3",
}


def answer_from_prompt(reply):
    """Build the test answer from the agent's wire format, without reading broker state."""
    work = json.loads(reply["work"].split("\n", 1)[1])
    return synthetic_answer({**work, "batch": {"id": work["batch"]}})


class EditionRestartTests(TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        root = Path(stack.enter_context(TemporaryDirectory())).resolve()
        self.home = root / "work"
        self.client = root / "client"
        checkpoint = write_copy(self.home, self.client)
        stack.enter_context(patch.object(adapter, "CHECKPOINT", checkpoint))
        _, self.rows, self.pairs, _ = material()
        self.history = write_history(self.home, self.pairs)
        self.assertEqual(self.history["issues"], QUESTIONS)
        self.definition = load(SAMPLES / "edition-plan.json")
        plan.install(self.home, self.definition)
        with scheduler.Scheduler(self.home) as queue:
            for host, thread in (("codex", sim.TARGET), ("antigravity", AG)):
                plan.bind(self.home, host, thread, self.home)
                queue.presence(thread, "online", ttl=300)
        self.codex = root / "codex.jsonl"
        meta = {"id": sim.TARGET, "originator": "Codex Desktop", "model_provider": "openai"}
        append(self.codex, {"type": "session_meta", "payload": meta})
        self.ag = root / AG / ".system_generated" / "logs" / "transcript.jsonl"
        self.ag.parent.mkdir(parents=True)
        append(self.ag, sim.ag_final(9, "合成历史"))
        stack.enter_context(patch.object(bridge, "_codex", return_value=self.codex))
        stack.enter_context(patch.object(bridge, "_sidecar", return_value=self.ag))
        stack.enter_context(patch.object(bridge.hook, "registered_stop", return_value=True))
        self.signal = stack.enter_context(patch.object(bridge, "signal", return_value="pending"))

    def schedule(self):
        return relay.schedule(
            self.home,
            "synthetic",
            self.definition["name"],
            "codex",
            sim.TARGET,
            "external",
            instruction=INSTRUCTION,
        )

    def cli(self, *args, legacy=False, packet=None, error=None):
        """One command per process. No inherited host identity, site hooks or open database."""
        entry = [self.client / "automation05.py"] if legacy else ["-m", "automation"]
        keep = ("SYSTEMROOT", "WINDIR", "TEMP", "TMP", "PATH", "COMSPEC", "PATHEXT")
        env = {k: os.environ[k] for k in keep if k in os.environ}
        env["PYTHONPATH"] = os.pathsep.join(map(str, (self.client, ROOT)))
        if packet:
            if self.host == "codex":
                env["CODEX_THREAD_ID"] = sim.TARGET
            else:
                env["ANTIGRAVITY_CONVERSATION_ID"] = AG
        proc = subprocess.run(
            [sys.executable, "-B", "-S", "-X", "utf8", *entry, *args, "--home", self.home],
            cwd=self.home,
            env=env,
            input=encode(packet).encode() if packet else b"",
            capture_output=True,
            timeout=20,
        )
        diagnostics = proc.stderr.decode("utf-8")
        self.assertEqual(proc.returncode, 2 if error else 0, diagnostics)
        if error:
            self.assertIn(error, diagnostics)
            self.assertEqual(proc.stdout, b"")
            return None
        return json.loads(proc.stdout.decode("utf-8"))

    def agent(self, name, *, legacy=False, error=None, **args):
        packet = {"name": name, "arguments": {"event": self.event, **args}}
        return self.cli("agent", "--host", self.host, legacy=legacy, packet=packet, error=error)

    def control(self, command, *args):
        return self.cli(command, "--event", self.event, *args)

    def deliver(self, event, generation=1):
        self.event = event
        if event == self.first:
            self.host = "codex"
            job = bridge.pump(self.home, self.host, sim.TARGET, source=sim.SOURCE, expected=event)
            append(self.codex, sim.START, sim.message(job["message"]))
        else:
            self.host = "antigravity"
            job = bridge.pump(self.home, self.host, AG, expected=event)
            key = f"native/{event}/{generation}"
            self.assertEqual(self.signal.call_count, generation)
            self.signal.assert_called_with(self.home, key)
            prompt = bridge.consume(self.home, AG, key)
            self.step = 10 + 2 * (generation - 1)
            append(self.ag, sim.ag_message(self.step, prompt), sim.ag_call(self.step + 1))
        self.assertEqual(job["event"], event)

    def claim_confirm(self, parent=None, *, resume=None):
        """Build the seven-field acknowledgment solely from the legacy process's output."""
        grant = self.agent("claim", legacy=True)
        view = grant["view"]
        receipt = view["receipts"][-1]
        ack = {
            "instance": view["instance"],
            "revision": view["revision"],
            "previous_executor": view["previous_executor"],
            "last_batch": receipt["batch_id"],
            "last_effect": receipt["effect_id"],
            "stop_reason": view["last_stop"]["reason"],
            "next_batch": view["batches"][-1]["id"],
        }
        token = grant["token"]
        if parent and not resume:
            # A valid historical quote review is not a receipt for the merged §85.
            stale = {**ack, "last_effect": self.history["review"]["effect_id"]}
            self.agent("confirm", token=token, ack=stale, error="译校交接回执不符")
        reply = self.agent("confirm", token=token, ack=ack)
        with closing(Broker(self.home, self.event)) as b:
            fixed = b.seed["fixed"]
            self.assertEqual(
                grant,
                {
                    "event": self.event,
                    "token": b.meta()["lease"],
                    "view": fixed["handoff"]["view"],
                    "current_status": adapter.Edition.claim_status,
                    "next": adapter.Edition.claim_next,
                },
            )
            self.assertEqual(b.meta()["ack"], ack)
            self.assertEqual(reply["work"], b.rt.state()["facts"]["request"]["prompt"])
        self.check_work(view, reply, fixed["source"]["attempt"], parent, resume)
        return token, reply

    def check_work(self, view, reply, attempt, parent, resume):
        previous = (
            self.history["review"]
            if not parent
            else {
                "batch_id": parent["batch"],
                "effect_id": parent["receipt"],
                "executor": parent["host"],
                "candidate": parent["candidate"],
            }
        )
        self.assertEqual(view["receipts"], [previous])
        self.assertEqual(view["previous_executor"], previous["executor"])
        self.assertEqual(view["revision"], int(bool(parent)))
        self.assertEqual(
            view["quote_history"], {k: v for k, v in self.history.items() if k != "issues"}
        )
        self.assertEqual(
            view["last_stop"], {"reason": "none"} if parent else self.history["last_stop"]
        )
        paragraphs, lines = ([86, 87], [8, 9, 10, 11, 12]) if parent else ([84, 85], [6, 7])
        batch = f"resp-4/D054/P{paragraphs[0]}-{paragraphs[-1]}"
        self.assertEqual(
            view["batches"][-1], {"id": batch, "paragraphs": paragraphs, "lines": lines}
        )
        rules, body = reply["work"].split("\n", 1)
        self.assertEqual(hashlib.sha256(rules.encode()).hexdigest(), RULES_DIGEST)
        expected = {
            "attempt": attempt,
            "batch": batch,
            "rows": [self.rows[n] for n in paragraphs],
            "pairs": [self.pairs[n] for n in lines],
            "glossary": GLOSSARY,
            "cursor": CURSOR,
            "previous": parent["last_paragraph"] if parent else PREVIOUS,
        }
        self.assertEqual(body, encode(expected))
        frozen = digest([reply["terms"], expected["rows"], expected["pairs"]])
        self.assertEqual(frozen, MATERIAL_HASHES[batch])
        self.assertEqual(
            reply,
            {
                "work": reply["work"],
                "current_status": adapter.Edition.confirm_status,
                "next": adapter.Edition.confirm_next(False),
                "terms": self.definition["terms"],
                "instruction": "" if parent else INSTRUCTION,
                "predecessor": parent,
                "prior_open_questions": QUESTIONS,
                **({"resume": resume} if resume else {}),
            },
        )

    def submit(self, token, answer):
        candidate = digest(answer)
        saved = self.agent("submit", token=token, answer=answer)
        self.assertEqual(
            saved,
            {
                "status": "stored",
                "candidate": candidate,
                "next": "候选已收存，停止，等待独立验收。",
            },
        )
        for legacy in (False, True):
            replay = self.agent("submit", token=token, answer=answer, legacy=legacy)
            self.assertEqual(replay, {"status": "duplicate", "candidate": candidate})
        conflict = deepcopy(answer)
        conflict["rows"][0]["note"] += "不能覆盖原稿"
        self.agent("submit", token=token, answer=conflict, error="冲突结果")
        return saved

    def approve_close(self, answer, saved):
        """Simulate the host echo and an explicit operator approval, then retry the merge."""
        if self.host == "codex":
            append(self.codex, sim.execution(encode(saved)), sim.DONE)
        else:
            result = sim.step(self.step + 2, "GENERIC", content=encode(saved), exit_code=0)
            append(self.ag, result, sim.ag_final(self.step + 3))
        event, candidate = self.event, saved["candidate"]
        self.assertEqual(bridge.reconcile(self.home, event)["status"], "review")
        report = self.control("report")
        self.assertEqual(report["answer"], answer)
        self.assertEqual(report["candidate"], candidate)
        self.assertEqual(report["events"].count("stored"), 1)
        with self.assertRaisesRegex(ValueError, "明确批准"):
            bridge.close_batch(self.home, event, candidate)
        self.control("decide", "--choice", "approve", "--token", report["review_token"])
        record = bridge.close_batch(self.home, event, candidate)
        self.assertEqual(record["status"], "merged")
        replay = bridge.close_batch(self.home, event, candidate)
        self.assertEqual(replay, {**record, "status": "duplicate"})
        self.check_copy(answer, candidate, record["receipt"])
        return record

    def check_copy(self, answer, candidate, receipt):
        event = self.event
        with closing(Broker(self.home, event)) as b:
            b.audit()
            facts = b.rt.state()["facts"]
            self.assertEqual(facts["proof"]["unresolved"], [] if event == self.first else [87])
            self.assertEqual(facts["reviewed_hash"], candidate)
            self.assertEqual(receipt, digest([b.scope, event, candidate, b.rt.state()["rev"]]))
            self.assertEqual(b.status()["events"].count("merged"), 1)
            cursor = b.sql.execute(
                "SELECT last,next,event,receipt FROM stops.copy_cursor"
            ).fetchall()
            rows = b.sql.execute(
                "SELECT paragraph,body,candidate,receipt FROM stops.copy_paragraphs "
                "WHERE event=? ORDER BY paragraph",
                (event,),
            ).fetchall()
        last = answer["rows"][-1]
        self.assertEqual(cursor, [(last["paragraph"], last["paragraph"] + 1, event, receipt)])
        self.assertEqual(
            rows, [(r["paragraph"], encode(r), candidate, receipt) for r in answer["rows"]]
        )

    def pause(self, token, answer):
        self.control("pause")
        status = self.control("audit")
        self.assertEqual((status["phase"], status["runtime_mode"]), ("paused", "paused"))
        self.assertTrue(status["blocked"])
        self.assertFalse(status["lease_active"])
        self.assertEqual(status["events"].count("revoked"), 1)
        self.assertEqual(status["stop"]["reason"], "manual_hold")
        with closing(Broker(self.home, self.event)) as b:
            self.assertEqual(b.rt.state()["pending"]["status"], "held")
            self.assertIsNone(b.meta()["lease"])
        self.agent("submit", token=token, answer=answer, error="令牌失效")
        self.assertEqual(bridge.reconcile(self.home, self.event)["status"], "paused")

    def first_batch(self, interrupt):
        self.deliver(self.first)
        token, reply = self.claim_confirm()
        self.agent("claim", error="已领取")
        answer = answer_from_prompt(reply)
        answer["rows"][-1]["translation"] += "本次首批末句。"
        saved = self.submit(token, answer)
        if interrupt:
            self.pause(token, answer)
            status = self.control("resume")
            self.assertEqual((status["phase"], status["generation"]), ("submitted", 1))
            self.assertFalse(status["lease_active"])
            self.agent("claim", error="已领取")
        first = self.approve_close(answer, saved)
        self.assertEqual(first["state"], "queued")
        self.assertTrue(first["next"])
        with scheduler.Scheduler(self.home) as queue:
            child = queue.get(first["next"])
            self.assertEqual((child["trigger"], child["parent"]), ("result", self.first))
            self.assertEqual(child["payload"]["receipt"], first["receipt"])
            self.assertEqual(child["target"], AG)
        parent = {
            "event": self.first,
            "host": "codex",
            "batch": answer["batch"],
            "candidate": digest(answer),
            "receipt": first["receipt"],
            "last_paragraph": answer["rows"][-1]["translation"],
        }
        return first["next"], parent

    def second_batch(self, event, parent, interrupt):
        self.deliver(event)
        token, reply = self.claim_confirm(parent)
        answer = answer_from_prompt(reply)
        if interrupt:
            pair = self.pairs[11]
            progress = self.agent(
                "progress", token=token, line=11, latin=pair["latin"][:16], chinese=pair["chinese"]
            )
            self.assertEqual(progress["status"], "matched")
            self.pause(token, answer)
            self.assertEqual(bridge.pump(self.home, self.host, AG)["status"], "paused")
            self.assertEqual(self.signal.call_count, 1)
            self.assertEqual(self.control("resume")["generation"], 2)
            self.deliver(event, 2)
            resume = {
                "last_stop": "manual_hold",
                "source": None,
                "generation": 2,
                "batch": answer["batch"],
                "progress": {
                    "matched": [{"line": 11, "pairs": 1}],
                    "paragraphs": [86, 87],
                    "note": "辅助行引文匹配不等于译文已提交。须按本批段号完成逐段译校。",
                },
            }
            new_token, resumed = self.claim_confirm(parent, resume=resume)
            self.assertNotEqual(token, new_token)
            self.assertEqual(resumed, {**reply, "resume": resume})
            self.agent("submit", token=token, answer=answer, error="令牌失效")
            token = new_token
        saved = self.submit(token, answer)
        final = self.approve_close(answer, saved)
        self.assertEqual(final["state"], "copy_complete")
        self.assertIsNone(final["next"])
        with scheduler.Scheduler(self.home) as queue:
            self.assertIsNone(queue.get(event)["child"])
            events = queue.db.execute("SELECT event FROM wake_events").fetchall()
            self.assertCountEqual([row[0] for row in events], [self.first, event])

    def test_legacy_claim_survives_process_exit_for_both_batches(self):
        self.first = self.schedule()
        child, parent = self.first_batch(interrupt=False)
        self.second_batch(child, parent, interrupt=False)

    def test_resume_keeps_stored_first_batch_and_reissues_only_unfinished_second(self):
        self.first = self.schedule()
        child, parent = self.first_batch(interrupt=True)
        self.second_batch(child, parent, interrupt=True)

    def test_queued_graph_survives_two_default_changes_and_replay(self):
        graph = load(adapter.Edition.flow_path)
        self.first = self.schedule()
        changed = self.client / "changed-default.json"
        with patch.object(adapter.Edition, "flow_path", changed):
            changed.write_text(encode({**graph, "version": 2}), encoding="utf-8")
            self.assertEqual(self.schedule(), self.first)
            child, parent = self.first_batch(interrupt=False)
            changed.write_text(encode({**graph, "version": 3}), encoding="utf-8")
            self.second_batch(child, parent, interrupt=False)
        for event in (self.first, child):
            with closing(Broker(self.home, event)) as b:
                self.assertEqual(b.rt.graph(b.rt.state()), graph)
                self.assertEqual(b.seed["definition05"], self.definition)

    def test_pre_snapshot_queue_reuses_the_actual_parent_after_upgrade(self):
        # The exact old event shape has neither an embedded graph nor a flow hash.
        d = self.definition
        payload = dict(
            kind="pull",
            name=d["name"],
            plan=digest(d),
            host="codex",
            thread=sim.TARGET,
            instruction=INSTRUCTION,
            routes=[sim.TARGET, AG],
            stage=0,
        )
        with scheduler.Scheduler(self.home) as queue:
            self.first = queue.enqueue(
                "synthetic", "external", target=sim.TARGET, scope=d["name"], payload=payload
            )
        self.assertEqual(self.schedule(), self.first)
        child, parent = self.first_batch(interrupt=False)
        with patch.object(adapter.Edition, "flow_path", self.client / "missing.json"):
            self.second_batch(child, parent, interrupt=False)
        with (
            closing(Broker(self.home, self.first)) as first,
            closing(Broker(self.home, child)) as last,
        ):
            self.assertEqual(first.rt.state()["flow"], last.rt.state()["flow"])
