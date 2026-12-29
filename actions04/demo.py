"""Exercise all protocol steps offline, including an explicitly simulated decision."""

from contextlib import closing
from pathlib import Path
import tempfile

from kernel03.graph import load, require
from kernel03.runtime import Runtime
from .host import Host, ROOT


def demo_seed():
    source = {
        "mode": "demo",
        "batch": {"id": "sample", "lines": [1], "AT_VII": "-", "PA": "-"},
        "attempt": "sample",
        "rows": [{"line": 1, "latin": "Exemplum.", "chinese": "离线演示文本。"}],
    }
    return {
        "mode": "demo",
        "fixed": {"source": source},
        "model_limit": 0,
        "grants": {
            "text.prepare": "local",
            "sample.review": "local",
            "text.verify": "local",
            "human.review": "decision",
        },
        "required": ["answer", "evidence", "proof", "decision", "reviewed_hash"],
    }


def demo_flow():
    graph = load(ROOT / "review.json")
    graph["states"]["model"]["action"] = "sample.review"
    return graph


def demo():
    with tempfile.TemporaryDirectory() as temp:
        path = Path(temp) / "demo.sqlite3"
        host, flow = Host(), demo_flow()
        with closing(Runtime(path, create=True)) as rt:
            rt.initialize(host.bind(demo_seed(), flow), flow)
            rt.control("resume")
            host.step(rt)
            candidate = host.step(rt)
            paused = rt.control("pause")
        with closing(Runtime(path)) as rt:
            require(host.step(rt) == paused, "暂停时状态变化")
            rt.control("resume")
            human = host.step(rt)
            require(human["facts"]["answer"] == candidate["facts"]["answer"], "候选发生变化")
            final = host.decide(rt, human["entry"], "approve", "simulation")
            return {
                "演示": "离线样例，模拟人工通过，不调用模型",
                "重启前": paused["stage"],
                "重启后": human["stage"],
                "结果": final["stage"],
                "audit": rt.audit(),
            }
