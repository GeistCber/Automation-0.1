"""Explicit operations for a new routed project. No host activation or auto-approval."""

import argparse
from contextlib import closing
from pathlib import Path
import sys

from automation.plugins import registered
from jobs.edition.preview_files import Evidence, parse, private_root
from jobs.edition.volume import FINAL, operate
from jobs.registry import adapter_for
from kernel03.graph import digest, encode, require
from pull05 import packages, plan
from pull05.broker import policy

NAME = "project-translation-route"
VERSION = "1.7.0"


def command(root, pin, action, data, *, receive=False):
    business, version = ("project-translation-receive", "1.8.0") if receive else (NAME, VERSION)
    e = Evidence(private_root(root))
    route = e.document("route.json", pin)
    charter = route["charter"]
    project = e.document("charter.json", charter)["project"]
    spec = e.document("project.json", project)
    job = adapter_for(business)
    rules = policy()
    packages.bind(
        job, rules, dict(id=business, version=version, digest=spec["release"], policy=digest(rules))
    )
    vol = job.volume(root, project)
    require(digest(vol.route) == pin, "路线摘要漂移")
    if action in FINAL:
        return job.finish(root, project, charter, action, data)
    if action == "next":
        view = vol.replay().view()
        if job.exists(root / "final"):
            require(view["action"] == "end", "缺少正式批次")
            status = job.finish(root, project, charter, "inspect", {})
            view.update(project_complete=status["project_complete"], closure=status)
        return view
    require(
        action == "status"
        or not any(job.exists(root / k) for k in ("auxiliary", "collation", "final")),
        "已开始分线或结案，禁止重发",
    )
    if action in ("prepare", "enqueue"):
        require(job.catalog.default == version, "未选择指定路线版本")
        view = vol.replay()
        batch = view.proposal()
        require(batch and digest(batch) == data["target"], "非本批指定目标或无后继")
        if action == "prepare":
            return job.prepare_batch(root, project, data["target"])
        home = view.home
        for name in ("definitions05.sqlite3", "scheduler05.sqlite3"):
            Evidence(home).path(name)
        frozen = plan.active(home, spec["instance"])
        return dict(home=home.name, event=job.enqueue(home, frozen, data.get("previous")))
    if action == "boundary":
        return job.boundary(root, project, data)
    if action == "seal":
        return job.seal(root, project, data["event"], data["actor"])
    n = data["sequence"]
    require(type(n) is int and 1 <= n <= len(route["steps"]), "批序越界")
    home = private_root(root / f"batch-{n:04d}")
    batch = Evidence(home).document("batch.json")
    require(batch["route"] == pin and batch["sequence"] == n, "原批次路线已改变")
    if action == "permit":
        from kernel03.runtime import Runtime
        from pull05 import publication
        from pull05.broker import dbpath

        require(receive and set(data) == {"sequence", "event"}, "仅可预览正文接收许可")
        source = Evidence(home)
        event = data["event"]
        name = dbpath(home, event).name
        with source.database(name), closing(Runtime(source.path(name), readonly=True)) as rt:
            m, state, seed = publication.inspect_order(rt, event)
            require(
                seed.get("business05") == business
                and seed["package05"]["digest"] == spec["release"]
                and seed["fixed"]["source"]["volume"] == project
                and seed["fixed"]["source"]["route"] == pin,
                "原包或路线不符",
            )
            return job.grant_preview(home, seed, m, state["facts"]["request"])
    return operate(home, data["event"], action, data.get("data", {}), project, business=business)


def main(argv):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--pin", required=True)
    parser.add_argument("--receive", action="store_true", help="仅适用于明确选择正文接收版的新根")
    parser.add_argument(
        "action",
        choices=(
            "next",
            "prepare",
            "enqueue",
            "seal",
            "boundary",
            "compare",
            "review",
            "decide",
            "merge",
            "deliver",
            "status",
            "permit",
            *FINAL,
        ),
    )
    args = parser.parse_args(argv)
    data = {}
    if args.action not in ("next", "inspect"):
        limit = 1 << 20 if args.action == "submit-line" else 16384
        raw = sys.stdin.buffer.read(limit + 1)
        require(len(raw) <= limit, "操作说明超限")
        data = parse(raw)
    return command(args.root, args.pin, args.action, data, receive=args.receive)


if __name__ == "__main__":
    try:
        with registered():
            print(encode(main(sys.argv[1:])))
    except (KeyError, TypeError, ValueError, OSError, RuntimeError) as exc:
        print("未执行 · " + str(exc), file=sys.stderr)
        raise SystemExit(2) from None
