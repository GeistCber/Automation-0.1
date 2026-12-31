"""A single serial rehearsal, then independent comparisons of the stationary projects."""

from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory, mkdtemp
import unittest
from zipfile import ZipFile

from jobs.edition.preview_files import Evidence
from kernel03.graph import digest, encode, load
from verification import reuse05
from verification.reuse_samples05 import BASELINE, CASES, RELEASE, TEXTS, sample


class ReuseTests(unittest.TestCase):
    keep = False

    @classmethod
    def setUpClass(cls):
        if cls.keep:
            cls.root = Path(mkdtemp(prefix="project05-"))
            print(cls.root, flush=True)
        else:
            temp = TemporaryDirectory(prefix="project05-")
            cls.addClassCleanup(temp.cleanup)
            cls.root = Path(temp.name)
        reuse05.cycle(cls.root, compatibility="controlled-submit")
        cls.log = load(cls.root / "trace.json")
        cls.traces = {key: load(cls.root / key / "trace.json") for key in CASES}

    def test_one_program_and_three_distinct_roots(self):
        installation = load(self.root / "installation.json")
        scheme = self.log["scheme"]
        self.assertEqual(scheme, installation["scheme"])
        self.assertEqual(scheme["baseline"], BASELINE)
        self.assertEqual(scheme["compatibility"], "controlled-submit")
        self.assertEqual(scheme["original_program"], reuse05.PROGRAM)
        self.assertNotEqual(scheme["program"], reuse05.PROGRAM)
        self.assertEqual(scheme["release"], RELEASE)
        self.assertEqual(scheme["program"], digest(installation["program_files"]))
        self.assertEqual(reuse05.stamps(self.root / "code"), installation["stamps"])
        self.assertEqual(len({trace["charter"] for trace in self.traces.values()}), 3)
        owners, threads = set(), set()
        for name, trace in self.traces.items():
            p, c = sample(name)
            folder = self.root / name
            self.assertEqual(load(folder / "project.json"), p)
            self.assertEqual(load(folder / "charter.json"), c)
            self.assertEqual(
                (trace["scheme"], trace["project"], trace["charter"]),
                (scheme, digest(p), digest(c)),
            )
            self.assertEqual(trace["initial"]["proposal"]["batch"], "bank.P1-2")
            self.assertEqual(trace["initial"]["through"], 0)
            roles = set(p["roles"].values()) | set(c["roles"].values())
            self.assertFalse(owners & roles)
            owners.update(roles)
            self.assertNotIn(p["thread"], threads)
            threads.add(p["thread"])
            self.assertEqual(load(folder / "batch-0001/base/ledger.json"), {"accepted_tasks": {}})
            base = load(folder / "batch-0001/base/book.json")
            self.assertTrue(all(not ch["paragraphs"] for ch in base["outline"]))
            self.assertEqual(base["cursor"]["last"], "")
            self.assertEqual(self.log["projects"][name]["trace"], digest(trace))

    def test_resume_keeps_one_pending_order_and_inactive_projects(self):
        original = load(self.root / "stopped.json")
        self.assertEqual(original["stopped"], self.log["resumed"])
        self.assertEqual(self.log["stopped"], self.log["resumed"])
        first = self.traces["estuary"]["batches"]
        self.assertEqual(len(first), 3)
        self.assertEqual(first[0]["seal"]["receipt"], original["stopped"]["last"])
        self.assertEqual(original["stopped"]["action"], "reconcile")
        self.assertEqual(original["stopped"]["through"], 2)
        self.assertEqual(original["stopped"]["event"], first[1]["seal"]["event"])
        self.assertEqual(
            original["review"]["view"]["preview"]["candidate"], first[1]["seal"]["candidate"]
        )
        self.assertEqual(first[1]["counts"]["events"], 1)
        self.assertNotIn("batch-0002.accepted.json", original["files"])
        self.assertNotIn("batch-0002/edition/approval.json", original["files"])
        self.assertIn("batch-0002/candidate-1.json", original["files"])
        snapshot = self.root / "stopped"
        self.assertEqual(
            {k: v[0] for k, v in reuse05.stamps(snapshot).items()},
            {k: v[0] for k, v in original["files"].items()},
        )
        event = original["stopped"]["event"]
        source = Evidence(snapshot / "batch-0002")
        with source.database(f"native05-{event}.sqlite3") as db:
            log = [row[0] for row in db.execute("SELECT kind FROM delivery")]
            self.assertEqual(log.count("native_receipt_verified"), 1)
            self.assertEqual(log.count("compared"), 1)
            self.assertTrue({"decision", "merged", "formal_review"}.isdisjoint(log))
        with source.database("scheduler05.sqlite3") as db:
            self.assertEqual(db.execute("SELECT event FROM wake_events").fetchall(), [(event,)])
            self.assertFalse(db.execute("SELECT 1 FROM decisions").fetchall())
        checks = load(self.root / "checkpoints.json")
        self.assertEqual(self.log["checkpoints"], digest(checks))
        self.assertEqual(len({v["installation"] for v in checks.values()}), 1)
        for k in ("before_switch", "after_city", "before_resume"):
            self.assertEqual(checks[k]["projects"]["estuary"], original["files"])
        for k in ("city", "letter"):
            self.assertEqual(
                checks["before_resume"]["projects"][k], checks["after_resume"]["projects"][k]
            )
        for k in CASES:
            self.assertEqual(reuse05.stamps(self.root / k), checks["after_resume"]["projects"][k])

    def test_every_decision_and_receipt_has_a_local_order(self):
        seen = set()
        for name, trace in self.traces.items():
            p, c = sample(name)
            root = self.root / name
            receipts = set()
            for n, batch in enumerate(trace["batches"], 1):
                home = root / f"batch-{n:04d}"
                source = Evidence(home)
                seal = batch["seal"]
                event = seal["event"]
                receipt = seal["receipt"]
                vote = batch["vote"]
                self.assertEqual(seal["volume"], digest(p))
                self.assertEqual(batch["proposal"]["charter"], digest(c))
                self.assertEqual(seal["candidate"], vote["candidate"])
                self.assertEqual(vote["actor"], p["roles"]["approver"])
                with source.database("definitions05.sqlite3") as db:
                    self.assertEqual(
                        db.execute("SELECT host,thread,workspace FROM routes").fetchall(),
                        [(p["host"], p["thread"], str(home))],
                    )
                    plan = load(root / f"batch-{n:04d}.ready.json")
                    self.assertEqual(plan["scope"][0]["roles"], p["roles"])
                    self.assertEqual(plan["scope"][0]["release"], RELEASE)
                    self.assertEqual(
                        db.execute("SELECT name,version,hash FROM plans").fetchall(),
                        [(name, 4, digest(plan))],
                    )
                with source.database("scheduler05.sqlite3") as db:
                    records = db.execute("SELECT event,request,child FROM decisions").fetchall()
                    events = [r["event"] for r in batch["history"]] + [event]
                    self.assertCountEqual([item[0] for item in records], events)
                    for key, packet, child in records:
                        decision = json.loads(packet)
                        self.assertFalse(child)
                        if key == event:
                            self.assertEqual(
                                (decision["outcome"], decision["evidence"]), ("accepted", receipt)
                            )
                        else:
                            self.assertEqual(decision["outcome"], "stop")
                with source.database("stops05.sqlite3") as db:
                    accepted = db.execute("SELECT event,candidate,receipt FROM results").fetchall()
                    self.assertEqual(accepted, [(event, vote["candidate"], receipt)])
                for key in events:
                    with source.database(f"native05-{key}.sqlite3") as db:
                        evidence = dict(
                            db.execute("SELECT kind,count(*) FROM delivery GROUP BY kind")
                        )
                        self.assertEqual(evidence.get("merged", 0), int(key == event))
                        self.assertEqual(evidence["decision"], 1)
                        self.assertEqual(evidence["native_receipt_verified"], 1)
                for k in (*events, receipt, vote["candidate"], vote["target"], vote["review"]):
                    self.assertNotIn(k, seen)
                    seen.add(k)
                receipts.add(receipt)
                ledger = load(home / "edition/ledger.json")["accepted_tasks"]
                self.assertEqual(set(ledger), receipts)
                self.assertEqual(ledger[receipt]["event"], event)
                approval = load(home / "edition/approval.json")
                self.assertEqual(approval["target"], vote["target"])
                self.assertEqual(digest(approval["review"]), vote["review"])

    def test_memory_and_context_are_from_this_book_only(self):
        for name, trace in self.traces.items():
            root = self.root / name
            p, c = sample(name)
            self.assertEqual(
                p["glossary"],
                {"estuary": {"tide": "潮汐"}, "city": {"tide": "潮流"}, "letter": {}}[name],
            )
            items = load(root / "final/index.json")["paragraphs"]
            self.assertEqual([row["translation"] for row in items], TEXTS[name])
            memory = load(root / "final/memory.json")
            self.assertEqual(memory["glossary"], p["glossary"])
            self.assertEqual(memory["rationale"], c["terms"])
            if name != "letter":
                (change,) = memory["corrections"]
                first = trace["batches"][0]
                self.assertEqual(change["approved"], TEXTS[name][0])
                self.assertEqual(change["prior_event"], first["history"][0]["event"])
                self.assertEqual(change["receipt"], first["seal"]["receipt"])
                draft = load(root / "batch-0001/candidate-1.json")["paragraphs"][0]
                self.assertEqual(digest(draft), change["before_sha256"])
                self.assertNotIn(p["glossary"]["tide"], draft)
            else:
                self.assertFalse(memory["corrections"])
            prior = []
            for n, b in enumerate(trace["batches"], 1):
                home = root / f"batch-{n:04d}"
                context = load(home / "context.json")
                self.assertEqual(context["instance"], name)
                self.assertEqual(context["prior"], prior[-3:])
                self.assertEqual(
                    context["approved_memory"], memory if n > 1 else dict(memory, corrections=[])
                )
                approved = load(home / f"candidate-{1 + len(b['history'])}.json")["paragraphs"]
                self.assertEqual(
                    approved, [row["translation"] for row in items if row["sequence"] == n]
                )
                prior.extend(
                    dict(anchor=x["anchor"], original=x["text"], translation=x["translation"])
                    for x in items
                    if x["sequence"] == n
                )

    def test_cross_project_rejections_have_the_intended_inputs(self):
        for name, trace in self.traces.items():
            denied = {record["case"]: record for record in trace["rejected"]}
            n = 2 if name == "estuary" else 1
            vote = trace["batches"][n - 1]["vote"]
            source = self.traces["estuary" if name == "city" else "city"]["batches"][0]
            for field in ("actor", "candidate", "target", "base", "review"):
                attempt = denied["foreign-" + field]["request"]["data"]
                self.assertEqual(attempt, {**vote, field: source["vote"][field]})
                self.assertNotEqual(attempt, vote)
            self.assertEqual(
                denied["foreign-receipt"]["request"]["data"]["receipt"], source["seal"]["receipt"]
            )
            if name != "estuary":
                self.assertIn("foreign-contract", denied)
                self.assertIn("foreign-progress", denied)
            if name != "city":
                for test in ("auxiliary", "collation", "approval", "archive"):
                    self.assertIn("foreign-" + test, denied)

    def test_closed_products_and_optional_apparatus(self):
        for name, expected in zip(CASES, [(2, 5, 2, 2), (3, 4, 1, 1), (1, 2, 0, 0)], strict=True):
            folder = self.root / name
            trace = self.traces[name]
            read = trace["readback"]
            self.assertEqual(
                tuple(read[k] for k in ("chapters", "paragraphs", "notes", "references")), expected
            )
            self.assertTrue(trace["close"]["project_complete"])
            self.assertIsNone(trace["close"]["next"])
            self.assertFalse(trace["formal_end"]["project_complete"])
            self.assertFalse((folder / f"batch-{len(trace['batches']) + 1:04d}").exists())
            data = Evidence(folder)
            archive = data.read("final/archive.zip", trace["close"]["archive"], limit=32 << 20)
            with ZipFile(BytesIO(archive)) as files:
                listing = json.loads(files.read("manifest.json"))
                self.assertEqual(digest(listing), trace["close"]["manifest"])
                self.assertCountEqual([*listing, "manifest.json"], files.namelist())
                for key, pin in listing.items():
                    self.assertEqual(files.read(key), data.read(key, pin))
                for kind in ("docx", "pdf", "epub"):
                    key = "book." + kind
                    self.assertEqual(
                        sha256(files.read("final/" + key)).hexdigest(), trace["files"][key]
                    )
            if name == "letter":
                self.assertEqual(load(folder / "final/bibliography.json"), {"references": []})
                self.assertNotIn("<fn", encode(load(folder / "final/book.json")))
                self.assertEqual(
                    (read["docx_links"], read["pdf_links"], read["epub_links"]), (2, 1, 1)
                )
                self.assertEqual(load(folder / "collation/report.json")["rules"], "plain-proof-1")


if __name__ == "__main__":
    if "--keep" in sys.argv:
        sys.argv.remove("--keep")
        ReuseTests.keep = True
    unittest.main()
