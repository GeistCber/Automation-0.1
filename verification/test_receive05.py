"""Check both pinned route editions side by side without notifying a session."""

from importlib import import_module
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from automation import plugins
from kernel03.graph import load
from verification import translation_lab05 as lab, translation_skills05 as skill

route = import_module("packages.project-translation.route_draft")
receive = import_module("packages.project-translation.receive_draft")
ORIGINAL = "0b03c929b4b9aa2dcff10cdcf330e8dd4a8cc7bff4a712c2872961a8317dabc7"


class SeparatePackages(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory(prefix="project05-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_build_does_not_repurpose_the_original_interface(self):
        before = self.root / route.VERSION
        after = self.root / receive.VERSION
        self.assertEqual(route.create(before), receive.ROUTED)
        pin = receive.create(after)
        old, new = [load(folder / "manifest.json") for folder in (before, after)]
        self.assertEqual(new["skills"], {})
        self.assertEqual(new["prompt"], old["prompt"])
        self.assertEqual(
            (after / "workflow.json").read_bytes(), (before / "workflow.json").read_bytes()
        )
        for file in before.iterdir():
            if file.name != "manifest.json":
                copy = "route_plugin.py" if file.name == "plugin.py" else file.name
                self.assertEqual(file.read_bytes(), (after / copy).read_bytes())
        job = plugins._job(route.NAME, route.VERSION, receive.ROUTED, before, old)
        receiver = plugins._job(receive.NAME, receive.VERSION, pin, after, new)
        self.assertFalse(hasattr(job.factory(), "receive_submission"))
        self.assertTrue(hasattr(receiver.factory(), "receive_submission"))
        self.assertFalse(receiver.local_modes)
        self.assertNotEqual(job.submit, receiver.submit)
        with self.assertRaisesRegex(ValueError, "跨版本业务接口不兼容"):
            plugins._compatible(job, receiver)
        with self.assertRaises(ValueError):
            receiver.factory().use_package(old)
        with self.assertRaises(ValueError):
            receive.create(after)

    def test_retained_route_stays_bound_across_explicit_selection(self):
        site = lab.Lab(self.root)
        fixture = self.root / "SKILL.md"
        lab.exclusive(fixture, skill.CONTENT)
        for build in (route, receive):
            folder = self.root / build.VERSION
            pin = build.create(
                folder,
                source=fixture,
                skill_id="fixture",
                skill_version="2.3.4",
                expected=skill.SHA,
            )
            if build == route:
                self.assertEqual(pin, ORIGINAL)
            result = site.rules("install", "--source", str(folder), "--expected", pin)
            self.assertIsNone(result["default"])
            selected = site.rules(
                "select", "--business", build.NAME, "--version", build.VERSION, "--expected", pin
            )
            self.assertEqual(selected["default"], build.VERSION)
        result = site._process(
            """
from automation.plugins import registered
from jobs.registry import adapter_for
from kernel03.graph import encode
from pull05 import packages
from pull05.broker import policy
with registered():
    old,new=[adapter_for(k) for k in sys.argv[1:]]
    frozen=packages.bind(old,policy())
    packages.bind(new,policy())
    print(encode([frozen["digest"],hasattr(old,"receive_submission"),
                  hasattr(new,"receive_submission"),packages.bind(old,policy(),frozen)==frozen]))
""",
            [route.NAME, receive.NAME],
            None,
        )
        self.assertEqual(result, [ORIGINAL, False, True, True])
