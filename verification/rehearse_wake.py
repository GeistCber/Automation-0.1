"""Offline recovery rehearsal on a disposable physical COPY of the instance. \
Never call the real host."""

import argparse
import json
import shutil
import tempfile
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from jobs.guarded_review import GuardedReview, fingerprint, require
from kernel.wakeup import run_once


class FakeACP:
    name = "antigravity-acp"
    turns = 0

    def __init__(self, exe):
        self.thread = "SIMULATED-ONLY"

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass

    def bind(self):
        return {"adapter": self.name, "thread": self.thread, "model": "gemini-simulated"}

    def read_memory(self, view):
        last = view["receipts"][-1]
        return dict(
            instance=view["instance"],
            revision=view["revision"],
            previous_executor=view["previous_executor"],
            last_batch=last["batch_id"],
            next_batch=view["batches"][len(view["receipts"])]["id"],
            last_effect=last["effect_id"],
            stop_reason=view["last_stop"]["reason"],
        )

    def request_id(self):
        return "SIMULATED-ONLY/rpc-3"

    def execute(self, request, started):
        FakeACP.turns += 1
        turn = "SIMULATED-ONLY/rpc-4"
        started(turn)
        body = json.loads(request["prompt"].split("\n", 1)[1])
        rows = [
            {
                "line": item["line"],
                "chinese": item["chinese"][:9],
                "latin": item["latin"][:10],
                "verdict": "证据不足",
                "note": "仅测试临时副本中的写回逻辑，不作学术判断。",
            }
            for item in body["rows"]
        ]
        return {"batch": body["batch"], "attempt": body["attempt"], "rows": rows}, {
            "turn": turn,
            "status": "completed",
            "observed": ["SIMULATION"],
        }


def try_review(db, job, doc):
    """Replay the retained checkpoint against a fake host, using only the temporary DB."""
    from kernel import rules
    from kernel.engine import verify_memory
    from kernel.memory import Memory
    from kernel.transfer import handoff
    from main import engine

    FakeACP.turns = 0
    with closing(Memory(db)) as mem:
        prior = mem.records("receipts")
        rules.configure(mem, "apply", rules.load(doc))
        outcome = handoff(engine(mem), job, FakeACP(None), True)
        require(
            outcome["result"] == "review_required" and mem.records("receipts") == prior,
            "expected_pending_candidate",
        )
    with closing(Memory(db)) as mem:
        review = mem.state()["active"]["review"]
        require(review["stages"] == ["核对疑点"], "unexpected_review")
        require(engine(mem).wake(job, FakeACP) == "review_required", "duplicate_claim")
        require(engine(mem).review(job, review["token"], True) == "closed", "not_closed")
    with closing(Memory(db, readonly=True)) as mem:
        s = mem.state()
        receipts, events = verify_memory(mem, s)
        require(
            receipts[:-1] == prior
            and FakeACP.turns == 1
            and s["done"] == len(prior) + 1
            and receipts[-1]["batch_id"] == "resp-4/D054/L11-12",
            "bad_review_receipt",
        )
        job.validate(
            s["plan"]["batches"][len(prior)], receipts[-1]["attempt_id"], receipts[-1]["answer"]
        )
        stages = [e["data"]["id"] for e in events if e["kind"] == "extension_step"]
        require(stages == ["核对疑点", "登记范围内成果"], "unexpected_stages")
        print(
            "SIMULATED ONLY",
            stages,
            "reopened",
            "dispatches",
            FakeACP.turns,
            "batch",
            receipts[-1]["batch_id"],
            "verified receipts",
            len(receipts),
        )


def rehearse(config, review=False):
    original = GuardedReview(config)
    original.inspect()
    original.check_inputs()
    require(fingerprint(original.db) == config["db_sha256"], "waiting_snapshot_required")
    with tempfile.TemporaryDirectory(prefix="automation02-rehearse-") as temp:
        folder = Path(temp).resolve()
        require(
            folder.parent == Path(tempfile.gettempdir()).resolve() and folder != original.home,
            "unsafe_temp",
        )
        home = folder / "instance"
        home.mkdir()
        shutil.copyfile(original.db, home / "memory.sqlite3")
        require(not original.db.samefile(home / "memory.sqlite3"), "not_isolated")
        if review:
            doc = Path(__file__).resolve().parents[1] / "extensions" / "限定范围示例.json"
            try_review(home / "memory.sqlite3", original.job, doc)
            require(fingerprint(original.db) == config["db_sha256"], "input_changed")
            return

        # Read the same isolated book inputs. Only a byte copy of the SQLite memory can be written.
        def build():
            job = GuardedReview(config)
            job.db = home / "memory.sqlite3"
            return job

        at = datetime(2026, 12, 31, 7, tzinfo=timezone.utc)
        decisions = []
        FakeACP.turns = 0
        with patch("jobs.guarded_review.Antigravity", FakeACP):
            for index, value in enumerate((0, 81, 81)):
                result = run_once(
                    folder / "test.sqlite3",
                    "SIMULATION",
                    build,
                    lambda _: {"remaining": value, "windows": {}},
                    lambda: {"absent": True},
                    lambda: at + timedelta(hours=index * 2),
                )
                decisions.append(result["decision"])
                require(result["decision"] != "needs_review", str(result.get("error")))
        check = build().inspect()
        require(
            decisions == ["wait_quota", "completed", "completed"] and FakeACP.turns == 1,
            "repeated_dispatch",
        )
        require(check["phase"] == "verified" and check["done"] == 3, "missing_report")
        require(fingerprint(original.db) == config["db_sha256"], "input_changed")
        print(
            "SIMULATED ONLY",
            decisions,
            "dispatches",
            FakeACP.turns,
            "batch",
            check["batch"],
            "revision",
            check["revision"],
            "receipts",
            check["done"],
            "input unchanged",
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binding", type=Path, required=True)
    parser.add_argument("--review", action="store_true", help="在临时副本演练条件复核")
    args = parser.parse_args()
    rehearse(json.loads(args.binding.read_text("utf-8-sig")), args.review)
