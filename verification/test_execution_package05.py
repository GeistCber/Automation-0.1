"""Release selection on a private copy of the edition queue, package and host logs."""

from contextlib import ExitStack, closing
from dataclasses import replace
from hashlib import sha256
import shutil
from unittest import TestCase
from unittest.mock import patch

from jobs.edition.adapter import Edition
from kernel03.graph import digest, encode, load
from pull05 import packages, plan
from pull05.broker import Broker
from pull05.scheduler import Scheduler
from verification import test_edition_restart05 as edition


class ExecutionPackageTests(TestCase):
    def setUp(self):
        self.flow = t = edition.EditionRestartTests()
        self.addCleanup(t.doCleanups)
        t.setUp()
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        root = t.client / "extensions"
        release = Edition.catalog.name + "/1.0.0"
        self.directory = shutil.copytree(packages.PACKAGE_ROOT / release, root / release)
        self.stack.enter_context(patch.object(packages, "PACKAGE_ROOT", root))
        self.original = load(self.directory / "manifest.json")
        self.assertEqual(digest(self.original), Edition.catalog.approved["1.0.0"])
        self.assertEqual(sha256(self.original["prompt"].encode()).hexdigest(), edition.RULES_DIGEST)

    def promote(self, *, punctuation=False, skill=False):
        # One observable byte of prompt drift. Only the test catalog approves this release.
        prompt = self.original["prompt"]
        changed = prompt.replace("。", "！", 1) if punctuation else prompt + " "
        new = {**self.original, "version": "2.0.0", "prompt": changed}
        folder = shutil.copytree(self.directory, self.directory.with_name(new["version"]))
        if skill:
            self.assertEqual(self.original["skills"], {})
            content = b"Synthetic dependency for offline testing only."
            (folder / "SKILL.md").write_bytes(content)
            new["skills"] = {"SKILL.md": sha256(content).hexdigest()}
        (folder / "manifest.json").write_text(encode(new), encoding="utf-8")
        approved = {**Edition.catalog.approved, new["version"]: digest(new)}
        catalog = replace(Edition.catalog, default=new["version"], approved=approved)
        self.stack.enter_context(patch.object(Edition, "catalog", catalog))
        return new

    def check_release(self, event, manifest):
        with closing(Broker(self.flow.home, event)) as b:
            pin = b.seed["package05"]
            self.assertEqual(pin["version"], manifest["version"])
            self.assertEqual(pin["digest"], digest(manifest))
            source = b.seed["fixed"]["source"]
            body = encode({**source, "batch": source["batch"]["id"]})
            expected = manifest["prompt"] + "\n" + body
            self.assertEqual(b.rt.state()["facts"]["request"]["prompt"].encode(), expected.encode())

    def test_waiting_root_and_its_future_successor_keep_the_original_release(self):
        t = self.flow
        t.first = t.schedule()
        self.promote()
        self.assertEqual(t.schedule(), t.first)
        # Child processes use the installed V1. The parent creates and delivers both jobs
        # under the new default, and the fixture checks both complete wire payloads.
        child, parent = t.first_batch(interrupt=False)
        self.check_release(t.first, self.original)
        t.second_batch(child, parent, interrupt=False)
        self.check_release(child, self.original)

    def test_upgrade_between_batches_keeps_approved_paragraph_and_old_rules(self):
        t = self.flow
        t.first = t.schedule()
        child, parent = t.first_batch(interrupt=False)
        self.promote(punctuation=True)
        t.deliver(child)
        self.check_release(child, self.original)
        with closing(Broker(t.home, child)) as b:
            self.assertEqual(b.seed["predecessor"], parent)
            self.assertEqual(b.seed["fixed"]["source"]["previous"], parent["last_paragraph"])

    def test_new_root_uses_approved_new_release(self):
        t = self.flow
        new = self.promote()
        t.first = t.schedule()
        t.deliver(t.first)
        self.check_release(t.first, new)

    def test_plan_upgrade_cannot_change_pending_scope_or_grants(self):
        t = self.flow
        t.first = t.schedule()
        changed = {
            **t.definition,
            "version": 2,
            "limits": {**t.definition["limits"], "max_claims": 1},
            "reserve_percent": 99,
        }
        plan.install(t.home, changed, expected=digest(t.definition))
        t.deliver(t.first)
        with closing(Broker(t.home, t.first)) as broker:
            self.assertEqual(broker.seed["definition05"], t.definition)
            self.assertEqual(broker.rules["max_claims"], 3)

    def check_wait(self, dependency=None):
        t = self.flow
        before = t.codex.read_bytes()
        with self.assertRaisesRegex(ValueError, "扩展") as failure:
            t.deliver(t.first)
        if dependency:
            self.assertIn(dependency, str(failure.exception))
        with Scheduler(t.home) as queue:
            row = queue.get(t.first)
            self.assertEqual(row["hold"], "wait")
            self.assertIsNone(row["child"])
            self.assertIsNone(row["decision"])
        self.assertEqual(t.codex.read_bytes(), before)
        t.signal.assert_not_called()

    def test_missing_release_does_not_fall_forward_or_resume_on_restore(self):
        t = self.flow
        t.first = t.schedule()
        self.promote()
        hidden = self.directory.rename(self.directory.with_name("offline"))
        self.check_wait()
        hidden.rename(self.directory)
        with Scheduler(t.home) as queue:
            self.assertEqual(queue.get(t.first)["hold"], "wait")
            queue.resume(t.definition["name"], "已恢复原版，允许继续")
        t.deliver(t.first)
        self.check_release(t.first, self.original)

    def test_unapproved_prompt_change_stops_before_delivery(self):
        self.flow.first = self.flow.schedule()
        edited = {**self.original, "prompt": self.original["prompt"] + " "}
        (self.directory / "manifest.json").write_text(encode(edited), encoding="utf-8")
        self.check_wait()

    def test_correction_never_promotes_and_missing_release_blocks_existing_permit(self):
        t = self.flow
        t.first = t.schedule()
        t.deliver(t.first)
        token, before = t.claim_confirm()
        self.promote()
        with closing(Broker(t.home, t.first)) as b:
            ack = b.meta()["ack"]
            b.control("correct", text="重新核查译注")

            def command(name, key, **kwargs):
                args = dict(event=t.first, token=key, **kwargs)
                return b.handle(name, args, "codex", edition.sim.TARGET)

            changed = command("confirm", token, ack=ack)
            self.assertEqual(changed["work"].split("\n")[0], before["work"].split("\n")[0])
            self.assertEqual(b.seed["package05"]["version"], "1.0.0")
            key = changed["submit_token"]
            answer = edition.answer_from_prompt(changed)
            hidden = self.directory.rename(self.directory.with_name("offline"))
            with self.assertRaisesRegex(packages.Unavailable, "扩展"):
                command("submit", key, answer=answer)
            self.assertNotIn("candidate", b.meta())
            hidden.rename(self.directory)
            with self.assertRaisesRegex(ValueError, "调度已暂停"):
                command("submit", key, answer=answer)
            with Scheduler(t.home) as queue:
                queue.resume(t.definition["name"], "已核对同一代次和原材料")
            self.assertEqual(command("submit", key, answer=answer)["status"], "stored")
            self.assertEqual(command("submit", key, answer=answer)["status"], "duplicate")

    def test_changed_skill_stops_before_delivery(self):
        self.promote(skill=True)
        self.flow.first = self.flow.schedule()
        skill = "SKILL.md"
        path = self.directory.with_name("2.0.0") / skill
        path.write_bytes(path.read_bytes() + b" ")
        self.check_wait(skill)

    def check_code_drift(self, name, function):
        t = self.flow
        t.first = t.schedule()
        root = t.client / "installed"
        self.assertIn(name, self.original["code"])
        for relative in self.original["code"]:
            path = (root / relative).resolve()
            self.assertTrue(path.is_relative_to(root))
            path.parent.mkdir(exist_ok=True, parents=True)
            shutil.copyfile(packages.CODE_ROOT / relative, path)
        path = root / name
        original = path.read_bytes()
        marker = f"def {function}(".encode()
        self.assertIn(marker, original)
        path.write_bytes(original.replace(marker, f"def {function}_changed(".encode(), 1))
        with patch.object(packages, "CODE_ROOT", root):
            self.check_wait(name)

    def test_renderer_change(self):
        self.check_code_drift("jobs/edition/adapter.py", "prepare")

    def test_validation_change(self):
        self.check_code_drift("jobs/edition/adapter.py", "validate")

    def test_merge_change(self):
        self.check_code_drift("pull05/ownership.py", "merge")

    def test_runtime_upgrade_requires_the_entire_reviewed_set(self):
        from pull05.runtime_compat import installed_code

        original = self.original["code"]
        current = installed_code(original)
        self.assertEqual(current["jobs/edition/adapter.py"], original["jobs/edition/adapter.py"])
        self.assertNotEqual(current["pull05/broker.py"], original["pull05/broker.py"])
        other = dict(original, extra="unknown")
        self.assertEqual(installed_code(other), other)
        root = self.flow.client / "runtime"
        source = packages.CODE_ROOT
        for name in current:
            path = root / name
            path.parent.mkdir(exist_ok=True, parents=True)
            shutil.copyfile(packages.CODE_ROOT / name, path)
        with patch.object(packages, "CODE_ROOT", root):
            packages.bind(Edition(), {})
            for name in (
                "pull05/broker.py",
                "pull05/material.py",
                "pull05/publication.py",
                "pull05/bridge.py",
                "pull05/scheduler.py",
                "pull05/skills.py",
                "pull05/relay.py",
                "pull05/queued_flow.py",
            ):
                path = root / name
                with self.subTest(dependency=name):
                    try:
                        shutil.copyfile(root / "pull05" / "plan.py", path)
                        with self.assertRaisesRegex(packages.Unavailable, name):
                            packages.bind(Edition(), {})
                    finally:
                        shutil.copyfile(source / name, path)
