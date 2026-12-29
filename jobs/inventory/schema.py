"""Inventory variance submissions."""

from jobs.schema import TEXT, obj


SUBMIT = obj(
    {
        "attempt": TEXT,
        "batch": TEXT,
        "rows": {"type": "array", "items": obj({"sku": TEXT, "delta": {"type": "integer"}})},
    }
)
