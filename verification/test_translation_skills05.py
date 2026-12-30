"""Offline scheduling only. Synthetic skill bytes are data, never executable instructions."""

from hashlib import sha256
from importlib import import_module
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from kernel03.graph import encode, load
from pull05 import skills
from verification import translation_skills05 as spec
from verification.test_project_translation05 import material, proposal
from verification.translation_lab05 import NAME, SOURCE, Lab, exclusive
from verification.translation_versions05 import Order


def prepare(order):
    return order.definition(material(order.home))


class SkillContracts(TestCase):
    def test_stage_and_version_are_exact(self):
        plugin = import_module("packages.project-translation.skill_plugin")
        manifest = load(SOURCE / "1.0.0/manifest.json")
        self.assertIsNone(plugin._selection(manifest))
        for bad in (
            "skills/prepare/fixture/2.3.4/SKILL.md",
            "skills/verify/fixture/2.3.4/SKILL.md",
            "skills/human/fixture/2.3.4/SKILL.md",
            "skills/candidate/fixture/latest/SKILL.md",
            "skills/candidate/fixture/2.3.4/skill.md",
            "../fixture/2.3.4/SKILL.md",
        ):
            with self.subTest(path=bad), self.assertRaisesRegex(ValueError, "candidate"):
                plugin._selection(dict(manifest, skills={bad: spec.SHA}))
        with self.assertRaisesRegex(ValueError, "单个"):
            plugin._selection(dict(manifest, skills={spec.ASSET: spec.SHA, "extra": spec.SHA}))
        graph = load(SOURCE / "1.0.0/workflow.json")
        graph["states"]["candidate"]["action"] = "formal.verify"
        with self.assertRaisesRegex(ValueError, "阶段"):
            plugin._stage(graph, dict(stage="candidate", action="formal.translate"))

    def test_draft_requires_the_supplied_raw_bytes(self):
        build = import_module("packages.project-translation.skill_draft")
        with TemporaryDirectory(prefix="project05-") as tmp:
            path = Path(tmp) / "SKILL.md"
            target = path.parent / "draft"
            exclusive(path, spec.CONTENT.replace(b"\r\n", b"\n"))
            with self.assertRaisesRegex(ValueError, "原字节摘要"):
                build.create(
                    "1.1.0",
                    target,
                    skill_id="fixture",
                    skill_version="2.3.4",
                    source=path,
                    expected=spec.SHA,
                )
            self.assertFalse(target.exists())

    def test_switches_and_pending_orders(self):
        with TemporaryDirectory(prefix="project05-") as tmp:
            result = spec.exercise(Path(tmp), prepare, private=False)
        self.assertEqual(result["versions"], ["1.0.0", "1.0.0", "1.1.0", "1.1.1"])
        self.assertEqual(result["skill"], "unverified")
        self.assertEqual(result["events"].count("claimed"), 1)
        self.assertNotIn("skill_loaded", result["events"])


class SkillScheduling(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory(prefix="project05-")
        self.addCleanup(tmp.cleanup)
        self.install = Lab(Path(tmp.name))
        self.release = spec.release(self.install)
        self.order = Order(self.install, "new")

    def queue(self, limit=None):
        plan = prepare(self.order)
        if limit:
            plan["limits"]["max_request_bytes"] = limit
        self.order.queue(plan, self.release)

    def deliver(self):
        return self.order.action("deliver", pin=self.order.queued["pin"])

    def waiting(self):
        self.assertEqual(
            self.order.action("admission"), dict(queue="uncertain", hold="wait", order=False)
        )

    def test_absent_grant_waits_then_explicit_resume(self):
        self.queue()
        self.assertIn("未获本单", self.deliver()["rejected"])
        self.waiting()
        spec.allow(self.order)
        self.waiting()
        self.order.action("resume-queue")
        spec.receive(self.order, False)
        self.assertEqual(self.order.action("state")["claims"], 1)

    def test_revocation_wrong_source_and_non_boolean_gate(self):
        self.queue()
        path = spec.allow(self.order)
        spec.receive(self.order, False)
        original = load(path)
        path.rename(self.order.root / "grant")
        for index, change in enumerate(
            (
                dict(enabled=False),
                dict(enabled=1),
                dict(source="global/SKILL.md"),
                dict(host="antigravity"),
                dict(thread="other"),
                dict(sha256="0" * 64),
                dict(event="1" * 32),
                dict(package="2" * 64),
                dict(plan="3" * 64),
            )
        ):
            with self.subTest(change=change):
                exclusive(path, encode(dict(original, **change)).encode())
                result = self.order.action(
                    "confirm", token=self.order.grant["token"], ack=self.order.grant["ack"]
                )
                self.assertIn("未获本单", result["rejected"])
                path.rename(self.order.root / f"denied-{index}")
        answer = self.order.answer(encode(proposal()).encode())
        self.assertIn("未获本单", self.order.submit(answer)["rejected"])
        self.assertNotIn("stored", self.order.action("state")["events"])
        self.assertIn("未获本单", self.order.action("correct")["rejected"])
        self.assertEqual(self.order.action("state")["order"], "paused")

    def test_no_global_fallback_when_dependency_is_missing_or_changed(self):
        self.queue()
        spec.allow(self.order)
        path = self.install.code / "extensions" / NAME / self.order.version / spec.ASSET
        other = self.install.root / "global/fixture/SKILL.md"
        other.parent.mkdir(parents=True)
        path.rename(other)
        self.assertIn("扩展不可用", self.deliver()["rejected"])
        self.waiting()
        exclusive(path, spec.CONTENT.replace(b"\r\n", b"\n"))
        self.order.action("resume-queue")
        self.assertIn("扩展不可用", self.deliver()["rejected"])
        self.waiting()
        # A damaged sole interface cannot authorize any change of default.
        with self.assertRaisesRegex(ValueError, "没有可核验的业务接口"):
            spec.versions._manage(self.install, "rollback", spec.original())
        changed = path.rename(self.order.root / "changed.md")
        exclusive(path, spec.CONTENT)
        # Another active version may now supply the job schema, never the missing bytes.
        spec.versions._manage(self.install, "rollback", spec.original())
        exact = path.rename(self.order.root / "exact.md")
        changed.rename(path)
        self.order.action("resume-queue")
        self.assertIn("依赖已变", self.deliver()["rejected"])
        self.waiting()
        self.assertEqual(sha256(other.read_bytes()).hexdigest(), spec.SHA)
        path.rename(changed)
        exact.rename(path)
        self.order.action("resume-queue")
        spec.receive(self.order, False)

    def test_budget_counts_skill_and_retains_order(self):
        control = Order(self.install, "pending")
        control.queue(prepare(control), self.release)
        spec.allow(control)
        size = spec.receive(control, False)["request_bytes"]
        self.queue(size - 1)
        spec.allow(self.order)
        result = self.deliver()
        self.assertIn(f"至少需要 {size} 字节", result["rejected"])
        self.waiting()
        self.assertEqual(
            (self.order.home / "reading/context.txt").read_bytes(),
            (control.home / "reading/context.txt").read_bytes(),
        )

    def test_synthetic_host_evidence_gate_and_restart(self):
        result = self.order._process(
            "from verification.translation_skills05 import simulation;simulation()",
            [],
            prepare(self.order),
        )
        self.assertTrue(result["simulated"])
        self.assertEqual(result["phase"], "review")
        for kind in ("stored", "native_receipt_verified", "skill_loaded", "verified"):
            self.assertEqual(result["events"].count(kind), 1)
        self.assertFalse({"decision", "merged"}.intersection(result["events"]))

    def test_candidate_and_host_receipt_are_separate(self):
        self.queue()
        spec.allow(self.order)
        reply = spec.receive(self.order, False)
        previous = self.order.bound["skill"]
        self.assertEqual(self.order.action("correct"), "claimed")
        corrected = self.order.action("confirm", token=reply["token"], ack=reply["ack"])
        current = self.order.action("bound")["skill"]
        self.assertEqual(current["attempt"], corrected["correction"]["attempt"])
        self.assertNotEqual(previous["attempt"], current["attempt"])
        self.assertNotEqual(previous["work"], current["work"])
        answer = self.order.answer(encode(proposal()).encode())
        answer["attempt"] = current["attempt"]
        token = corrected["submit_token"]
        spoofed = dict(answer, skill=dict(current, load="loaded"))
        self.assertIn("参数不符合", self.order.submit(spoofed, token)["rejected"])
        self.assertEqual(self.order.submit(answer, token)["status"], "stored")
        self.assertEqual(self.order.submit(answer, token)["status"], "duplicate")
        self.assertIn("未验证加载", self.order.action("offline-verify")["rejected"])
        state = self.order.action("readback")
        self.assertEqual(state["phase"], "submitted")
        self.assertEqual(self.order.action("bound")["skill"]["load"], "unverified")
        self.check_observer(previous, current)

    def check_observer(self, previous, current):
        # Pure comparison of synthetic records. Never provide native_link to a broker.
        turn = "simulated-turn"
        binding = dict(
            host=current["host"],
            thread=current["thread"],
            skill=current,
            native_link=dict(turn=turn),
        )
        with self.assertRaisesRegex(ValueError, "独立凭据"):
            skills.observation(binding, turn, None)
        expected = dict(current, turn=turn, load="loaded")
        raw = b"synthetic host load record"
        for bad in (None, expected, skills.HostLoad(expected, b"")):
            with self.assertRaisesRegex(ValueError, "未验证加载"):
                skills.observation(binding, turn, lambda *_: bad)
        for invalid in (
            None,
            dict(load="loaded"),
            dict(previous, turn=turn, load="loaded"),
            *(dict(expected, **{key: "wrong"}) for key in expected),
        ):
            with self.assertRaisesRegex(ValueError, "未验证加载"):
                skills.observation(binding, turn, lambda *_: skills.HostLoad(invalid, raw))

        def observer(host, thread, observed_turn):
            self.assertEqual(
                (host, thread, observed_turn), (current["host"], current["thread"], turn)
            )
            return skills.HostLoad(expected, raw)

        self.assertEqual(
            skills.observation(binding, turn, observer),
            dict(expected, record_sha256=sha256(raw).hexdigest()),
        )
