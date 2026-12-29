"""Synthetic D054 ledgers for the real edition history reader. No model or book access."""

from contextlib import closing
from pathlib import Path

from jobs.edition.adapter import _history
from jobs.review03 import archive, capability
from kernel.engine import control
from kernel.memory import Memory
from kernel03.graph import digest
from kernel03.runtime import Runtime
from main import engine
from verification.offline import Inventory, Local


class _OfflineCodex(Local):
    name = "codex-app-server"


class _LowQuota(_OfflineCodex):
    def quota(self):
        return 0


class _QuoteLengths(Inventory):
    def __init__(self, pairs):
        self.items = {
            f"resp-4/D054/L{n}-{n + 1}": [len(pairs[i]["latin"]) for i in (n, n + 1)]
            for n in (7, 9, 11)
        }

    def plan(self):
        return dict(super().plan(), task="synthetic-quote-lengths", adapter=_OfflineCodex.name)


def write_history(home: Path, pairs: dict) -> dict:
    """Create fresh archives in a temporary copy and read them back through both audits."""
    checkpoint = home / "checkpoint-02.sqlite3"
    job = _QuoteLengths(pairs)
    with closing(Memory(checkpoint, create=True)) as mem:
        mem.initialize(job.plan(), 10)
        control(mem, "enable")
        # The quota hold, resume and two receipts reproduce the required revision 26.
        runner = engine(mem)
        runner.wake(job, _LowQuota)
        control(mem, "resume")
        runner.wake(job, _OfflineCodex)
        runner.wake(job, _OfflineCodex)
        control(mem, "stop")

    answer = {
        "batch": "resp-4/D054/L11-12",
        "rows": [
            {"line": 11, "verdict": "大意相符"},
            {"line": 12, "verdict": "证据不足", "note": "第12行编号待核，保留异文"},
        ],
    }
    facts = {
        "answer": answer,
        "actor": "operator",
        "decision": "approve",
        "reviewed_hash": digest(answer),
        "proof": {"candidate": digest(answer)},
        "evidence": {"binding": {"adapter": "antigravity-acp"}},
    }
    seed = {
        "base": {"legacy": archive(checkpoint)},
        "fixed": {"source": {"rows": [pairs[11], pairs[12]]}},
        "contract": {
            "actions": {"fixture": capability("approved", [], list(facts))},
            "final_requires": list(facts),
        },
    }
    graph = {
        "id": "synthetic-review",
        "version": 1,
        "start": "review",
        "states": {
            "review": {"label": "模拟复核", "action": "fixture"},
            "accepted": {"label": "模拟批准", "final": True},
        },
        "edges": [{"id": "ok", "from": "review", "on": "approved", "to": "accepted"}],
    }
    with closing(Runtime(home / "prior-04.sqlite3", create=True)) as rt:
        rt.initialize(seed, graph)
        rt.control("resume")
        rt.step(lambda *_: facts)
    return _history(home, pairs)
