"""Operator-only entry for a frozen, isolated volume. No host activation or approval defaults."""

import argparse
from contextlib import closing
from pathlib import Path
import sys

from jobs.edition.preview_files import Evidence, parse, private_root
from jobs.registry import adapter_for
from kernel03.graph import digest, require
from kernel03.runtime import Runtime
from pull05 import packages, plan, publication
from pull05.broker import Broker, dbpath, policy

NAME = "project-translation-volume"


def open_volume(root, pin):
    project = Evidence(root).document("project.json", pin)
    job = adapter_for(NAME)
    rules = policy()
    packages.bind(
        job,
        rules,
        dict(id=NAME, version="1.5.0", digest=project["release"], policy=digest(rules)),
    )
    return job


def operate(home, event, action, packet, pin):
    e = Evidence(home)
    path = e.path(dbpath(home, event).name)
    with closing(Runtime(path, readonly=True)) as rt:
        _, _, seed = publication.inspect_order(rt, event)
        require(
            seed.get("business05") == NAME and seed["fixed"]["source"]["volume"] == pin,
            "卷任务或项目不符",
        )
    e.path("scheduler05.sqlite3")
    e.path("stops05.sqlite3")
    with closing(Broker(home, event)) as b:
        require(b.business == NAME and b.output, "须使用已冻结的卷任务")
        b.ensure_package()
        return b.output.operate(b, action, packet)


def command(root, pin, action, packet):
    job = open_volume(private_root(root), pin)
    if action in ("prepare", "enqueue"):
        require(job.catalog.default == "1.5.0", "未选择指定卷扩展，不能开批")
    if action == "next":
        return job.volume(root, pin).replay().view()
    if action == "prepare":
        return job.prepare_batch(root, pin, packet["target"])
    if action == "boundary":
        return job.boundary(root, pin, packet)
    if action == "seal":
        return job.seal(root, pin, packet["event"], packet["actor"])
    if action == "enqueue":
        vol = job.volume(root, pin).replay()
        proposed = vol.proposal()
        require(proposed and digest(proposed) == packet["target"], "错批次或无后继")
        home = vol.home
        e = Evidence(home)
        e.path("definitions05.sqlite3")
        e.path("scheduler05.sqlite3")
        definition = plan.active(home, vol.project["instance"])
        event = job.enqueue(home, definition, packet.get("previous"))
        return dict(event=event, home=home.name)
    n = packet["sequence"]
    require(type(n) is int and n >= 1, "须指定批序")
    home = private_root(root / f"batch-{n:04d}")
    return operate(home, packet["event"], action, packet.get("data", {}), pin)


def main(argv):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--pin", required=True)
    parser.add_argument(
        "action",
        choices=(
            "next",
            "prepare",
            "enqueue",
            "compare",
            "review",
            "decide",
            "merge",
            "deliver",
            "status",
            "seal",
            "boundary",
        ),
    )
    args = parser.parse_args(argv)
    packet = {}
    if args.action != "next":
        raw = sys.stdin.buffer.read(16385)
        require(len(raw) <= 16384, "操作说明超限")
        packet = parse(raw)
    return command(args.root, args.pin, args.action, packet)
