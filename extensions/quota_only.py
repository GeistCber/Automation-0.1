"""Alternative for an independently authorized run. No desktop observation or requirement."""

from datetime import datetime, timedelta

from kernel.memory import stamp


def tick(row, prior, job, quota, census, clock):
    state = row["checkpoint"] = job.inspect()
    if state["phase"] == "verified":
        return "completed"
    if row.get("next_read") and clock() < datetime.fromisoformat(row["next_read"]):
        return "sleeping"
    options = getattr(job, "c", {}).get("options", {})
    reserve = options.get("reserve_percent", 0)
    delay = options.get("retry_minutes", 60)
    if (
        set(options) - {"reserve_percent", "retry_minutes"}
        or type(reserve) is not int
        or type(delay) is not int
        or not 0 <= reserve <= 100
        or delay < 1
    ):
        raise ValueError("invalid_quota_options")
    job.verify_binary()
    row["checked_at"] = stamp()
    observation = row["quota"] = quota(job.exe)
    if observation["remaining"] <= reserve:
        row["next_read"] = (clock() + timedelta(minutes=delay)).isoformat()
        return "wait_quota"
    row["dispatch_started"] = stamp()
    job.dispatch(lambda: None)
    row["receipt"] = job.inspect()
    if row["receipt"]["phase"] != "verified":
        raise ValueError("receipt_not_verified")
    row["next_read"] = None
    return "completed"


def on_error(row, exc, error, job, clock):
    if (error in ("quota", "timeout", "rate_limit") or error.startswith("usage_")) and (
        job.inspect()["phase"] == "waiting"
    ):
        row.update(
            decision="retry_read_only", next_read=(clock() + timedelta(minutes=30)).isoformat()
        )
