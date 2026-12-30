"""A change of host is a planned boundary, never a recovery shortcut."""

from copy import deepcopy
from importlib import import_module
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from verification import translation_handoff05 as h
from verification import translation_lab05 as lab


class HostHandoffTests(TestCase):
    def installation(self):
        temp = TemporaryDirectory(prefix="project05-")
        self.addCleanup(temp.cleanup)
        return Path(temp.name)

    def test_both_directions_reentry_and_one_shot_grants(self):
        for route in (h.FORWARD, h.BACK):
            with self.subTest(route=route):
                result = h.exercise(self.installation(), route, skill=route == h.BACK)
                self.assertEqual(len(set(result["receipts"])), 3)
                self.assertEqual(
                    result["prefixes"], ["c2665d0293d8", "1b867659af15", "e4beea65411f"]
                )

    def test_explicit_plan_and_release_required(self):
        root = self.installation()
        run = h.Handoff(root, ("codex", "codex", "antigravity"))
        plan = run.plan
        self.assertEqual(run.run("check"), plan)
        steps = plan["sequence"]
        # Keep the handoff release eligible while checking the other version. Otherwise
        # an unavailable package could mask every malformed-plan rejection below.
        self.assertIsInstance(run.run("queue"), str)
        build = import_module("packages.project-translation.skill_draft")
        with self.assertRaisesRegex(ValueError, "分别选版"):
            build.create("2.0.0", root / "mixed", same_session=True, host_handoff=True)
        folder = root / h.series.VERSION
        old = build.create(h.series.VERSION, folder, same_session=True)
        run.rules("install", "--source", str(folder), "--expected", old)
        run.rules(
            "select", "--business", lab.NAME, "--version", h.series.VERSION, "--expected", old
        )
        self.assertEqual(run.run("check"), plan)
        run.plan = dict(plan, sequence=steps[1:], scope=steps[1]["scope"])
        self.assertEqual(run.run("check"), run.plan)
        for change in (
            dict(host_handoff=True),
            dict(host_handoff=old),
            dict(host_handoff=lab.EXPECTED),
            dict(same_session=old),
            dict(native=False),
            dict(events=["result"]),
            dict(events=["manual"]),
            dict(scope=steps[-1]["scope"]),
            dict(allowed_hosts=["codex"]),
            dict(sequence=steps[:2]),
            dict(sequence=steps[::2]),
            dict(sequence=steps + [steps[0]]),
        ):
            with self.subTest(fields=list(change)):
                run.plan = dict(plan, **change)
                self.assertIn("rejected", run.run("check"))
        for index, thread in ((2, ""), (2, None), (2, h.TARGETS["codex"]), (1, h.sim.SOURCE)):
            with self.subTest(index=index, thread=thread):
                run.plan = deepcopy(plan)
                run.plan["sequence"][index]["thread"] = thread
                self.assertIn("唯一归属", run.run("check")["rejected"])
        run.plan = deepcopy(plan)
        del run.plan["sequence"][1]["thread"]
        self.assertIn("rejected", run.run("check"))
        run.plan = deepcopy(plan)
        del run.plan["host_handoff"]
        self.assertIn("rejected", run.run("check"))
        run.plan["same_session"] = run.pin
        self.assertIn("rejected", run.run("check"))

    def successor(self, run):
        first = run.run("queue")
        self.assertIn("candidate", run.run("submit", event=first))
        self.assertIsInstance(run.run("approve", event=first), str)
        child = run.run("finish", event=first)
        self.assertIsInstance(child, str)
        return first, child

    def test_stale_presence_never_overrides_missing_or_ambiguous_binding(self):
        run = h.Handoff(self.installation())
        first, child = self.successor(run)
        self.assertEqual(run.run("external", event=child), "route_unavailable")
        for op in ("lost", "conflict"):
            with self.subTest(binding=op):
                self.assertEqual(run.run(op, event=child), "route_unavailable")
                self.assertEqual(run.run("supervise", event=first)["status"], "route_unavailable")
                self.assertIn("rejected", run.run("prepare", event=child))
                row = run.run("row", event=child)
                self.assertEqual((row["state"], row["attempt"]), ("pending", None))
                self.assertEqual(run.run("trace", event=first)[-1]["phase"], "not_materialized")
                if op == "lost":
                    self.assertTrue(run.run("restore", event=child)["workspace_bound"])
                    self.assertIsInstance(run.run("prepare", event=child), str)

    def test_traces_and_admission_reject_redirection_and_replayed_evidence(self):
        run = h.Handoff(self.installation(), h.BACK)
        first, child = self.successor(run)
        p = run.run("row", event=child)["payload"]
        for key, value in (
            ("stage", 2),
            ("thread", h.sim.SOURCE),
            ("host", "antigravity"),
            ("routes", [h.sim.SOURCE] * 3),
            ("receipt", "0" * 64),
            ("instruction", h.NOTE),
            ("package05", None),
            ("package05", dict(p["package05"], digest=lab.EXPECTED)),
        ):
            with self.subTest(field=key):
                run.run("tamper", event=child, changes={key: value})
                self.assertEqual(run.run("reserve", event=child), "route_unavailable")
                self.assertIn("rejected", run.run("trace", event=first))
                self.assertIn("rejected", run.run("prepare", event=child))
                run.run("tamper", event=child, changes={key: p[key]})
        self.assertIn("candidate", run.run("submit", event=child))
        self.assertEqual(run.run("rebind", event=child), "submitted")
        self.assertEqual(run.run("reject", event=child), "closed")
        row = run.run("row", event=child)
        self.assertEqual((row["hold"], row["child"]), ("stop", None))
        trace = run.run("trace", event=first)
        self.assertEqual(len(trace), 2)
        self.assertNotIn("receipt", trace[-1])

    def test_same_host_prefix_then_one_switch_and_rejected_first_batch(self):
        run = h.Handoff(self.installation(), ("codex", "codex", "antigravity"))
        first, child = self.successor(run)
        self.assertIn("candidate", run.run("submit", event=child))
        self.assertIsInstance(run.run("approve", event=child), str)
        last = run.run("finish", event=child)
        self.assertEqual(run.run("row", event=last)["target"], h.TARGETS["antigravity"])
        self.assertEqual(run.run("offline", event=last), "offline")
        self.assertEqual(run.run("supervise", event=first)["status"], "offline_or_busy")
        self.assertIn("candidate", run.run("submit", event=last))
        self.assertIsInstance(run.run("approve", event=last), str)
        self.assertIsNone(run.run("finish", event=last))
        self.assertEqual(len(run.run("trace", event=first)), 3)

        run = h.Handoff(self.installation())
        event = run.run("queue")
        self.assertIn("candidate", run.run("submit", event=event))
        self.assertEqual(run.run("reject", event=event), "closed")
        self.assertIsNone(run.run("row", event=event)["child"])
        self.assertNotIn("receipt", run.run("trace", event=event)[0])
