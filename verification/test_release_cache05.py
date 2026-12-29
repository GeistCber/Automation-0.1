"""Recover only retained, entirely absent external releases in a disposable installation."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from hashlib import sha256
import os
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from automation import catalog, draft, plugins
from jobs.registry import adapter_for
from kernel03.graph import digest, encode, load
from pull05 import packages
from verification import test_edition_restart05 as spec, test_stock_plugin05 as stock
from verification.compare_release05 import copy_checkout
from verification.test_plugins05 import EXAMPLE, V1, V2, choose, fixture


FIRST = "1.0.1"
ASSET = "skills/review/SKILL.md"


def contents(folder):
    return {p.relative_to(folder): p.read_bytes() for p in folder.rglob("*") if p.is_file()}


def restored(business):
    return [e["version"] for e in catalog.history(business) if e["action"] == "restored"]


class ReleaseCacheTests(TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(TemporaryDirectory())).resolve()
        checkout = self.root / "checkout"
        copy_checkout(checkout)
        stack.enter_context(patch.object(packages, "CODE_ROOT", checkout))
        stack.enter_context(patch.object(packages, "PACKAGE_ROOT", checkout / "extensions"))
        stack.enter_context(patch.object(spec, "ROOT", checkout))

    def install(self, version=FIRST):
        source = self.root / version
        if version == FIRST:
            draft.create("edition", V1, FIRST, source)
        else:
            shutil.copytree(EXAMPLE, source)
        # This test-only asset has significant CRLF bytes; it is never added to the prompt.
        content = f"offline fixture {version}\r\n".encode()
        asset = source / ASSET
        asset.parent.mkdir(parents=True)
        asset.write_bytes(content)
        manifest = load(source / "manifest.json")
        manifest["skills"] = {ASSET: sha256(content).hexdigest()}
        (source / "manifest.json").write_bytes(encode(manifest).encode())
        expected = digest(manifest)
        catalog.install(source, expected)
        choose("select", version, expected)
        source.rename(self.root / ("no-source-" + version))
        return catalog.verify("edition", version)[0], expected

    def test_two_implementations_restore_independently_after_switch_and_disable(self):
        first, pin1 = self.install()
        first_bytes = contents(first)
        with fixture() as a:
            with plugins.registered():
                a.first = a.schedule()
            first.rename(self.root / "lost-at-enqueue")
            second, pin2 = self.install(V2)
            second_bytes = contents(second)
            self.assertNotEqual(first_bytes[Path(ASSET)], second_bytes[Path(ASSET)])
            self.assertFalse(first.exists())
            with plugins.registered():
                a.deliver(a.first)
                self.assertEqual(contents(first), first_bytes)
                key, data = a.claim_confirm()
            first.rename(self.root / "lost-after-claim")
            with fixture() as b, plugins.registered():
                b.first = b.schedule()
                b.deliver(b.first)
                second.rename(self.root / "lost-before-claim")
                catalog.select("edition", None, None)
                b.cli("rules", "bound", "--event", b.first, error="缺失")
                self.assertFalse(second.exists())
                token, reply = b.claim_confirm()
                self.assertEqual(contents(second), second_bytes)
                self.assertFalse(first.exists())
                wrong = spec.answer_from_prompt(reply)
                wrong["rows"][0]["note"] += "本段待修订"
                b.agent("submit", token=token, answer=wrong, error="本段待修订")
                b.submit(token, spec.answer_from_prompt(reply))
                self.assertEqual(
                    b.cli("rules", "bound", "--event", b.first)["binding"]["digest"], pin2
                )
            answer = spec.answer_from_prompt(data)
            answer["rows"][0]["note"] += "本段待修订"
            a.submit(key, answer)
            self.assertEqual(a.cli("rules", "bound", "--event", a.first)["binding"]["digest"], pin1)
            self.assertEqual(contents(first), first_bytes)
            self.assertEqual(restored("edition"), [FIRST, V2, FIRST])
            self.assertIsNone(catalog.records()["edition"]["default"])

    def test_standalone_interface_preview_does_not_republish_on_read(self):
        task = stock.StockPluginTests()
        self.addCleanup(task.doCleanups)
        task.setUp()
        task.cli("rules", "install", "--source", task.source, "--expected", stock.EXPECTED)
        task.cli(
            "rules",
            "select",
            "--business",
            stock.NAME,
            "--version",
            stock.VERSION,
            "--expected",
            stock.EXPECTED,
        )
        task.cli("plan", "install", "--definition", task.plan)
        task.cli("plan", "bind", "--host", "codex", "--thread", stock.FIRST)
        task.event = task.schedule("check-cache")["event"]
        task.cli("rules", "disable", "--business", stock.NAME)
        folder = task.client / "extensions" / stock.NAME / stock.VERSION
        original = contents(folder)
        folder.rename(self.root / "lost-standalone")
        task.cli("scheduler", "show", "--event", task.event)
        self.assertFalse(folder.exists())
        task.cli("scheduler", "presence", "--target", stock.FIRST, "--state", "online")
        task.cli("scheduler", "run")
        task.cli("relay", "deliver", "--event", task.event, "--remaining", "80")
        self.assertEqual(contents(folder), original)
        task.count_snapshot()
        task.schedule("new", error="停用")

    def test_unused_or_withdrawn_version_cannot_be_revived(self):
        folder, pin = self.install()
        missing = folder.rename(self.root / "unused")
        with plugins.registered(), self.assertRaises(packages.Unavailable):
            packages.bind(adapter_for("edition"), {})
        self.assertFalse(folder.exists())
        catalog.select("edition", None, None)
        missing.rename(folder)
        catalog.remove("edition", FIRST, pin)
        with catalog._database() as db:
            self.assertIsNone(
                db.execute("SELECT 1 FROM release_cache WHERE hash=?", (pin,)).fetchone()
            )
        with self.assertRaises(ValueError):
            catalog.restore("edition", FIRST, pin)
        self.assertFalse(folder.exists())
        self.assertEqual(restored("edition"), [])

    def test_damaged_dependency_partial_directory_and_link_are_never_repaired(self):
        folder, expected = self.install()
        with plugins.registered():
            pin = packages.bind(adapter_for("edition"), {})
            changed = folder / ASSET
            changed.write_bytes(b"unapproved")
            with self.assertRaises(packages.Unavailable):
                packages.bind(adapter_for("edition"), {}, pin)
            self.assertEqual(changed.read_bytes(), b"unapproved")
            changed.rename(self.root / "missing-asset")
            with self.assertRaises(packages.Unavailable):
                packages.bind(adapter_for("edition"), {}, pin)
            self.assertFalse(changed.exists())
            moved = folder.rename(self.root / "untrusted")
            folder.mkdir()
            with self.assertRaises(packages.Unavailable):
                packages.bind(adapter_for("edition"), {}, pin)
            self.assertEqual(list(folder.iterdir()), [])
            folder.rename(self.root / "empty")
            os.link(moved / "plugin.py", folder)
            with self.assertRaises((OSError, ValueError)):
                catalog.restore("edition", FIRST, expected)
            self.assertTrue(folder.samefile(moved / "plugin.py"))
            self.assertEqual(restored("edition"), [])

    def test_corrupt_cache_or_removed_registration_blocks_original_binding(self):
        folder, expected = self.install()
        with plugins.registered():
            pin = packages.bind(adapter_for("edition"), {})
            folder.rename(self.root / "lost")
            with catalog._database(write=True) as db:
                db.execute(
                    "UPDATE release_cache SET body=? WHERE hash=? AND path=?",
                    (b"tampered", expected, ASSET),
                )
            with self.assertRaises(packages.Unavailable):
                packages.bind(adapter_for("edition"), {}, pin)
            self.assertFalse(folder.exists())
            catalog.select("edition", None, None)
            with catalog._database(write=True) as db:
                db.execute(
                    "UPDATE release_cache SET body=? WHERE hash=? AND path=?",
                    ((self.root / "lost" / ASSET).read_bytes(), expected, ASSET),
                )
                db.execute("DELETE FROM releases WHERE hash=?", (expected,))
            with self.assertRaises(packages.Unavailable):
                packages.bind(adapter_for("edition"), {}, pin)
            self.assertFalse(folder.exists())
            self.assertEqual(restored("edition"), [])

    def test_concurrent_recovery_publishes_once_and_legacy_install_can_backfill(self):
        folder, _ = self.install()
        original = contents(folder)
        with catalog._database(write=True) as db:
            db.execute("DROP TABLE release_cache")  # pre-cache installation
        with plugins.registered():
            pin = packages.bind(adapter_for("edition"), {})
            folder.rename(self.root / "lost")

            def bind(_):
                return packages.bind(adapter_for("edition"), {}, pin)

            with ThreadPoolExecutor(max_workers=2) as workers:
                self.assertEqual(list(workers.map(bind, range(2))), [pin, pin])
        self.assertEqual(contents(folder), original)
        self.assertEqual(restored("edition"), [FIRST])

    def test_publish_error_leaves_audit_and_no_partial_release_then_retries(self):
        folder, expected = self.install()
        with plugins.registered():
            pin = packages.bind(adapter_for("edition"), {})
            folder.rename(self.root / "displaced")
            with patch.object(Path, "rename", side_effect=OSError("simulated publish failure")):
                with self.assertRaises(packages.Unavailable):
                    packages.bind(adapter_for("edition"), {}, pin)
            self.assertFalse(folder.exists())
            last = catalog.history("edition")[-1]
            self.assertEqual((last["action"], last["digest"]), ("restore_checked", expected))
            self.assertEqual(restored("edition"), [])
            self.assertEqual(packages.bind(adapter_for("edition"), {}, pin), pin)
            self.assertEqual(restored("edition"), [FIRST])
