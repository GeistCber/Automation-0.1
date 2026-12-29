"""Keep delayed work on the lifecycle selected when its event was enqueued."""

from contextlib import closing
import json

from jobs.registry import adapter_for
from kernel03.graph import digest, encode, load, require, validate_header
from kernel03.runtime import Runtime
from pull05.scheduler import Scheduler


# Pre-snapshot root events have no record of the original default. Only allow
# the reviewed compatibility baseline (fad58ae), never an arbitrary new default.
LEGACY_DEFAULTS = {
    "edition": "7206699fb0fb95c82d117369bbe6de8527973d9856fc2f5e2e328ba80a43afb5",
    "inventory": "aaa058c451eecf18659b512720d42a47ff2b75a159f9bd2a9265957a59c47a1e",
    "translation": "668be7880d1c7cf4cdbd2b5014fe3e5df680d6ca226dac3b8d69e61cd6f5cb00",
}


def enqueue(queue, key, trigger, payload, definition, due):
    """Commit the event and its default graph together. Replays keep the original key body."""
    with queue.box.atomic():
        graph = None
        if definition["flow"] is None:
            prior = queue.db.execute("SELECT event FROM wake_events WHERE key=?", (key,)).fetchone()
            if prior:
                original = queue.get(prior[0])["payload"]
                if "flow_hash" in original:
                    payload["flow_hash"] = original["flow_hash"]
            else:
                graph = load(adapter_for(definition["business"]).flow_path)
                validate_header(graph)
                payload["flow_hash"] = digest(graph)
        event = queue.enqueue(
            key, trigger, target=payload["thread"], scope=payload["name"], payload=payload, due=due
        )
        if graph is not None:
            queue.db.execute(
                "INSERT INTO queued_flows(event,plan,body) VALUES(?,?,?)",
                (event, payload["plan"], encode(graph)),
            )
        return event


def resolve(home, event, attempt, definition, predecessor):
    """Resolve only a pending creation. Existing work orders own their runtime graph."""
    from pull05.broker import dbpath

    with Scheduler(home) as queue:
        row = queue.get(event)
        payload = row["payload"]
        require(
            row["attempt"] == attempt
            and payload["plan"] == digest(definition)
            and row["parent"] == (predecessor["event"] if predecessor else None),
            "排队流程与当前定义、尝试或前序工作单不符",
        )
        if predecessor:
            # The audited parent is also the only authoritative graph for an old chain.
            parent = queue.get(row["parent"])
            require(
                parent["payload"].get("flow_hash") == payload.get("flow_hash"),
                "前后批次的流程摘要不一致",
            )
            with closing(Runtime(dbpath(home, row["parent"]), readonly=True)) as rt:
                graph = rt.graph(rt.state())
        else:
            saved = queue.db.execute(
                "SELECT plan,body FROM queued_flows WHERE event=?", (event,)
            ).fetchone()
            if "flow_hash" not in payload:
                business = definition["business"]
                graph = load(adapter_for(business).flow_path)
                require(
                    not saved and digest(graph) == LEGACY_DEFAULTS.get(business),
                    "旧事件未冻结流程，默认图与兼容基线不符，请保留原单并核对",
                )
                return graph
            require(saved and saved[0] == payload["plan"], "排队流程快照缺失或定义不符")
            graph = json.loads(saved[1])
        if "flow_hash" in payload:
            require(digest(graph) == payload["flow_hash"], "排队流程快照摘要不符")
        return graph
