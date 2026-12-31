"""Only synthetic, inert observations. No real permissions, host APIs or runtime jobs."""

from contextlib import closing, redirect_stdout
from copy import deepcopy
from hashlib import sha256
from io import StringIO
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from kernel03.graph import digest, encode
from verification import host_evidence05 as audit


def _plan(skill):
    def pins(tag, names):
        return {name: digest(["synthetic", tag, name]) for name in names.split()}

    return dict(
        **pins("pilot", "scope baseline release"),
        batches=[digest("source-a"), digest("source-b")],
        actors=pins("roles", "approver writer compiler"),
        targets={h: pins(h, "account thread workspace model") for h in audit.HOSTS},
        routes=pins("route", " ".join(audit.RUNS)),
        handoff=["antigravity", "codex"],
        skill=pins("fixture", "source version content") if skill else None,
    )


class _Example(audit._Audit):
    """Exercise the record layout, never use a native origin or any existing receipt."""

    def __init__(self, skill=True):
        super().__init__(digest("offline-example"), _plan(skill), {})
        self.rows = {k: [] for k in audit.CHANNELS}
        self.walk()

    def take(self, source, kind, fresh=(), **facts):
        self.count += 1
        proof = digest(["fixture", self.count])
        values = {**facts, **{key: digest([proof, key]) for key in fresh}}
        row = dict(
            origin="synthetic",
            binding=digest(self.bound),
            kind=kind,
            prior=self.prior,
            proof=proof,
            facts=deepcopy(values),
        )
        self.rows[source].append(row)
        self.prior = digest(row)
        return values

    def save(self, root):
        def write(name, doc):
            (root / (name + ".json")).write_bytes(encode(doc).encode())
            return digest(doc)

        files = {}
        for source, rows in self.rows.items():
            record = dict(campaign=self.campaign, source=source, records=rows)
            files[source] = write(source, record)
        manifest = dict(
            schema="p6-host-evidence/1",
            origin="synthetic",
            campaign=self.campaign,
            plan=self.plan,
            files=files,
        )
        return write("manifest", manifest)

    def events(self, channel, kind):
        return [r for r in self.rows[channel] if r["kind"] == kind]


class HostEvidenceTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory(prefix="p6-evidence-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def check_gap(self, pin, reason):
        report = audit.inspect(self.root, pin)
        self.assertFalse(report["real_verified"] or report["authorized"])
        self.assertEqual(report["status"], "gap")
        self.assertIn(reason, report["gaps"][0])

    def test_full_matrices_are_only_simulated_and_never_written_back(self):
        for use_skill in (False, True):
            example = _Example(use_skill)
            self.assertEqual(len(example.events("host", "loaded")), 6)
            self.assertEqual(len(example.events("operator", "allow_skill")), 6 if use_skill else 0)
            self.assertEqual(len(example.events("scheduler", "trigger")), 8)
            pin = example.save(self.root)

            def snapshot():
                return {f.name: (f.read_bytes(), f.stat().st_mtime_ns) for f in self.root.iterdir()}

            before = snapshot()
            self.check_gap(pin, "模拟")
            self.assertEqual(snapshot(), before)

    def test_current_pins_cannot_hide_a_stale_or_mixed_receipt(self):
        for source, kind, key in (
            ("operator", "authorize", "grant"),
            ("scheduler", "notify", "attempt"),
            ("host", "existing_session", "turn"),
            ("operator", "allow_skill", "permit"),
            ("host", "loaded", "load"),
            ("runtime", "merged", "receipt"),
            ("runtime", "closed", "seal"),
            ("reader", "archived", "archive"),
        ):
            with self.subTest(stage=kind):
                example = _Example()
                items = example.events(source, kind)
                items[-1]["facts"][key] = items[0]["facts"][key]
                self.check_gap(example.save(self.root), f"{source}/{kind}")

    def test_business_continuation_does_not_forge_a_scheduler_child(self):
        example = _Example()
        for row in example.events("scheduler", "notify"):
            self.assertEqual(row["facts"]["trigger"], "manual")
            self.assertIsNone(row["facts"]["parent"])
        for row in example.events("runtime", "closed"):
            self.assertEqual(row["facts"]["successors"], 0)
            self.assertIsNone(row["facts"]["child"])
        seals = example.events("runtime", "closed")
        grants = example.events("operator", "authorize")
        for n, run in enumerate(audit.RUNS):
            first, second = grants[2 * n : 2 * n + 2]
            self.assertIsNone(first["facts"]["prior_seal"])
            self.assertEqual(second["facts"]["prior_seal"], seals[2 * n]["facts"]["seal"])
            self.assertEqual(second["facts"]["route"], example.plan["routes"][run])
        for source, kind, key, forged in (
            ("scheduler", "notify", "trigger", "result"),
            ("scheduler", "notify", "parent", digest("another")),
            ("runtime", "closed", "successors", 1),
            ("runtime", "closed", "child", digest("another")),
            ("operator", "authorize", "route", example.plan["routes"]["codex"]),
            ("operator", "authorize", "prior_seal", seals[0]["facts"]["seal"]),
            ("reader", "archived", "route", example.plan["routes"]["codex"]),
        ):
            with self.subTest(kind=kind, key=key):
                bad = _Example()
                bad.events(source, kind)[-1]["facts"][key] = forged
                self.check_gap(bad.save(self.root), f"{source}/{kind}")
        del example.plan["routes"]
        self.check_gap(example.save(self.root), "范围")

    def test_read_actual_scheduler_columns_and_reject_relabelled_trigger(self):
        # The complete matrix also calls route_facts on each isolated closed book.
        folder = self.root / "batch-0002"
        folder.mkdir()
        path = folder / "scheduler05.sqlite3"
        step = dict(thread="synthetic-session", host="codex")
        release = digest("frozen-release")
        seal = dict(event="second-manual-order", receipt=digest("edition"))
        envelope = dict(
            data=dict(**step, package05=dict(digest=release)), parent=None, target=step["thread"]
        )
        decision = dict(attempt="second-attempt", outcome="accepted", evidence=seal["receipt"])
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("CREATE TABLE wake_events(event, trigger, payload, attempt, state)")
            db.execute("CREATE TABLE decisions(event, request, child)")
            db.execute(
                "INSERT INTO wake_events VALUES(?, 'manual', ?, ?, 'delivered')",
                (seal["event"], encode(envelope), decision["attempt"]),
            )
            db.execute(
                "INSERT INTO decisions VALUES(?, ?, NULL)", (seal["event"], encode(decision))
            )

        def read():
            return audit._schedule(audit.Evidence(self.root), folder.name, seal, step, release)

        self.assertEqual(
            read(),
            dict(
                notify=dict(
                    trigger="manual",
                    parent=None,
                    event=digest(seal["event"]),
                    attempt=digest(decision["attempt"]),
                ),
                closed=dict(child=None, successors=0, receipt=digest(seal["receipt"])),
            ),
        )
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("UPDATE wake_events SET trigger='result'")
        with self.assertRaisesRegex(ValueError, "原调度"):
            read()
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("UPDATE wake_events SET trigger='manual'")
            db.execute("UPDATE decisions SET child='unexpected'")
        with self.assertRaisesRegex(ValueError, "原调度"):
            read()

    def test_reject_wrong_actor_scope_turn_candidate_handoff_or_control(self):
        for source, kind, key in (
            ("host", "existing_session", "target"),
            ("host", "loaded", "permit"),
            ("host", "loaded", "skill"),
            ("host", "handover", "approved"),
            ("host", "handover", "pending"),
            ("runtime", "old_claim_rejected", "claim"),
            ("runtime", "confirm", "stop"),
            ("runtime", "stored", "candidate"),
            ("operator", "approve", "actor"),
            ("operator", "approve", "base"),
            ("operator", "allow_merge", "candidate"),
            ("reader", "delivered", "receipt"),
            ("runtime", "reopened", "redispatched"),
            ("runtime", "late_rejected", "turn"),
            ("runtime", "safe_stop", "effect"),
            ("scheduler", "trigger", "parent"),
        ):
            with self.subTest(stage=kind, field=key):
                example = _Example()
                example.events(source, kind)[-1]["facts"][key] = digest("wrong")
                self.check_gap(example.save(self.root), f"{source}/{kind}")

    def test_wrong_channel_missing_extra_unbound_and_historical_records(self):
        example = _Example()
        example.rows["operator"].append(False)
        self.check_gap(example.save(self.root), "额外")
        example = _Example()
        example.rows["host"].pop()
        self.check_gap(example.save(self.root), "host/resumed")
        example = _Example()
        example.events("operator", "approve")[0]["binding"] = digest("another")
        self.check_gap(example.save(self.root), "operator/approve")
        example = _Example()
        example.rows["reader"], example.rows["runtime"] = (
            example.rows["runtime"],
            example.rows["reader"],
        )
        self.check_gap(example.save(self.root), "runtime/claim")
        for origin in ("history", "self_report"):
            example = _Example()
            example.rows["runtime"][-1]["origin"] = origin
            self.check_gap(example.save(self.root), "历史")

    def test_manifest_and_copies_must_be_exact_and_ordinary(self):
        example = _Example()
        pin = example.save(self.root)
        self.check_gap(digest("other"), "摘要")
        self.check_gap("bad", "外")
        path = self.root / "reader.json"
        path.write_bytes(path.read_bytes() + b" ")
        self.check_gap(pin, "摘要")
        pin = example.save(self.root)
        extra = self.root / "unexpected.json"
        extra.write_bytes(b"{}")
        self.check_gap(pin, "额外")
        extra.unlink()
        path.unlink()
        self.check_gap(pin, "副本")

    def test_hard_link_and_duplicate_fields_rejected_without_echo(self):
        pin = _Example().save(self.root)
        private = b'{"unsafe":1,"unsafe":2}'
        (self.root / "manifest.json").write_bytes(private)
        result = audit.inspect(self.root, sha256(private).hexdigest())
        self.assertEqual(result["status"], "gap")
        self.assertNotIn("unsafe", str(result))
        _Example().save(self.root)
        with TemporaryDirectory(dir=self.root.parent, prefix="p6-links-") as other:
            try:
                (Path(other) / "copy").hardlink_to(self.root / "host.json")
            except OSError:
                self.skipTest("当前文件系统不支持临时硬链接")
            self.check_gap(pin, "摘要")

    def test_cli_failure_and_ceiling_do_not_grant_or_certify(self):
        pin = _Example().save(self.root)
        args = ["--root", str(self.root), "--pin", pin]
        with redirect_stdout(StringIO()) as output:
            self.assertEqual(audit.main(args), 2)
        self.assertNotIn(str(self.root), output.getvalue())
        # Test report policy independently, without producing a supposed real approval.
        with patch.object(audit, "_check", return_value=17):
            result = audit.inspect(self.root, pin)
        self.assertEqual(result["status"], "independent_review_required")
        self.assertFalse(result["real_verified"] or result["authorized"])
