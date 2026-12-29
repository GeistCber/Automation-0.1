"""Reviewed built-in release and names already owned by the installed application."""

from pathlib import Path

from jobs.edition.releases import CATALOG as BUILTIN


BUSINESS = "edition"
RESERVED_BUSINESSES = frozenset({"inventory", "translation"})
RESERVED_DIRECTORIES = frozenset({"inventory", "actions04", "business05", "lifecycle"})

__all__ = ["BUSINESS", "BUILTIN", "RESERVED_BUSINESSES", "RESERVED_DIRECTORIES"]


def builtin_assets():
    """Export the reviewed book implementation to a private draft, not the runtime."""
    jobs = Path(__file__).resolve().parent
    edition = jobs / "edition"
    return {
        "plugin.py": edition / "portable.py",
        "flow.json": jobs.parent / "extensions" / "business05" / "edition-flow.json",
        "translation.py": jobs / "translation.py",
        **{
            n + ".py": edition / (n + ".py")
            for n in ("adapter", "schema", "memory", "compare", "review")
        },
    }
