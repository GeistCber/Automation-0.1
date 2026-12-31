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
BOOK = "project-translation-book"
FINAL = ("track", "submit-line", "check-line", "inspect", "compile", "approve", "close")


def open_volume(root, pin, *, book=False):
    project = Evidence(root).document("project.json", pin)
    business, version = (BOOK, "1.6.0") if book else (NAME, "1.5.0")
    job = adapter_for(business)
    rules = policy()
    packages.bind(
        job,
        rules,
        dict(id=business, version=version, digest=project["release"], policy=digest(rules)),
    )
    return job


def operate(home, event, action, packet, pin, *, business=NAME):
    e = Evidence(home)
    path = e.path(dbpath(home, event).name)
    with closing(Runtime(path, readonly=True)) as rt:
        _, _, seed = publication.inspect_order(rt, event)
        require(
            seed.get("business05") == business and seed["fixed"]["source"]["volume"] == pin,
            "卷任务或项目不符",
        )
    e.path("scheduler05.sqlite3")
    e.path("stops05.sqlite3")
    with closing(Broker(home, event)) as b:
        require(b.business == business and b.output, "须使用已冻结的卷任务")
        b.ensure_package()
        return b.output.operate(b, action, packet)


def command(root, pin, action, packet, *, book=False):
    private_root(root)
    if book:
        charter = pin
        pin = Evidence(root).document("charter.json", charter)["project"]
    job = open_volume(root, pin, book=book)
    if book:
        if action in FINAL:
            return job.finish(root, pin, charter, action, packet)
        require(digest(job.volume(root, pin).charter) == charter, "整卷项目契约不符")
        require(
            action in ("next", "status")
            or not any(job.exists(root / k) for k in ("auxiliary", "collation", "final")),
            "已进入独立分线或整卷验收，禁止重发或改写正式批次",
        )
    if action in ("prepare", "enqueue"):
        require(job.catalog.default == ("1.6.0" if book else "1.5.0"), "未选择指定卷扩展，不能开批")
    if action == "next":
        result = job.volume(root, pin).replay().view()
        if book and job.exists(root / "final"):
            require(result["action"] == "end", "已开始整卷交付，原批次证据不全")
            status = job.finish(root, pin, charter, "inspect", {})
            result.update(project_complete=status["project_complete"], closure=status)
        return result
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
    return operate(
        home,
        packet["event"],
        action,
        packet.get("data", {}),
        pin,
        business=BOOK if book else NAME,
    )


def main(argv, *, book=False):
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
            *(FINAL if book else ()),
        ),
    )
    args = parser.parse_args(argv)
    packet = {}
    if args.action not in ("next", "inspect"):
        limit = 1 << 20 if args.action == "submit-line" else 16384
        raw = sys.stdin.buffer.read(limit + 1)
        require(len(raw) <= limit, "操作说明超限")
        packet = parse(raw)
    return command(args.root, args.pin, args.action, packet, book=book)
