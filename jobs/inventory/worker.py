"""Pure inventory executor. The invoked process receives no lease, paths or host settings."""

import json
import sys


def compute(material: dict) -> dict:
    """Return counted minus booked units per SKU, preserving input order and negative deltas."""
    return {
        "attempt": material["attempt"],
        "batch": material["batch"],
        "rows": [{"sku": r["sku"], "delta": r["counted"] - r["book"]} for r in material["items"]],
    }


if __name__ == "__main__":
    sys.stdout.buffer.write(json.dumps(compute(json.loads(sys.stdin.buffer.read(24577)))).encode())
