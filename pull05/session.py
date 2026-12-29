"""Resolve the current host identity before dispatching an agent command."""

import os
from contextlib import closing
from pathlib import Path

from kernel03.graph import require
from pull05.broker import Broker
from pull05.monitor import button_window
from pull05.plan import check_binding


def session(host: str) -> str | None:
    """Read a host-provided thread ID without accepting a caller override."""
    names = (
        ["CODEX_THREAD_ID"]
        if host == "codex"
        else ["ANTIGRAVITY_CONVERSATION_ID", "ANTIGRAVITY_AGENT_ID", "AGENT_CONVERSATION_ID"]
    )
    return next((os.environ[k] for k in names if os.environ.get(k)), None)


def tools(home: Path, host: str):
    """Bind the one-shot JSON client and MCP to the same per-request checks."""

    def handle(name, args):
        with closing(Broker(home, args["event"])) as b:
            target = session(host)
            require(target is not None, "宿主未提供会话 ID，不能从该入口领取")
            if b.seed.get("definition05"):
                check_binding(b.home, host, target, Path.cwd())
            if name == "claim":
                require(b.meta()["notify"] != "pending", "事件尚未触发")
            result = b.handle(name, args, host, target)
            if name == "claim":
                return button_window(b) or result
            if name == "status" and b.meta().get("watch", {}).get("continuation"):
                with b.transaction() as m:
                    if (
                        m["phase"] != "claimed"
                        or m.get("status_probe")
                        or m["watch"]["generation"] != m["generation"]
                    ):
                        return result
                    m["status_probe"] = True
                    b.log("status_probe", generation=m["generation"])
                return button_window(b) or result
            return result

    return handle
