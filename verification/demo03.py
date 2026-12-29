"""A second business domain, without D054, accounts or a live scheduled job."""

import tempfile
from contextlib import closing
from pathlib import Path

from kernel03.graph import load, require
from kernel03.runtime import Runtime

FLOWS = Path(__file__).resolve().parents[1] / "extensions" / "inventory"
SAMPLE = {
    "items": [2, 3],
    "contract": {
        "actions": {
            "sum": {"needs": [], "writes": ["total"], "event": "counted"},
            "verify": {"needs": ["total"], "writes": ["verified"], "event": "matched"},
        },
        "final_requires": ["verified"],
    },
}


def count(action, seed, facts, token):
    if action == "sum":
        return {"total": sum(seed["items"])}
    require(action == "verify" and facts["total"] == sum(seed["items"]), "库存不符")
    return {"verified": facts["total"]}


def demo():
    with tempfile.TemporaryDirectory() as folder:
        db = Path(folder) / "inventory.sqlite3"
        with closing(Runtime(db, create=True)) as rt:
            rt.initialize(SAMPLE, load(FLOWS / "v1.json"))
            rt.control("resume")
            rt.step(count)
            old = rt.control("pause")
        with closing(Runtime(db)) as rt:
            flow = load(FLOWS / "v2.json")
            plan = rt.migrate(flow, "confirm", old["rev"])
            mid = rt.migrate(flow, "confirm", old["rev"], apply=plan["confirmation"])
            require(mid["facts"] == old["facts"] and mid["mode"] == "paused", "迁移改变了记忆")
        with closing(Runtime(db)) as rt:
            current = rt.control("resume")
            rt.advance(current["entry"], "accept")
            last = rt.step(count)
            return {
                "演示": "独立临时盘点，模拟确认，不连接模型",
                "迁移前": old["stage"],
                "迁移后": mid["stage"],
                "保留的合计": mid["facts"]["total"],
                "结果": last["mode"],
                "核验": rt.audit(),
            }
