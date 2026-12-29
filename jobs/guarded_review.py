"""Guard the single, specifically authorized report. Never write an input file."""

import hashlib
from contextlib import closing
from pathlib import Path

from adapters.antigravity_acp import Antigravity
from config import TRANSLATION_DIR
from jobs.descartes import Review, read
from kernel.engine import Engine, current, digest, verify_memory
from kernel.memory import Memory
from kernel.transfer import checkpoint, describe, handoff


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def fingerprint(path, algorithm="sha256"):
    value = hashlib.new(algorithm)
    with path.open("rb") as stream:
        for part in iter(lambda: stream.read(1024 * 1024), b""):
            value.update(part)
    return value.hexdigest()


def propose(home, exe, name):
    """Print an inspectable, non-authorizing binding for this one pending batch."""
    home, exe = home.resolve(strict=True), exe.resolve(strict=True)
    db = home / "memory.sqlite3"
    with closing(Memory(db, readonly=True)) as mem:
        view, ack = checkpoint(mem)
        s = mem.state()
        receipts, events = verify_memory(mem, s)
    proposal = dict(
        task=name,
        home=home.as_posix(),
        agy=exe.as_posix(),
        agy_sha512=fingerprint(exe, "sha512"),
        instance=s["instance_id"],
        revision=s["revision"],
        done=s["done"],
        batch=ack["next_batch"],
        db_sha256=fingerprint(db),
        plan_digest=digest(s["plan"]),
        event_digest=digest(events),
        receipt_digest=digest(receipts),
        view_digest=digest(view),
    )
    review = GuardedReview(proposal)
    review.check_inputs()
    review.inspect()
    return proposal


class GuardedReview:
    def __init__(self, config):
        self.c = config
        self.home = Path(config["home"]).resolve(strict=True)
        self.db = self.home / "memory.sqlite3"
        source = self.home / "哲学著作首版中译"
        original = Path("D:/书/哲学著作首版中译").resolve()
        require(
            self.home == Path(config["home"])
            and not self.home.is_relative_to(original)
            and source.resolve(strict=True) != original
            and source.resolve() == source
            and self.db.resolve(strict=True) == self.db
            and self.db.stat().st_nlink == 1,
            "unsafe_binding",
        )
        self.job = Review(source)
        self.exe = Path(config["agy"])

    def verify_binary(self):
        require(
            self.exe.resolve(strict=True) == self.exe
            and fingerprint(self.exe, "sha512") == self.c["agy_sha512"],
            "agy_changed",
        )

    def inspect(self):
        c = self.c
        with closing(Memory(self.db, readonly=True)) as mem, mem.db:
            mem.db.execute("BEGIN")
            s = mem.state()
            receipts, events = verify_memory(mem, s)
            n, rev = c["done"], c["revision"]
            require(
                s["instance_id"] == c["instance"]
                and digest(s["plan"]) == c["plan_digest"]
                and digest(events[:rev]) == c["event_digest"]
                and digest(receipts[:n]) == c["receipt_digest"],
                "unexpected_history",
            )
            require(not s["active"], "pending_attempt")
            require(
                mem.db.execute("PRAGMA integrity_check").fetchall() == [("ok",)], "sqlite_integrity"
            )
            if s["done"] == n:
                require(
                    s["revision"] == rev
                    and current(s)["id"] == c["batch"]
                    and len(s["plan"]["batches"]) == n + 1
                    and fingerprint(self.db) == c["db_sha256"],
                    "checkpoint_changed",
                )
                view, ack = describe(mem, s)
                require(
                    digest(view) == c["view_digest"]
                    and ack["previous_executor"] == "codex-app-server"
                    and ack["next_batch"] == c["batch"],
                    "checkpoint_mismatch",
                )
                return {"phase": "waiting", "revision": rev, "next": c["batch"]}
            require(
                s["done"] == n + 1 and current(s) is None and s["reason"] == "all_accepted",
                "unexpected_progress",
            )
            rec = receipts[-1]
            binding = rec["binding"]
            trace = {
                e["kind"]: e["data"] for e in events[rev:] if e["attempt_id"] == rec["attempt_id"]
            }
            (transfer,) = [e["data"] for e in events[rev:] if e["kind"] == "handoff_confirmed"]
            expected = dict(
                instance=c["instance"],
                revision=rev,
                previous_executor="codex-app-server",
                last_batch=receipts[n - 1]["batch_id"],
                last_effect=receipts[n - 1]["effect_id"],
                stop_reason="manual_hold",
                next_batch=c["batch"],
            )
            require(
                transfer["view_digest"] == c["view_digest"]
                and transfer["ack"] == expected
                and rec["batch_id"] == c["batch"]
                and binding["adapter"] == "antigravity-acp"
                and transfer["executor"] == binding["adapter"]
                and transfer["session"] == binding["thread"] == trace["execution_started"]["thread"]
                and trace["turn_accepted"]["turn"]
                == rec["transport"]["turn"]
                != transfer["request"]
                and trace["candidate_located"]["result_revision"] == rec["result_revision"]
                and rec["transport"]["status"] == "completed",
                "handoff_proof_conflict",
            )
            self.check_inputs()
            for batch, receipt in zip(s["plan"]["batches"], receipts):
                self.job.validate(batch, receipt["attempt_id"], receipt["answer"])
            return {
                "phase": "verified",
                "revision": s["revision"],
                "done": s["done"],
                "batch": rec["batch_id"],
                "model": binding["model"],
                "thread": binding["thread"],
                "turn": rec["transport"]["turn"],
                "effect": rec["effect_id"],
                "result_digest": rec["result_revision"],
            }

    def check_inputs(self):
        require(digest(self.job.plan()) == self.c["plan_digest"], "copy_changed")

    def dispatch(self, before_resume):
        self.check_inputs()
        with closing(Memory(self.db)) as mem, Antigravity(self.exe) as host:
            require((host.bind()["model"] or "").startswith("gemini-"), "unmatched_quota_group")
            engine = Engine(
                mem,
                read(TRANSLATION_DIR / "automation.json"),
                read(TRANSLATION_DIR / "lifecycle.json"),
            )
            result = handoff(
                engine,
                self.job,
                host,
                True,
                expected_view=self.c["view_digest"],
                before_resume=before_resume,
            )
            require(result["result"] == "closed", "handoff_not_closed")
