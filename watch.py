"""Automation 0.2 Windows entry. status is read-only, tick is the scheduled action."""

import argparse
import hashlib
import json
import sys
from pathlib import Path

from adapters.antigravity_quota import read_usage
from jobs.guarded_review import GuardedReview, propose
from kernel.engine import digest
from kernel.wakeup import TERMINAL, run_once, status
from kernel.windows_host import census, disable_task
from extensions import DEFAULT, select


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("action", choices=["draft", "preflight", "status", "show", "tick"])
    cli.add_argument("--binding", type=Path)
    cli.add_argument("--home", type=Path, help="existing paused instance (draft only)")
    cli.add_argument("--agy", type=Path, help="Antigravity executable (draft only)")
    cli.add_argument("--task", default="Automation02-D054-Antigravity")
    cli.add_argument("--pin", help="SHA-256 of the approved binding")
    args = cli.parse_args()
    if args.action == "draft":
        if not args.home or not args.agy:
            cli.error("draft requires --home and --agy")
        return propose(args.home, args.agy, args.task)
    if not args.binding:
        cli.error("--binding is required")
    path = args.binding.resolve(strict=True)
    journal = path.with_name("wake.sqlite3")
    if args.action in ("status", "show"):
        if args.action == "show":
            from kernel.summary_zh import render

            return render(status(journal))
        return status(journal)
    if (
        journal.resolve() != journal
        or (journal.exists() and journal.stat().st_nlink != 1)
        or path.is_relative_to(Path("D:/书/哲学著作首版中译").resolve())
    ):
        raise ValueError("untrusted_runtime_path")
    raw = path.read_bytes()
    if args.action == "tick" and hashlib.sha256(raw).hexdigest() != args.pin:
        raise ValueError("untrusted_binding")
    config = json.loads(raw.decode("utf-8-sig"))
    controller = select(config.get("controller", DEFAULT))
    if args.action == "preflight":
        job = GuardedReview(config)
        job.verify_binary()
        job.check_inputs()
        return job.inspect()
    result = run_once(
        journal,
        digest(config),
        lambda: GuardedReview(config),
        read_usage,
        census,
        controller=controller,
    )
    if result["decision"] in TERMINAL:
        result["disabled"] = disable_task(config["task"])
    return result


if __name__ == "__main__":
    output = main()
    if isinstance(output, str):
        print(output)
        sys.exit(0)
    if sys.stdout:
        print(json.dumps(output, ensure_ascii=False, indent=2))
    if output.get("decision") == "needs_review":
        sys.exit(2)
    if output.get("disabled") is False:
        sys.exit(3)
