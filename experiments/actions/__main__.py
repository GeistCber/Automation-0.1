"""Local research runner. Fresh temporary store on each run, no model or network access required."""

import argparse
from contextlib import closing
from pathlib import Path
import json
import sys
import tempfile

from kernel03.graph import digest, load, require, validate
from kernel03.runtime import Runtime
from .host import ActionHost, inspect_package

ROOT = Path(__file__).resolve().parent
PLUGINS = ROOT / "plugins"
FLOW = ROOT / "flow.json"


def example(marked=True):
    """Tiny fixture for exercising the same interface without access to a book."""
    base = {
        "contract": {
            "actions": {
                "read_report": {"needs": [], "writes": ["candidate"], "event": "loaded"},
                "check_quotes": {"needs": ["candidate"], "writes": ["proof"], "event": "verified"},
            },
            "final_requires": ["proof"],
        }
    }
    rows = [{"line": 1, "latin": "A."}, {"line": 2, "latin": "B^" if marked else "B."}]

    def native(action, seed, facts, token):
        if action == "read_report":
            return {"candidate": {"rows": rows}}
        require(action == "check_quotes" and facts["candidate"]["rows"] == rows, "样例核验失败")
        return {"proof": digest(rows)}

    return base, native


def run(enabled, flow=FLOW, home=None, root=PLUGINS, marked=True):
    if home is not None:
        from jobs.review03 import ReviewCopy

        job = ReviewCopy(home)
        base, native = job.seed(), job.worker
    else:
        base, native = example(marked)
    host = ActionHost(root, enabled, native)
    seed = host.bind(base)
    graph = validate(load(flow), seed["contract"])
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "experiment.sqlite3"
        with closing(Runtime(path, create=True)) as db:
            db.initialize(seed, graph)
            db.control("resume")
        # Reopen the instance on every step. No implicit approvals or retries.
        for _ in range(20):
            with closing(Runtime(path)) as db:
                s = host.step(db)
                if s["mode"] != "running" or s["pending"]["status"] != "ready":
                    break
        with closing(Runtime(path, readonly=True)) as db:
            s = db.state()
            info = db.audit()
            if home is not None:
                job.check(db.inputs(s)["base"])
            selected = {
                key: s["facts"][key]
                for p in seed["packages"].values()
                for key in p["manifest"]["outputs"]
                if key in s["facts"]
            }
            return {
                "source": base["batch"]["id"] if home else "offline sample",
                "audit": info,
                "path": [
                    graph["states"][e["state"]["stage"]]["label"]
                    for e in db.history()
                    if e["kind"] in ("initialized", "transition")
                ],
                "stage": s["stage"],
                "status": s["pending"]["status"] if s["pending"] else s["mode"],
                "results": selected,
                "closed": bool(s.get("receipt")),
            }


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--root", type=Path, default=PLUGINS)
    p.add_argument(
        "--enable", action="append", default=[], help="显式启用已审阅的本地动作，可多次指定"
    )
    p.add_argument("--flow", type=Path, default=FLOW)
    p.add_argument("--copy", type=Path, help="仅只读访问 0.3 实验副本")
    args = p.parse_args()
    if not args.enable:
        return [
            inspect_package(args.root, f.parent.name)
            for f in sorted(args.root.glob("*/manifest.json"))
        ]
    return run(args.enable, args.flow, args.copy, args.root)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    try:
        print(json.dumps(main(), ensure_ascii=False, indent=2))
    except (ValueError, OSError, RuntimeError) as exc:
        print("未运行完毕 · " + str(exc), file=sys.stderr)
        raise SystemExit(2)
