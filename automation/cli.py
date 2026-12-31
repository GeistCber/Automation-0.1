"""Route commands while retaining the established 0.5 JSON interface."""

import json
import sqlite3
import sys
from importlib import import_module
from pathlib import Path

from jobs.registry import safe_home
from kernel03.graph import require
from pull05.delivery import primer
from pull05.events import demo
from pull05.monitor import watch
from . import commands
from .arguments import parse_args

# Only these modules expose the dedicated subcommand interface main(argv).
COMMAND_GROUPS = frozenset({"bridge", "worker", "relay", "plan", "scheduler", "transfer"})
# Existing host registrations and saved notifications refer to the script path.
HOST_SCRIPT = Path(__file__).resolve().parents[1] / "automation05.py"


def main(argv: list[str] | None = None):
    """Dispatch one command. With no arguments only an offline demo is run."""
    args = sys.argv[1:] if argv is None else argv
    if args[:1] == ["preview"]:
        # Preview must not register plugins or bootstrap any runtime databases.
        from jobs.edition.preview import main as preview

        return preview(args[1:])
    if args[:1] == ["rules"]:
        from .rules import main as rules

        return rules(args[1:])
    if not args or args[:1] in (["demo"], ["exercise"]):
        return _dispatch(args)
    from .plugins import registered

    with registered():
        return _dispatch(args)


def _dispatch(args):
    if args[:1] in (["volume"], ["book"]):
        from jobs.edition.volume import main as volume

        return volume(args[1:], book=args[0] == "book")
    if args[:1] == ["formal"]:
        from jobs.edition.formal import main as formal

        return formal(args[1:])
    if args[:1] == ["inplace"]:
        from jobs.edition.inplace import main as inplace

        return inplace(args[1:])
    if args and args[0] in COMMAND_GROUPS:
        return import_module(f"pull05.{args[0]}").main(args[1:])
    if args[:1] == ["exercise"]:
        from pull05.exercise import demo as exercise

        return exercise()

    options = parse_args(args)
    op = options.op
    if op == "demo":
        return demo()
    require(options.home, "需要专用副本")
    home = safe_home(options.home)
    if op == "retry-budget":
        from .budget_retry import retry

        return retry(home, options.event, options.from_plan, options.to_plan, options.text)
    if op == "list":
        return commands.list_jobs(home)
    if op == "prime":
        return {"prompt": primer(home, HOST_SCRIPT, options.host)}
    if op in ("agent", "mcp"):
        return commands.serve_agent(home, options)

    event = commands.emit(home, options) if op == "emit" else options.event
    if op == "watch":
        return watch(home, event, options.watch_seconds or 300)
    if op == "wait":
        commands.wait_until_due(home, event)
    if op in ("wake", "wait") or (op == "emit" and options.send):
        return commands.deliver(home, event, options)
    return commands.inspect_or_control(home, event, options)


def run_cli() -> None:
    """Use the same UTF-8 output and failure exit code for both launch paths."""
    sys.stdout.reconfigure(encoding="utf-8")
    try:
        value = main()
        if value is not None:
            print(json.dumps(value, ensure_ascii=False, indent=2))
    except (KeyError, TypeError, OSError, RuntimeError, sqlite3.Error, ValueError) as error:
        print("未执行 · " + str(error), file=sys.stderr)
        raise SystemExit(2)
