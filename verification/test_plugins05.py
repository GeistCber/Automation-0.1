"""Interleave two real local ledgers and fresh CLI processes. No host or library access."""

from contextlib import closing, contextmanager, ExitStack
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from automation import catalog, plugins, rules
from jobs.compatibility import BUILTIN
from kernel03.graph import digest
from pull05 import packages
from pull05.broker import Broker
from pull05.scheduler import Scheduler
from verification import test_edition_restart05 as spec
from verification.compare_release05 import copy_checkout


V1 = "1.0.0"
V2 = "2.0.0"
EXAMPLE = Path(__file__).parent / "release_samples" / "book-translation" / V2
EXAMPLE_HASH = "e3a0d397941d7a57ef4fdadb9d0e48b0bf55f76f3710ccdeb615a8a410d1ed2b"


@contextmanager
def fixture():
    test = spec.EditionRestartTests()
    try:
        test.setUp()
        yield test
    finally:
        test.doCleanups()


def choose(action, version, expected):
    return rules.main(
        [action, "--business", "edition", "--version", version, "--expected", expected]
    )


class ReleaseIsolationTests(TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(TemporaryDirectory())).resolve()
        install = self.root / "checkout"
        copy_checkout(install)
        stack.enter_context(patch.object(packages, "CODE_ROOT", install))
        stack.enter_context(patch.object(packages, "PACKAGE_ROOT", install / "extensions"))
        stack.enter_context(patch.object(spec, "ROOT", install))
        self.prompt = catalog.verify("edition", V1)[1]["prompt"]

    def check_pin(self, task, event, version, expected):
        trace = task.cli("rules", "bound", "--event", event)
        self.assertEqual(trace["binding"]["digest"], expected)
        self.assertEqual(trace["binding"]["version"], version)
        self.assertEqual(Path(trace["path"]), packages.PACKAGE_ROOT / BUILTIN.name / version)
        self.assertNotIn("token", trace)
        with closing(Broker(task.home, event)) as broker:
            broker.ensure_package()
            pin = broker.seed["package05"]
            self.assertEqual((pin["version"], pin["digest"]), (version, expected))
            self.assertEqual(pin["policy"], digest(broker.rules))
            self.assertEqual(trace["request"], digest(broker.rt.state()["facts"]["request"]))
            self.assertEqual(trace["receipt"], broker.meta().get("merged"))
            impl = broker.adapter.validate.__code__.co_filename
            if version == V2:
                self.assertEqual(
                    Path(impl), packages.PACKAGE_ROOT / BUILTIN.name / V2 / "plugin.py"
                )
            else:
                self.assertEqual(Path(impl).name, "adapter.py")
            self.assertEqual(
                broker.rt.state()["facts"]["request"]["prompt"].split("\n")[0], self.prompt
            )

    def test_disable_before_first_external_install_preserves_replay(self):
        with fixture() as task:
            task.first = task.schedule()
            rules.main(["disable", "--business", "edition"])
            with plugins.registered():
                self.assertEqual(task.schedule(), task.first)
                with self.assertRaisesRegex(packages.Unavailable, "停用"):
                    spec.relay.schedule(
                        task.home,
                        "new",
                        task.definition["name"],
                        "codex",
                        spec.sim.TARGET,
                        "external",
                    )
            choose("rollback", V1, BUILTIN.approved[V1])
            self.assertEqual(rules.main(["list"])["edition"]["default"], V1)

    def test_two_versions_in_one_installation_interleaved_and_restarted(self):
        with fixture() as a:
            a.first = a.schedule()  # V1 pending before publishing V2
            catalog.install(EXAMPLE, EXAMPLE_HASH)
            choose("select", V2, EXAMPLE_HASH)
            with plugins.registered():
                a.deliver(a.first)
                token, reply = a.claim_confirm()
                self.check_pin(a, a.first, V1, BUILTIN.approved[V1])
                with fixture() as b:
                    b.first = b.schedule()
                    b.deliver(b.first)
                    key, data = b.claim_confirm()
                    self.check_pin(b, b.first, V2, EXAMPLE_HASH)
                    self.assertEqual(reply["work"].split("\n")[0], data["work"].split("\n")[0])
                    choose("rollback", V1, BUILTIN.approved[V1])
                    bad = spec.answer_from_prompt(data)
                    bad["rows"][0]["note"] += "本段待修订"
                    b.agent("submit", token=key, answer=bad, error="本段待修订")
                    good = spec.answer_from_prompt(data)
                    saved = b.submit(key, good)
                    b.pause(key, good)
                    self.assertEqual(b.control("resume")["phase"], "submitted")
                    child = b.approve_close(good, saved)["next"]
                    parent = dict(
                        event=b.first,
                        host=b.host,
                        batch=good["batch"],
                        candidate=digest(good),
                        last_paragraph=good["rows"][-1]["translation"],
                    )
                    with Scheduler(b.home) as queue:
                        parent["receipt"] = queue.get(child)["payload"]["receipt"]
                    with plugins.registered():
                        b.second_batch(child, parent, interrupt=True)
                        self.check_pin(b, child, V2, EXAMPLE_HASH)
                with self.assertRaises(ValueError):
                    catalog.remove("edition", V2, EXAMPLE_HASH)
                choose("select", V2, EXAMPLE_HASH)
                old = spec.answer_from_prompt(reply)
                old["rows"][0]["note"] += "本段待修订"
                saved = a.submit(token, old)
                first = a.approve_close(old, saved)
                parent = dict(
                    event=a.first,
                    host=a.host,
                    batch=old["batch"],
                    candidate=digest(old),
                    receipt=first["receipt"],
                    last_paragraph=old["rows"][-1]["translation"],
                )
                a.second_batch(first["next"], parent, interrupt=True)
                self.check_pin(a, first["next"], V1, BUILTIN.approved[V1])

    def draft(self, version, prompt):
        file = self.root / (version + ".txt")
        file.write_bytes(prompt.encode("utf-8"))
        folder = self.root / version
        draft = rules.main(
            [
                "draft",
                "--business",
                "edition",
                "--version",
                version,
                "--from-version",
                V1,
                "--prompt-file",
                str(file),
                "--dest",
                str(folder),
            ]
        )
        self.assertEqual(draft["manifest"]["prompt"], prompt)
        self.assertEqual(draft["manifest"]["skills"], {})
        diff = rules.main(
            ["diff", "--business", "edition", "--from-version", V1, "--source", str(folder)]
        )
        self.assertEqual(diff["prompt_changed"], self.prompt != prompt)
        self.assertEqual(diff["proposed"], draft["digest"])
        self.assertTrue(
            all(
                path.startswith("extensions/book-translation/" + version + "/")
                for path in draft["manifest"]["code"]
            )
        )
        catalog.install(folder, draft["digest"])
        choose("select", version, draft["digest"])
        return draft["digest"]

    def test_bundled_original_rules_keep_exact_wire_and_merge_across_batches(self):
        version = "1.0.1"
        pin = self.draft(version, self.prompt)
        with fixture() as task, plugins.registered():
            task.first = task.schedule()
            child, parent = task.first_batch(interrupt=True)
            catalog.select("edition", None, None)
            with plugins.registered():
                task.second_batch(child, parent, interrupt=True)
                self.check_pin(task, child, version, pin)
                with closing(Broker(task.home, child)) as b:
                    b.ensure_package()
                    folder = packages.PACKAGE_ROOT / BUILTIN.name / version
                    self.assertEqual(
                        Path(b.adapter.validate.__code__.co_filename), folder / "adapter.py"
                    )
                    self.assertEqual(
                        Path(b.adapter.bound_job.output.__file__), folder / "memory.py"
                    )
                    self.assertEqual(Path(b.adapter.reviewer.__file__), folder / "review.py")

    def test_explicit_prompt_edit_and_unavailable_package_do_not_fall_back(self):
        for number, changed in enumerate((self.prompt + " ", self.prompt.replace("。", "！", 1))):
            version = f"1.1.{number}"
            with self.subTest(version=version), fixture() as task:
                pin = self.draft(version, changed)
                with plugins.registered():
                    task.first = task.schedule()
                    task.deliver(task.first)
                    with closing(Broker(task.home, task.first)) as b:
                        b.ensure_package()
                        stored = b.rt.state()["facts"]["request"]["prompt"]
                        self.assertEqual(stored.split("\n")[0].encode(), changed.encode())
                        self.assertEqual(b.seed["package05"]["digest"], pin)
                    with patch.object(spec, "RULES_DIGEST", sha256(changed.encode()).hexdigest()):
                        key, reply = task.claim_confirm()
                    self.assertEqual(reply["work"].encode(), stored.encode())
                    choose("rollback", V1, BUILTIN.approved[V1])
                    path = packages.PACKAGE_ROOT / BUILTIN.name / version / "memory.py"
                    hidden = path.rename(self.root / (version + "-held"))
                    task.agent(
                        "submit",
                        token=key,
                        answer=spec.answer_from_prompt(reply),
                        error="扩展不可用",
                    )
                    with closing(Broker(task.home, task.first)) as b:
                        self.assertNotIn("candidate", b.meta())
                        self.assertEqual(b.seed["package05"]["digest"], pin)
                    hidden.rename(path)
                    with Scheduler(task.home) as queue:
                        self.assertEqual(queue.get(task.first)["hold"], "wait")
                        queue.resume(task.definition["name"], "已复核原安装与绑定")
                    task.submit(key, spec.answer_from_prompt(reply))
