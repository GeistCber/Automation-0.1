"""Another job with the same report lifecycle. No account or book files needed."""

import tempfile
from contextlib import closing
from pathlib import Path

from kernel.engine import control, digest, summary
from kernel.memory import Memory, uid


class Inventory:
    items = {"A": [2, 3], "B": [5, 8]}

    def plan(self):
        return {
            "definition": "inventory-demo",
            "task": "stock-count",
            "effect": "review_report",
            "flag": "candidate_found",
            "action": "review_candidate",
            "adapter": "offline",
            "input_revision": digest(self.items),
            "validator": "count-v1",
            "batches": [{"id": key} for key in self.items],
        }

    def request(self, batch, attempt):
        return self.items[batch["id"]]

    def validate(self, batch, attempt, answer):
        if answer != sum(self.items[batch["id"]]):
            raise ValueError("合计不符")


class Local:
    name = "offline"

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass

    def bind(self):
        return {"thread": uid()}

    def quota(self):
        return 80

    def execute(self, request, started):
        turn = uid()
        started(turn)
        return sum(request), {"turn": turn, "status": "completed"}


def demo():
    from main import engine

    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "demo.db"
        job = Inventory()
        with closing(Memory(path, create=True)) as mem:
            mem.initialize(job.plan(), None)
            control(mem, "enable")
            engine(mem).wake(job, Local)
            paused = control(mem, "stop")
        with closing(Memory(path)) as mem:
            blocked = engine(mem).wake(job, Local)
            control(mem, "resume")
            engine(mem).wake(job, Local)
            return {
                "demo": "离线盘点。只使用临时数据库，不连接 Codex。",
                "暂停后待办": paused["next"],
                "重新打开后尝试派发": blocked,
                "恢复后回执": {r["batch_id"]: r["answer"] for r in mem.records("receipts")},
                "结果": summary(mem.state())["reason"],
            }
