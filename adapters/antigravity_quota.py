"""Read the signed-in Antigravity CLI's Gemini windows without a model turn."""

import json
import re
import subprocess
import tempfile
from datetime import datetime, timezone


class QuotaUnknown(RuntimeError):
    pass


def parse_usage(text):
    try:
        payload = json.loads(text)
    except ValueError:
        raise QuotaUnknown("usage_not_json") from None
    if not isinstance(payload, dict) or payload.get("status") != "SUCCESS":
        raise QuotaUnknown("usage_failed")
    report = payload.get("response")
    if not isinstance(report, str):
        raise QuotaUnknown("usage_format")
    windows = {}
    for line in report.splitlines():
        parts = [s.strip() for s in line.split("\t")]
        if not parts or parts[0].casefold() != "gemini models":
            continue
        if len(parts) < 3 or len(parts) > 4 or not parts[1].lower().endswith("limit remaining"):
            raise QuotaUnknown("incomplete_window")
        key = parts[1]
        if key in windows:
            raise QuotaUnknown("duplicate_window")
        if parts[2].casefold() == "disabled":
            windows[key] = None
            continue
        if not re.fullmatch(r"\d+(?:\.\d+)?%", parts[2]):
            raise QuotaUnknown("missing_percentage")
        value = float(parts[2][:-1])
        if not 0 <= value <= 100:
            raise QuotaUnknown("invalid_percentage")
        reset = None
        if len(parts) == 4 and parts[3]:
            try:
                dt = datetime.fromisoformat(parts[3].replace("Z", "+00:00"))
                if not dt.tzinfo:
                    raise ValueError
                reset = dt.astimezone(timezone.utc).isoformat()
            except ValueError:
                raise QuotaUnknown("invalid_window_time") from None
        windows[key] = {"remaining": value, "reset": reset}
    active = [w for w in windows.values() if w is not None]
    if not active or not {"Weekly Limit Remaining", "Five Hour Limit Remaining"}.issubset(windows):
        raise QuotaUnknown("incomplete_gemini_windows")
    return {"remaining": min(w["remaining"] for w in active), "windows": windows}


def read_usage(exe):
    with tempfile.TemporaryDirectory(prefix="automation-usage-") as temp:
        try:
            run = subprocess.run(
                [str(exe), "usage", "--json"],
                cwd=temp,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                timeout=90,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except subprocess.TimeoutExpired:
            raise QuotaUnknown("usage_timeout") from None
        if run.returncode:
            raise QuotaUnknown(f"usage_exit_{run.returncode}")
        return parse_usage(run.stdout)
