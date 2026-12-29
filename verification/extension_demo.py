"""Change only the external rule document, run the same core in disposable SQLite instances."""

import tempfile
from contextlib import closing
from pathlib import Path

from kernel import rules
from kernel.engine import control
from kernel.memory import Memory
from verification.offline import Inventory, Local


def compare(custom=None):
    from main import BASE, engine

    cases = []
    samples = BASE / "extensions"
    files = (
        (custom,) if custom is not None else (samples / "逐批示例.json", samples / "复核示例.json")
    )
    for source in (None, *files):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "instance.sqlite3"
            job = Inventory()
            with closing(Memory(path, create=True)) as mem:
                mem.initialize(job.plan(), None)
                if source:
                    rules.configure(mem, "apply", rules.load(source))
                control(mem, "enable")
                engine(mem).wake(job, Local)
            while True:
                with closing(Memory(path)) as reopened:
                    s = reopened.state()
                    review = (s["active"] or {}).get("review")
                    if not review:
                        flow = []
                        for event in reopened.records("events"):
                            if event["kind"] == "claim_confirmed":
                                flow.append("领取 " + event["batch_id"])
                            elif event["kind"] == "review_approved":
                                flow.append("模拟通过复核 · " + event["data"]["stage"])
                            elif event["kind"] == "close_confirmed":
                                flow.append("结案 " + event["batch_id"])
                        next_batch = s["plan"]["batches"][s["done"]]
                        blocks = rules.evaluate(
                            s.get("extension"), "before_claim", s, next_batch, Local.name
                        )
                        if blocks:
                            flow.append(
                                "拦截 "
                                + next_batch["id"]
                                + " · "
                                + "、".join(b["id"] for b in blocks)
                            )
                        if s["mode"] == "paused":
                            flow.append("已暂停")
                        elif not blocks:
                            flow.append("可领取 " + next_batch["id"])
                        cases.append(
                            {
                                "扩展": (s.get("extension") or {}).get("name", "未挂载"),
                                "路径": flow,
                                "回执数": len(reopened.records("receipts")),
                            }
                        )
                        break
                    # Simulated operator input only in this disposable demo.
                    engine(reopened).review(job, review["token"], True)
    return cases
