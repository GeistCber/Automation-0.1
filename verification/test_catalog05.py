"""Catalog experiments on dedicated temporary trees. Plugins must never be imported."""

from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from automation import catalog
from jobs.compatibility import BUSINESS, BUILTIN
from kernel03.graph import digest, encode, load
from pull05 import packages
from pull05.runtime_compat import installed_code


def fingerprint(data):
    return sha256(data).hexdigest()


def _interrupt():
    """Crash just after the real filesystem operation, skipping Python cleanup and rollback."""
    app, src, pin, step = sys.argv[2:]
    packages.CODE_ROOT = Path(app)
    packages.PACKAGE_ROOT = packages.CODE_ROOT / "extensions"
    withdraw = packages.PACKAGE_ROOT / ".local05" / ("withdraw-" + pin)
    rename, unlink = Path.rename, Path.unlink

    def moved(path, target):
        result = rename(path, target)
        if (step == "publish" and path.name == "ready") or (
            step == "withdraw" and target == withdraw
        ):
            os._exit(73)
        return result

    def deleted(path, **kw):
        unlink(path, **kw)
        if step == "discard" and path.is_relative_to(withdraw):
            os._exit(73)

    with patch.object(Path, "rename", moved), patch.object(Path, "unlink", deleted):
        if step == "publish":
            catalog.install(Path(src), pin)
        else:
            catalog.remove("count", "1.0.0", pin)


class FileValidationTests(TestCase):
    def test_release_checks_work_without_catalog_or_plugin_loader(self):
        code = """
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
for module in ("automation.catalog", "automation.plugins", "automation.rules"):
    sys.modules[module] = None
from automation.releases.files import checked_files
from kernel03.graph import load
folder = Path(sys.argv[1]) / "verification/release_samples/stock-check/1.0.0"
names = checked_files(folder, load(folder / "manifest.json"))
assert names == {"manifest.json", "plugin.py", "flow.json"}
"""
        with TemporaryDirectory() as tmp:
            subprocess.run(
                [sys.executable, "-B", "-I", "-S", "-c", code, packages.CODE_ROOT],
                cwd=tmp,
                check=True,
                timeout=20,
            )

    def test_existing_imports_use_the_same_implementation(self):
        from automation import draft
        from automation.releases import files
        from automation.releases.draft import create

        self.assertIs(draft.create, create)
        self.assertIs(catalog._assets, files.declared_assets)
        self.assertIs(catalog._independent, files.check_path)
        self.assertIs(catalog._checked_files, files.checked_files)


class CatalogTests(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.original = packages.CODE_ROOT
        self.app = self.root / "application"
        self.installed = self.app / "extensions"
        self.installed.mkdir(parents=True)
        for key, path in (("PACKAGE_ROOT", self.installed), ("CODE_ROOT", self.app)):
            p = patch.object(packages, key, path)
            p.start()
            self.addCleanup(p.stop)
        self.src = self.root / "source"
        self.src.mkdir()
        self.inputs = {
            "plugin.py": b"raise RuntimeError('installation must not import me')\r\n",
            "stages/flow.json": encode(
                dict(
                    id="demo",
                    version=1,
                    start="done",
                    states={"done": {"label": "结束", "final": True}},
                    edges=[],
                )
            ).encode(),
            "docs/SKILL.md": b"offline fixture\r\n",
        }
        for filename, data in self.inputs.items():
            path = self.src / filename
            path.parent.mkdir(exist_ok=True)
            path.write_bytes(data)
        self.manifest = self.release()
        self.pin = self.write(self.manifest)

    def release(self, version="1.0.0", name="count-demo", business="count"):
        prefix = f"extensions/{name}/{version}/"
        return {
            "id": name,
            "business": business,
            "version": version,
            "prompt": "合成盘点",
            "interface": "pull05/1",
            "flow": "stages/flow.json",
            "code": {
                prefix + k: fingerprint(v.replace(b"\r\n", b"\n"))
                for k, v in self.inputs.items()
                if k != "docs/SKILL.md"
            },
            "skills": {"docs/SKILL.md": fingerprint(self.inputs["docs/SKILL.md"])},
        }

    def write(self, manifest):
        (self.src / "manifest.json").write_bytes(encode(manifest).encode())
        return digest(manifest)

    def crash(self, step):
        proc = subprocess.run(
            [
                sys.executable,
                "-I",
                "-S",
                "-B",
                "-X",
                "utf8",
                "-c",
                "import sys; sys.path.insert(0, sys.argv[1]); "
                "from verification.test_catalog05 import _interrupt; _interrupt()",
                self.original,
                self.app,
                self.src,
                self.pin,
                step,
            ],
            cwd=self.root,
            timeout=20,
            capture_output=True,
        )
        self.assertEqual(proc.returncode, 73, proc.stderr.decode("utf-8"))

    def test_inspection_is_read_only_and_confers_no_approval(self):
        self.assertEqual(catalog.inspect(self.src), (self.manifest, self.pin))
        with self.assertRaises(ValueError):
            catalog.install(self.src, None)
        with self.assertRaises(ValueError):
            catalog.select("count", "1.0.0", self.pin)
        (self.src / "plugin.py").write_bytes(b"unapproved revision")
        with self.assertRaises(ValueError):
            catalog.inspect(self.src)
        self.assertFalse((self.installed / ".local05").exists())

    def test_inspection_never_reads_a_linked_manifest(self):
        os.link(self.src / "manifest.json", self.root / "linked.json")
        with patch.object(catalog, "load") as parser:
            with self.assertRaises(ValueError):
                catalog.inspect(self.src)
            parser.assert_not_called()

    def test_install_verify_disable_and_rollback_are_independent(self):
        self.assertEqual(catalog.records(), {})
        self.assertEqual(catalog.history("count"), [])
        self.assertFalse((self.installed / ".local05").exists())
        self.assertIsNone(catalog.install(self.src, self.pin)["default"])
        self.assertEqual(catalog.install(self.src, self.pin)["status"], "unchanged")
        path, m = catalog.verify("count", "1.0.0")
        self.assertEqual(m, self.manifest)
        self.assertEqual(path, self.installed / "count-demo" / "1.0.0")
        catalog.select("count", "1.0.0", self.pin)
        second = self.write(self.release("2.0.0"))
        self.assertEqual(catalog.install(self.src, second)["default"], "1.0.0")
        with self.assertRaises(ValueError):
            catalog.select("count", "2.0.0", self.pin)
        self.assertEqual(catalog.records()["count"]["default"], "1.0.0")
        catalog.select("count", "2.0.0", second)
        catalog.select("count", "1.0.0", self.pin)
        self.assertEqual(catalog.select("count", None, None)["status"], "disabled")
        self.assertEqual(
            catalog.records(),
            {
                "count": {
                    "id": "count-demo",
                    "default": None,
                    "approved": {"1.0.0": self.pin, "2.0.0": second},
                }
            },
        )
        (self.src / "plugin.py").write_bytes(b"unrelated source edit")
        self.assertEqual(catalog.verify("count", "1.0.0"), (path, m))
        self.assertEqual(
            [r["action"] for r in catalog.history("count")],
            ["install", "selected", "install", "selected", "selected", "disabled"],
        )

    def test_builtin_edition_fallback_stays_pinned(self):
        self.assertEqual(BUSINESS, "edition")
        old = Path("extensions") / BUILTIN.name / BUILTIN.default / "manifest.json"
        original = load(self.original / old)
        for rel in [old, *installed_code(original["code"])]:
            target = self.app / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(self.original / rel, target)
        v2 = self.write(self.release("2.0.0", BUILTIN.name, "edition"))
        self.assertEqual(catalog.install(self.src, v2)["default"], "1.0.0")
        catalog.select("edition", "2.0.0", v2)
        selected = catalog.select("edition", "1.0.0", digest(original))
        self.assertEqual(selected["digest"], BUILTIN.approved["1.0.0"])
        self.assertEqual(catalog.records()["edition"]["approved"], {"2.0.0": v2})
        with self.assertRaises(ValueError):
            catalog.remove("edition", "1.0.0", digest(original))
        fake = self.write(self.release("1.0.0", BUILTIN.name, "edition"))
        with self.assertRaises(ValueError):
            catalog.install(self.src, fake)
        self.assertEqual(load(self.app / old), original)

    def test_reject_unapproved_versions_conflicting_identity_or_directories(self):
        for expected in ("", None, "0" * 64):
            with self.assertRaises(ValueError):
                catalog.install(self.src, expected)
        self.assertFalse((self.installed / ".local05").exists())
        catalog.install(self.src, self.pin)
        for bad in (
            self.release("2.0.0", "different-id"),
            self.release("2.0.0", business="another"),
            self.release("2.0.0", business="inventory"),
            self.release("2.0.0", BUILTIN.name),
            {**self.manifest, "prompt": "不可覆盖"},
        ):
            with self.assertRaises(ValueError):
                catalog.install(self.src, self.write(bad))
        existing = self.installed / "count-demo" / "2.0.0"
        existing.mkdir()
        marker = existing / "existing.txt"
        marker.write_bytes(b"preserved")
        with self.assertRaises(ValueError):
            catalog.install(self.src, self.write(self.release("2.0.0")))
        self.assertEqual(marker.read_bytes(), b"preserved")
        self.assertEqual(catalog.verify("count", "1.0.0")[1], self.manifest)

    def test_failed_first_copy_leaves_no_release_and_allows_retry(self):
        with patch.object(shutil, "copyfile", side_effect=OSError("copy interrupted")):
            with self.assertRaises(OSError):
                catalog.install(self.src, self.pin)
        self.assertEqual(catalog.records(), {})
        self.assertEqual(catalog.history("count"), [])
        self.assertFalse((self.installed / "count-demo/1.0.0").exists())
        self.assertEqual(catalog.install(self.src, self.pin)["status"], "installed")

    def test_failed_withdrawal_restores_original_release(self):
        catalog.install(self.src, self.pin)
        original = catalog._inspect

        def fail_quarantine(folder, expected):
            if folder.name.startswith("withdraw-"):
                raise OSError("verification interrupted")
            return original(folder, expected)

        with patch.object(catalog, "_inspect", side_effect=fail_quarantine):
            with self.assertRaises(OSError):
                catalog.remove("count", "1.0.0", self.pin)
        self.assertEqual(catalog.verify("count", "1.0.0")[1], self.manifest)
        self.assertEqual([row["action"] for row in catalog.history("count")], ["install"])

    def test_interrupted_publish_requires_same_explicit_retry_and_intact_files(self):
        self.crash("publish")
        target = self.installed / "count-demo" / "1.0.0"
        self.assertEqual(catalog.records(), {})
        self.assertEqual(catalog.history("count"), [])
        self.assertTrue(target.is_dir())
        wrong = self.write({**self.manifest, "prompt": "另一份"})
        with self.assertRaises(ValueError):
            catalog.install(self.src, wrong)
        self.write(self.manifest)
        extra = target / "foreign"
        extra.write_bytes(b"untouched")
        with self.assertRaises(ValueError):
            catalog.install(self.src, self.pin)
        self.assertEqual(extra.read_bytes(), b"untouched")
        extra.unlink()
        with patch.object(shutil, "copyfile", side_effect=AssertionError):
            result = catalog.install(self.src, self.pin)
        self.assertIsNone(result["default"])
        self.assertEqual(catalog.verify("count", "1.0.0")[1], self.manifest)
        self.assertEqual([r["action"] for r in catalog.history("count")], ["install"])

    def test_identical_unmanaged_folder_is_not_claimed(self):
        target = self.installed / "count-demo" / "1.0.0"
        shutil.copytree(self.src, target)
        with self.assertRaises(ValueError):
            catalog.install(self.src, self.pin)
        self.assertEqual(catalog.records(), {})
        self.assertEqual(catalog.inspect(target), (self.manifest, self.pin))

    def test_interrupted_withdraw_before_and_after_commit_is_resumable(self):
        catalog.install(self.src, self.pin)
        self.crash("withdraw")
        staging = self.installed / ".local05" / ("withdraw-" + self.pin)
        self.assertEqual(catalog.records()["count"]["approved"], {"1.0.0": self.pin})
        self.assertEqual(catalog.inspect(staging), (self.manifest, self.pin))
        with self.assertRaises(ValueError):
            catalog.remove("count", "1.0.0", "0" * 64)
        self.crash("discard")
        self.assertEqual(catalog.records(), {})
        self.assertTrue((staging / "manifest.json").is_file())
        with self.assertRaises(ValueError):
            catalog.install(self.src, self.pin)
        extra = staging / "foreign"
        extra.write_bytes(b"untouched")
        with self.assertRaises(ValueError):
            catalog.remove("count", "1.0.0", self.pin)
        self.assertEqual(extra.read_bytes(), b"untouched")
        extra.unlink()
        catalog.remove("count", "1.0.0", self.pin)
        self.assertFalse(staging.exists())
        self.assertEqual([r["action"] for r in catalog.history("count")], ["install", "removed"])
        self.assertEqual(catalog.install(self.src, self.pin)["status"], "installed")

    def test_reject_unsafe_manifest_names_and_missing_entry_or_flow(self):
        prefix = "extensions/count-demo/1.0.0/"
        code = self.manifest["code"]
        for m in (
            {**self.manifest, "id": "../escape"},
            {**self.manifest, "version": ".."},
            {**self.manifest, "flow": "plugin.py"},
            {**self.manifest, "extra": "unknown"},
            {
                **self.manifest,
                "code": {prefix + "stages/flow.json": code[prefix + "stages/flow.json"]},
            },
            {**self.manifest, "code": {**code, "other/plugin.py": "f" * 64}},
            {**self.manifest, "code": {**code, prefix + "../file.py": "f" * 64}},
            *(
                {**self.manifest, "skills": {f: "a" * 64}}
                for f in (
                    "./file",
                    "C:/out",
                    "a\\b",
                    "/escaped",
                    "../escaped",
                    "a//b",
                    "a:stream",
                    "aux.txt",
                    "PLUGIN.PY",
                    "name.",
                    "ignored ",
                    "manifest.json",
                )
            ),
        ):
            with self.subTest(manifest=m), self.assertRaises(ValueError):
                catalog.install(self.src, self.write(m))
        self.assertEqual(catalog.records(), {})

    def test_skill_is_byte_exact_and_code_uses_lf(self):
        catalog.install(self.src, self.pin)
        path, _ = catalog.verify("count", "1.0.0")
        (path / "plugin.py").write_bytes(self.inputs["plugin.py"].replace(b"\r\n", b"\n"))
        catalog.verify("count", "1.0.0")
        (path / "docs/SKILL.md").write_bytes(b"offline fixture\n")
        with self.assertRaises(ValueError):
            catalog.select("count", "1.0.0", self.pin)
        with self.assertRaises(ValueError):
            catalog.verify("count", "1.0.0")
        self.assertIsNone(catalog.records()["count"]["default"])

    def test_no_hard_link_source_or_extra_file_removal(self):
        path = self.src / "plugin.py"
        link = self.root / "foreign"
        os.link(path, link)
        with self.assertRaises(ValueError):
            catalog.install(self.src, self.pin)
        link.unlink()
        catalog.install(self.src, self.pin)
        folder, _ = catalog.verify("count", "1.0.0")
        extra = folder / "untouched.txt"
        extra.write_bytes(b"private")
        with self.assertRaises(ValueError):
            catalog.remove("count", "1.0.0", self.pin)
        self.assertEqual(extra.read_bytes(), b"private")
        extra.unlink()
        os.link(folder / "plugin.py", link)
        with self.assertRaises(ValueError):
            catalog.remove("count", "1.0.0", self.pin)
        self.assertEqual(link.read_bytes(), self.inputs["plugin.py"])
        self.assertIn("1.0.0", catalog.records()["count"]["approved"])

    def test_remove_inactive_unused_and_permanent_retention(self):
        catalog.install(self.src, self.pin)
        catalog.select("count", "1.0.0", self.pin)
        with self.assertRaises(ValueError):
            catalog.remove("count", "1.0.0", self.pin)
        catalog.select("count", None, None)
        with self.assertRaises(ValueError):
            catalog.remove("count", "1.0.0", "a" * 64)
        self.assertEqual(catalog.remove("count", "1.0.0", self.pin)["status"], "removed")
        self.assertNotIn("count", catalog.records())
        self.assertFalse((self.installed / "count-demo/1.0.0").exists())
        self.assertTrue((self.src / "plugin.py").exists())
        catalog.install(self.src, self.pin)
        for _ in range(2):
            catalog.retain("count", "1.0.0", self.pin)
        with self.assertRaisesRegex(ValueError, "永久保留"):
            catalog.remove("count", "1.0.0", self.pin)
        self.assertEqual(sum(r["action"] == "retained" for r in catalog.history("count")), 1)
        catalog.verify("count", "1.0.0")

    def test_retain_and_remove_cannot_both_win(self):
        catalog.install(self.src, self.pin)

        def try_one(operation):
            try:
                operation("count", "1.0.0", self.pin)
                return True
            except ValueError:
                return False

        with ThreadPoolExecutor(2) as pool:
            retained, removed = pool.map(try_one, [catalog.retain, catalog.remove])
        self.assertNotEqual(retained, removed)
        self.assertEqual("count" in catalog.records(), retained)
