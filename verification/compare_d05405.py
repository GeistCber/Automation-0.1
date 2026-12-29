"""Post-submission D054 comparison. Read only. Never import the original project's tools."""

import argparse
import json
import re
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

# Keep the documented direct invocation usable outside the repository root.
if __name__ == "__main__" and not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from jobs.edition.compare import (
    AT,
    AUX,
    AUX_LINES,
    BLAEU,
    BOOK,
    LIMITS,
    NEXT,
    ORIGINAL,
    SLICES,
    TERMS,
    baseline,
    checked_file,
    compare,
    unique_fields,
)
from kernel03.graph import digest, require

# Existing audit scripts import the comparison API through this CLI module.
__all__ = [
    "AT",
    "AUX",
    "AUX_LINES",
    "BLAEU",
    "BOOK",
    "LIMITS",
    "NEXT",
    "ORIGINAL",
    "SLICES",
    "TERMS",
    "baseline",
    "compare",
    "main",
]


def _stored_candidate(home: Path, event: str) -> tuple[dict, str]:
    """Read one saved candidate and verify its event and digest before comparison."""
    db = checked_file(home, f"native05-{event}.sqlite3")
    with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as con:
        con.execute("PRAGMA query_only=ON")
        result = con.execute("SELECT body FROM binding WHERE one=1").fetchone()

    require(result is not None, "无已绑定的工作单")
    binding = json.loads(result[0], object_pairs_hook=unique_fields)
    answer = binding.get("answer")
    require(
        binding.get("event") == event
        and type(answer) is dict
        and binding.get("candidate") == digest(answer),
        "候选未收存、事件不符或候选摘要有变",
    )
    return answer, binding["candidate"]


def main(argv: list[str] | None = None) -> dict:
    """Report the reference baseline or compare a candidate from the read-only ledger."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reference", type=Path, required=True)
    parser.add_argument("--home", type=Path)
    parser.add_argument("--event")
    parser.add_argument("--baseline-only", action="store_true")
    args = parser.parse_args(argv)
    if args.baseline_only:
        return baseline(args.reference)
    require(
        args.home and re.fullmatch("[0-9a-f]{32}", args.event or ""), "需提供独立实例与事件编号"
    )
    answer, candidate = _stored_candidate(args.home, args.event)
    return {**compare(args.reference, answer.get("rows")), "candidate": candidate}


if __name__ == "__main__":
    try:
        print(json.dumps(main(), ensure_ascii=False, indent=2))
    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error) as exc:
        raise SystemExit(
            "对照未完成，检查副本结构、候选与材料完整性。" + type(exc).__name__
        ) from None
