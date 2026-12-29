"""Reopen a paused lab case and challenge the dispatch guard without sending anything."""

import argparse
from contextlib import closing
import json
from pathlib import Path
import shutil
import sqlite3
from tempfile import TemporaryDirectory
from unittest.mock import patch

from pull05.dispatch import issue
from jobs.review03 import safe_home
from kernel03.graph import require
from pull05.broker import Broker, create, dbpath
from pull05.monitor import check


def verify(home, event):
    home = safe_home(home)
    case = dbpath(home, event)
    require((home / "stops05.sqlite3").is_file() and case.is_file(), "需要停止库和工作单")
    with closing(Broker(home, event)) as b:
        before = b.status()
        require(
            before["phase"] == before["runtime_mode"] == "paused"
            and before["blocked"]
            and not before["lease_active"]
            and before["stop"]["reason"] == "native_interrupt"
            and before["events"].count("native_stop") == before["events"].count("revoked") == 1
            and b.rt.state()["pending"]["status"] == "held",
            "需要仅一次原生停止的实验实例",
        )
        b.audit()
        channel = b.meta().get("watch", {}).get("channel")
        if channel == "dual" and before["stop"]["proof"]["source"] == "codex.Interrupt":
            require("stop_duplicate" in before["events"], "仅收到钩子，不能用验收工具补写第二路")
        require(
            check(b) == ("hook_only" if channel == "hook" else "paused") and before == b.status(),
            "重复观察发生写入",
        )
        owner = b.meta()["thread"]
    with (
        TemporaryDirectory(prefix="pause05-") as folder,
        patch("pull05.dispatch.wake", side_effect=AssertionError("拒绝任何真实通知")) as sender,
    ):
        temp = Path(folder).resolve()
        for f in (
            case,
            home / "stops05.sqlite3",
            home / "checkpoint-02.sqlite3",
            home / "prior-04.sqlite3",
        ):
            if not f.exists() and f.name == "prior-04.sqlite3":
                continue
            require(f.resolve() == f and f.stat().st_nlink == 1, "仅允许独立实验文件")
            with (
                closing(sqlite3.connect(f.as_uri() + "?mode=ro", uri=True)) as src,
                closing(sqlite3.connect(temp / f.name)) as dst,
            ):
                src.backup(dst)
        books = home / "哲学著作首版中译"
        require(
            books.resolve() == books and not any(p.resolve() != p for p in books.rglob("*")),
            "副本含外部链接",
        )
        shutil.copytree(books, temp / books.name)
        require(issue(home, event)["delivery"] == "suppressed", "重开后允许同号派发")
        trials = []
        for host in ("codex", "antigravity"):
            thread = owner if host == before["host"] else "22222222-2222-4222-8222-222222222222"
            retry = create(temp, host, thread)
            require(issue(temp, retry)["delivery"] == "suppressed", "允许切换编号绕过停止")
            with closing(Broker(temp, retry)) as fresh:
                require(fresh.blocked(), "新工作单未受范围锁保护")
                try:
                    fresh.handle("claim", {"event": retry}, host, thread)
                except ValueError as exc:
                    require("该批任务已停止" in str(exc), "领取未命中停止规则")
                else:
                    raise AssertionError("领取绕过停止")
                trials.append(host)
        sender.assert_not_called()
    with closing(Broker(home, event)) as b:
        require(b.status() == before, "原实验状态发生变化")
    return {
        "case": event[:8],
        "revision": before["revision"],
        "phase": before["phase"],
        "claims": before["claims"],
        "replay": "suppressed",
        "new_keys_blocked": trials,
        "sent": 0,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--home", required=True, type=Path)
    parser.add_argument("--event", required=True)
    args = parser.parse_args()
    print(json.dumps(verify(args.home, args.event)))
