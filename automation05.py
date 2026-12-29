"""Compatibility entry point for registered 0.5 hosts and existing scripts."""

from pathlib import Path

from automation.cli import main, run_cli
from pull05.dispatch import follow, issue, notification_key, wake
from pull05.events import Inbox
from pull05.occupancy import reserve_thread as _reserve_thread
from pull05.session import session, tools

__all__ = [
    "follow",
    "issue",
    "main",
    "notification_key",
    "reserve_thread",
    "session",
    "tools",
    "wake",
]


def reserve_thread(box: Inbox, home: Path, m: dict) -> bool:
    """Keep the original m= keyword for clients that import the 0.5 script."""
    return _reserve_thread(box, home, m)


if __name__ == "__main__":
    run_cli()
