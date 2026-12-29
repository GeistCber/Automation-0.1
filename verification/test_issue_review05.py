"""Operator-only issue tracking on isolated copies, with simulated native receipts."""

from contextlib import closing
from unittest import TestCase

from kernel03.graph import digest, encode
from jobs.edition import compare
from pull05 import bridge, relay, scheduler
from pull05.broker import Broker
from verification import test_edition_restart05 as edition


class IssueReviewTests(TestCase):
    def setUp(self):
        self.flow = t = edition.EditionRestartTests()
        self.addCleanup(t.doCleanups)
        t.setUp()
        t.first = t.schedule()

    def review(self, token, answer):
        t = self.flow
        saved = t.submit(token, answer)
        sim = edition.sim
        if t.host == "codex":
            edition.append(t.codex, sim.execution(encode(saved)), sim.DONE)
        else:
            result = sim.step(t.step + 2, "GENERIC", content=encode(saved), exit_code=0)
            edition.append(t.ag, result, sim.ag_final(t.step + 3))
        self.assertEqual(bridge.reconcile(t.home, t.event)["status"], "review")
        report = t.control("report")
        self.assertEqual(report["candidate"], digest(answer))
        self.assertEqual(report["answer"], answer)
        self.assertEqual(report["edition_review"]["comparison_status"], "verified")
        self.assertNotIn("edition_review", t.control("audit"))
        return report

    def resolve(self, token, issue, reason, error=None):
        t = self.flow
        return t.cli(
            "resolve-issue",
            "--event",
            t.event,
            "--token",
            token,
            "--issue",
            issue,
            "--text",
            reason,
            error=error,
        )

    def check_issues(self, report, expected):
        issues = report["edition_review"]["issues"]
        indexed = {i.get("paragraph", i.get("line")): i for i in issues}
        self.assertEqual(len(issues), len(expected))
        self.assertEqual(len({i["id"] for i in issues}), len(expected))
        self.assertEqual(
            {n: (i["origin"], i["status"], i["text"]) for n, i in indexed.items()}, expected
        )
        return indexed

    def approve_first(self):
        t = self.flow
        t.deliver(t.first)
        grant, reply = t.claim_confirm()
        answer = edition.answer_from_prompt(reply)
        answer["rows"][0]["issue"] = "标题斜体范围待核。"
        answer["rows"][1]["issue"] = "术语译法待与前文核对。"
        report = self.review(grant, answer)
        expected = {
            12: ("history", "open", edition.QUESTIONS[0]["note"]),
            84: ("current", "open", answer["rows"][0]["issue"]),
            85: ("current", "open", answer["rows"][1]["issue"]),
        }
        issues = self.check_issues(report, expected)
        key = report["review_token"]
        issue = issues[84]["id"]
        reason = "合成对照页确认斜体覆盖完整标题。"
        self.resolve(grant, issue, reason, error="复核令牌")
        self.resolve(key, "0" * 64, reason, error="疑点")
        self.assertEqual(self.resolve(key, issue, reason)["status"], "resolved")
        self.assertEqual(self.resolve(key, issue, reason)["status"], "duplicate")
        self.resolve(key, issue, "试图覆盖先前的处理依据。", error="冲突")
        expected[84] = ("current", "resolved", issues[84]["text"])
        self.check_issues(t.control("report"), expected)
        with self.assertRaisesRegex(ValueError, "明确批准"):
            bridge.close_batch(t.home, t.first, report["candidate"])
        t.control("decide", "--token", key, "--choice", "approve")
        record = bridge.close_batch(t.home, t.first, report["candidate"])
        parent = dict(
            event=t.first,
            host="codex",
            batch=answer["batch"],
            candidate=report["candidate"],
            receipt=record["receipt"],
            last_paragraph=answer["rows"][-1]["translation"],
        )
        return record["next"], parent, issues, key

    def test_resolved_and_open_issues_survive_handoff_without_altering_the_prompt(self):
        t = self.flow
        event, parent, earlier, stale_key = self.approve_first()
        t.deliver(event)
        # The fixture independently asserts the entire historical V1 claim and work bytes.
        token, reply = t.claim_confirm(parent)
        answer = edition.answer_from_prompt(reply)
        last = answer["rows"][-1]
        last["translation"] += "正文此处采用第五条。"
        last["issue"] = "编号证据仍待核。"
        report = self.review(token, answer)
        issues = self.check_issues(
            report,
            {
                12: ("history", "open", earlier[12]["text"]),
                84: ("predecessor", "resolved", earlier[84]["text"]),
                85: ("predecessor", "open", earlier[85]["text"]),
                87: ("current", "open", last["issue"]),
            },
        )
        for n in (12, 84, 85):
            self.assertEqual(issues[n]["id"], earlier[n]["id"])
        for n in (84, 85):
            for field in ("event", "candidate", "receipt"):
                self.assertEqual(issues[n][field], parent[field])
        review = report["edition_review"]
        self.assertEqual([row["paragraph"] for row in review["rows"]], [86, 87])
        row = review["rows"][-1]
        self.assertEqual(row["source_latin"], t.rows[87]["latin"])
        for field in ("translation", "note", "issue"):
            self.assertEqual(row[field], last[field])
        self.assertTrue(row["flags"]["candidate_number_5"])
        self.assertTrue(row["flags"]["candidate_flags_number"])
        self.assertTrue(row["markers"]["same_order"])
        self.assertTrue(row["warnings"])
        self.resolve(stale_key, issues[85]["id"], "旧令牌不能替下一批消疑。", error="复核令牌")
        self.assertEqual(t.control("report")["edition_review"], review)
        t.control("decide", "--token", report["review_token"], "--choice", "reject")
        self.assertIsNone(relay.finish(t.home, event))
        with closing(Broker(t.home, event)) as b:
            b.audit()
            self.assertEqual(b.rt.state()["facts"]["reviewed_hash"], digest(answer))
            self.assertEqual(
                b.sql.execute("SELECT last,next,event,receipt FROM stops.copy_cursor").fetchall(),
                [(85, 86, t.first, parent["receipt"])],
            )
            self.assertEqual(
                b.sql.execute("SELECT event FROM stops.results").fetchall(), [(t.first,)]
            )
        with scheduler.Scheduler(t.home) as queue:
            self.assertEqual(queue.get(event)["hold"], "stop")
            self.assertIsNone(queue.get(event)["child"])
            events = queue.db.execute("SELECT event FROM wake_events").fetchall()
            self.assertCountEqual([row[0] for row in events], [t.first, event])

    def test_missing_reference_and_changed_merged_paragraph_are_not_clean_reports(self):
        t = self.flow
        event, parent, earlier, _ = self.approve_first()
        t.deliver(event)
        before = t.control("report")["edition_review"]
        self.assertEqual(before["predecessor_status"], "verified")
        self.assertEqual(before["comparison_status"], "pending")
        self.assertEqual(before["rows"], [])
        token, reply = t.claim_confirm(parent)
        answer = edition.answer_from_prompt(reply)
        last = answer["rows"][-1]
        last["translation"] = last["translation"].replace("译注<i>", "译注提及第五条<i>")
        self.assertIn("第五条", last["translation"])
        report = self.review(token, answer)
        key = report["review_token"]
        current = report["edition_review"]
        row = current["rows"][-1]
        self.assertFalse(row["flags"]["candidate_number_5"])
        self.assertTrue(row["flags"]["candidate_flags_number"])
        self.assertFalse(row["warnings"])
        self.assertEqual(row["apparatus"], t.rows[87]["apparatus"])

        # Only the independent reference inside the temporary fixture is withdrawn.
        source = t.home.parent / "reference" / compare.BLAEU
        hidden = source.with_suffix(".offline")
        source.rename(hidden)
        try:
            incomplete = t.control("report")["edition_review"]
            self.assertEqual(incomplete["comparison_status"], "unverified")
            self.assertTrue(incomplete["warnings"])
            self.assertFalse(incomplete["rows"][-1]["flags"])
            self.resolve(key, earlier[85]["id"], "暂缺证据", error="复核依据不完整")
            t.cli(
                "decide", "--event", event, "--choice", "approve", "--token", key, error="对照材料"
            )
        finally:
            hidden.rename(source)
        self.assertEqual(t.control("report")["edition_review"], current)
        with closing(Broker(t.home, event)) as b:
            b.sql.execute(
                "UPDATE stops.copy_paragraphs SET body='{}' WHERE event=? AND paragraph=85",
                (t.first,),
            )
        altered = t.control("report")["edition_review"]
        self.assertEqual(altered["predecessor_status"], "unverified")
        self.assertTrue(altered["warnings"])
        self.assertNotIn("predecessor", [entry["origin"] for entry in altered["issues"]])
        self.resolve(key, earlier[12]["id"], "上批已改动", error="复核依据不完整")
        # Rejection must remain available even if the comparison cannot be reproduced.
        t.control("decide", "--token", key, "--choice", "reject")
        self.assertIsNone(relay.finish(t.home, event))
