"""Operator-only release management. Agent input cannot register or select code."""

import argparse
from contextlib import closing
import difflib
import json
from pathlib import Path
import sqlite3

from jobs.compatibility import BUILTIN, BUSINESS
from kernel03.graph import digest, require
from . import catalog, plugins


def _list():
    items = catalog.records()
    item = items.setdefault(BUSINESS, dict(id=BUILTIN.name, default=BUILTIN.default, approved={}))
    item["approved"].update(BUILTIN.approved)
    return items


def _view(folder, manifest):
    return dict(path=str(folder), digest=digest(manifest), manifest=manifest)


def _show(business, version):
    return _view(*catalog.verify(business, version))


def _inspect(path):
    manifest, _ = catalog.inspect(path)
    return _view(path.absolute(), manifest)


def _difference(before, after):
    def lines(item):
        return json.dumps(
            item["manifest"], sort_keys=True, ensure_ascii=False, indent=2
        ).splitlines()

    a, b = before["manifest"], after["manifest"]
    require(a["id"] == b["id"], "只能比较同一扩展的版本")
    return dict(
        previous=before["digest"],
        proposed=after["digest"],
        prompt_changed=a["prompt"] != b["prompt"],
        diff=list(
            difflib.unified_diff(
                lines(before), lines(after), a["version"], b["version"], lineterm=""
            )
        ),
    )


def _bound(home, event):
    """Show a stored work order's binding, without executing even its approved code."""
    from jobs.registry import safe_home
    from kernel03.runtime import Runtime
    from pull05.broker import dbpath
    from pull05.runtime_compat import installed_code

    with closing(Runtime(dbpath(safe_home(home), event), readonly=True)) as rt:
        rt.audit()
        state = rt.state()
        seed = rt.inputs(state)
        meta = json.loads(rt.db.execute("SELECT body FROM binding WHERE one=1").fetchone()[0])
        require(meta["event"] == event, "工作单与事件不符")
    pin = seed.get("package05")
    require(pin, "旧单没有显式包绑定，不推测执行版本")
    business = seed["business05"]
    folder, manifest = catalog.verify(business, pin["version"])
    require(
        manifest["id"] == pin["id"]
        and digest(manifest) == pin["digest"]
        and pin["policy"] == digest(seed["delivery05"]),
        "工作单与已登记版本或授权不符",
    )
    return dict(
        event=event,
        business=business,
        generation=meta["generation"],
        binding=pin,
        path=str(folder),
        code=manifest["code"],
        verified_code=installed_code(manifest["code"]),
        flow=state["flow"],
        request=digest(state["facts"]["request"]),
        candidate=meta.get("candidate"),
        receipt=meta.get("merged"),
        **({"skill": meta.get("skill_receipt", meta["skill"])} if "skill" in meta else {}),
    )


def _skill_permit(home, event, business):
    """Preview a disabled local permit without importing the extension or editing a queue."""
    from jobs.registry import safe_home
    from pull05.skills import permit
    from .releases.files import check_path

    database = safe_home(home) / "scheduler05.sqlite3"
    check_path(database)
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as db:
        row = db.execute("SELECT payload FROM wake_events WHERE event=?", (event,)).fetchone()
    require(row, "未登记事件")
    payload = json.loads(row[0])["data"]
    pin = payload.get("package05")
    require(payload.get("kind") == "pull" and pin, "缺少扩展绑定")
    _, manifest = catalog.verify(business, pin["version"])
    require(
        manifest["id"] == pin["id"]
        and digest(manifest) == pin["digest"]
        and len(manifest["skills"]) == 1,
        "需要本事件绑定的单一 Skill 依赖",
    )
    asset, checksum = next(iter(manifest["skills"].items()))
    source = f"extensions/{pin['id']}/{pin['version']}/{asset}"
    path, grant = permit(event, payload, pin, payload["plan"], source, checksum)
    return dict(path=str(path), grant=grant)


def _parse(argv):
    parser = argparse.ArgumentParser(prog="automation rules", description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser("list")
    op = sub.add_parser("bound")
    op.add_argument("--home", type=Path, required=True)
    op.add_argument("--event", required=True)
    op = sub.add_parser("skill-permit")
    op.add_argument("--business", required=True)
    op.add_argument("--home", type=Path, required=True)
    op.add_argument("--event", required=True)
    for name in ("inspect", "install"):
        op = sub.add_parser(name)
        op.add_argument("--source", required=True, type=Path)
        if name == "install":
            op.add_argument("--expected", required=True)
    for name in (
        "show",
        "diff",
        "draft",
        "select",
        "rollback",
        "disable",
        "remove",
        "history",
        "migrate",
    ):
        op = sub.add_parser(name)
        op.add_argument("--business", required=True)
        if name in ("disable", "history"):
            continue
        if name in ("draft", "diff"):
            op.add_argument("--from-version", required=True)
        if name == "diff":
            group = op.add_mutually_exclusive_group(required=True)
            group.add_argument("--source", type=Path)
            group.add_argument("--version")
            continue
        op.add_argument("--version", required=True)
        if name == "draft":
            op.add_argument("--dest", type=Path, required=True)
            op.add_argument("--prompt-file", type=Path)
        if name in ("select", "rollback", "remove", "migrate"):
            op.add_argument("--expected", required=True)
        if name == "migrate":
            op.add_argument("--home", type=Path, required=True)
            for field in ("event", "from-digest", "text"):
                op.add_argument("--" + field, required=True)
    return parser.parse_args(argv)


def main(argv):
    args = _parse(argv)
    action = args.action
    if action == "list":
        return _list()
    if action == "bound":
        return _bound(args.home, args.event)
    if action == "skill-permit":
        return _skill_permit(args.home, args.event, args.business)
    if action == "inspect":
        return _inspect(args.source)
    if action == "install":
        return catalog.install(args.source, args.expected)
    business = args.business
    if action == "history":
        return catalog.history(business)
    if action == "disable":
        return catalog.select(business, None, None)
    version = args.version
    if action == "show":
        return _show(business, version)
    if action == "draft":
        from .releases.draft import create

        create(business, args.from_version, version, args.dest, args.prompt_file)
        return _inspect(args.dest)
    if action == "diff":
        after = _inspect(args.source) if args.source else _show(business, version)
        return _difference(_show(business, args.from_version), after)
    expected = args.expected
    if action == "remove":
        return catalog.remove(business, version, expected)
    if action == "migrate":
        from .migration import migrate

        with plugins.registered():
            return migrate(
                args.home, args.event, business, version, expected, args.from_digest, args.text
            )
    if action == "rollback":
        require(
            any(row["previous"] == version for row in catalog.history(business)),
            "目标没有作为默认版本的历史",
        )
    plugins.validate(business, version, expected)
    return catalog.select(business, version, expected)
