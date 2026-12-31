"""Operator interface to the pinned single-batch extension. No dispatch or publication."""

import argparse
from contextlib import closing
from pathlib import Path
import sys

from jobs.edition.preview_files import Evidence, parse, private_root
from jobs.registry import adapter_for
from kernel03.graph import require
from kernel03.runtime import Runtime
from pull05 import packages, plan, publication
from pull05.broker import Broker, dbpath

NAME = "project-translation-formal"


def operate(home: Path, event: str, action: str, packet: dict) -> dict:
    """Open only the named order. Rebind its frozen package before using any output hook."""
    private_root(home)
    path = Evidence(home).path(dbpath(home, event).name)
    # Reject other business identities before Broker can attach a writable stop ledger.
    with closing(Runtime(path, readonly=True)) as rt:
        _, _, seed = publication.inspect_order(rt, event)
        require(seed.get("business05") == NAME, "仅允许新正式单批任务")
    with closing(Broker(home, event)) as broker:
        require(broker.business == NAME and broker.output, "仅允许新正式单批任务")
        broker.ensure_package()
        return broker.output.operate(broker, action, packet)


def enqueue(home: Path, name: str, previous: str | None = None) -> dict:
    """Use an explicitly installed manual plan and its previously bound session."""
    private_root(home)
    Evidence(home).path("definitions05.sqlite3")
    d = plan.active(home, name)
    require(d["business"] == NAME, "计划未选择正式包")
    adapter = adapter_for(NAME)
    packages.bind(adapter, plan.rules_for(d))
    return dict(event=adapter.enqueue(home, d, previous))


def main(argv: list[str]) -> dict:
    """Read one bounded JSON decision on stdin. Never store review tokens in files."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--home", type=Path, required=True)
    commands = parser.add_subparsers(dest="action", required=True)
    queue = commands.add_parser("enqueue")
    queue.add_argument("--plan", required=True)
    queue.add_argument("--previous")
    for action in ("compare", "review", "decide", "merge", "deliver", "status"):
        commands.add_parser(action).add_argument("--event", required=True)
    args = parser.parse_args(argv)
    if args.action == "enqueue":
        return enqueue(args.home, args.plan, args.previous)
    packet = {}
    if args.action not in ("compare", "status"):
        raw = sys.stdin.buffer.read(16385)
        require(len(raw) <= 16384, "操作说明超限")
        packet = parse(raw)
    return operate(args.home, args.event, args.action, packet)
