"""Test installed review definitions on fresh temporary copies, with no live model."""

import argparse
from contextlib import closing
import json
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory

from pull05.dispatch import issue
from jobs.review03 import safe_home
from kernel03.graph import require
from pull05 import plan, relay, scheduler, transfer
from pull05.broker import Broker
from pull05.exercise import FIRST, SECOND, SAMPLES, receive


def check(source):
    source = safe_home(source)
    template = SAMPLES / "review-plan.json"
    definition = plan.read_definition(template)
    with TemporaryDirectory(prefix="review05-") as raw:
        root = Path(raw).resolve()
        a, b = root / "source", root / "receiver"
        for dst, host, thread in ((a, "codex", FIRST), (b, "antigravity", SECOND)):
            dst.mkdir()
            for name in ("checkpoint-02.sqlite3", "prior-04.sqlite3", "哲学著作首版中译"):
                original = source / name
                require(original.resolve(strict=True) == original, "副本材料不独立")
                if original.is_dir():
                    require(all(x.resolve() == x for x in original.rglob("*")), "副本包含链接")
                    shutil.copytree(original, dst / name)
                else:
                    shutil.copyfile(original, dst / name)
            plan.install(dst, definition)
            plan.bind(dst, host, thread, dst)
        event = relay.schedule(a, "copy-test", definition["name"], "codex", FIRST, "external")
        with scheduler.Scheduler(a) as queue:
            queue.presence(FIRST, "online")
        scheduler.run_once(a)
        relay.deliver(a, event, 80)
        with closing(Broker(a, event)) as first:
            token, confirm = receive(first)
            confirm()
            first.control("correct", text="第十二行编号疑点必须保留")
            details = confirm()
            material = first.seed["fixed"]["source"]
            row = material["rows"][0]
            first.handle(
                "progress",
                {
                    "event": event,
                    "token": token,
                    "line": row["line"],
                    "latin": row["latin"][:18],
                    "chinese": row["chinese"][:18],
                },
                "codex",
                FIRST,
            )
            first.control("pause")
        path = root / "snapshot.json"
        old = transfer.export_snapshot(a, event, path)
        portable = path.read_text("utf-8")
        require(
            all(v not in portable for v in (token, details["submit_token"], FIRST, SECOND, str(a))),
            "不应携带本机信息",
        )
        transfer.restore_snapshot(
            b, path, old["digest"], "antigravity", SECOND, definition=template
        )
        with closing(Broker(b, event)) as second:
            old_state = second.status()
            require(old_state["blocked"] and not old_state["lease_active"], "目标未冻结")
            require(
                issue(b, event, local_outbox=True, remaining=80)["delivery"] == "suppressed",
                "停止失效",
            )
            require(len(second.meta()["transfer05"]["progress"]) == 1, "进度丢失")
            second.control("resume")
        issue(b, event, local_outbox=True, remaining=80)
        with closing(Broker(b, event)) as second:
            fresh, confirm = receive(second)
            received = confirm()
            require(
                fresh != token
                and received["submit_token"] != details["submit_token"]
                and received["instruction"] == details["instruction"]
                and received["terms"] == details["terms"]
                and received["work"] == details["work"]
                and received["prior_open_questions"] == details["prior_open_questions"],
                "工作内容或令牌不符",
            )
            resume = received["resume"]
            require(
                resume["last_stop"] == "manual_hold"
                and resume["progress"]["matched"] == [{"line": 11, "pairs": 1}]
                and resume["progress"]["next_unmatched_line"] == 12,
                "未从确认回执中读到上次进度",
            )
            row = next(
                r
                for r in second.seed["fixed"]["source"]["rows"]
                if r["line"] == resume["progress"]["next_unmatched_line"]
            )
            args = {
                "event": event,
                "line": row["line"],
                "latin": row["latin"][:18],
                "chinese": row["chinese"][:18],
            }
            try:
                second.handle("progress", {**args, "token": token}, "antigravity", SECOND)
            except ValueError as exc:
                require("令牌失效" in str(exc), "未按旧令牌拒绝")
            else:
                raise AssertionError("旧令牌未失效")
            accepted = second.handle("progress", {**args, "token": fresh}, "antigravity", SECOND)
            second.audit()
            return {
                "mode": "翻译副本、本机两目录、离线模拟宿主",
                "batch": old_state["batch"],
                "stopped_after_import": old_state["phase"],
                "old_lease_rejected": True,
                "preserved_progress": resume["progress"]["matched"],
                "reason": resume["last_stop"],
                "next_line": row["line"],
                "progress": accepted["status"],
                "retained_issue_lines": [r["line"] for r in received["prior_open_questions"]],
            }


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--home", required=True, type=Path)
    print(json.dumps(check(p.parse_args().home), ensure_ascii=False))
