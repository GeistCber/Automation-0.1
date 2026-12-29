"""The desktop-exit experiment is one wake policy. No task or book ids here."""

from datetime import datetime, timedelta

from kernel.memory import stamp


class DesktopReturned(RuntimeError):
    pass


def delay_for_zero(observation, at):
    # A reported reset is a hint. Always re-read before doing work.
    resets = [
        datetime.fromisoformat(w["reset"])
        for w in observation["windows"].values()
        if w and w["remaining"] == 0 and w["reset"]
    ]
    next_at = max(resets) + timedelta(seconds=30) if resets else at + timedelta(hours=1)
    if next_at <= at:
        next_at = at + timedelta(minutes=15)
    return min(next_at, at + timedelta(hours=6))


def tick(row, prior, job, quota, census, clock):
    row.update(
        exit_checked=prior.get("exit_checked"), exit_probe_started=prior.get("exit_probe_started")
    )
    before = row["before"] = census()
    state = row["checkpoint"] = job.inspect()
    if state["phase"] == "verified":
        return "completed"
    at = clock()
    if prior.get("decision") == "wait_exit" and not before["absent"]:
        return "wait_exit"
    # First observation after both desktop and server have exited takes priority over backoff.
    new_exit = (
        before["absent"] and not prior.get("exit_checked") and not prior.get("exit_probe_started")
    )
    if prior.get("next_read") and at < datetime.fromisoformat(prior["next_read"]) and not new_exit:
        return "sleeping"
    if before["absent"]:
        row["exit_probe_started"] = True
    job.verify_binary()
    row["checked_at"] = stamp()
    observation = row["quota"] = quota(job.exe)
    after = row["after_usage"] = census()
    if before["absent"] and after["absent"]:
        row["exit_checked"] = row.get("exit_checked") or row["checked_at"]
    else:
        row["exit_probe_started"] = False
    if observation["remaining"] <= 0:
        row["next_read"] = delay_for_zero(observation, clock()).isoformat()
        return "wait_quota"
    if not before["absent"] or not after["absent"]:
        row["exit_probe_started"] = False
        row["next_read"] = None
        return "wait_exit"

    def before_resume():
        row["before_resume"] = census()
        if not row["before_resume"]["absent"]:
            raise DesktopReturned()
        if (clock() - at).total_seconds() > 480:
            raise RuntimeError("stale_quota")

    row["dispatch_started"] = stamp()
    job.dispatch(before_resume)
    row["receipt"] = job.inspect()
    if row["receipt"]["phase"] != "verified":
        raise RuntimeError("receipt_not_verified")
    row["after_work"] = census()
    row["next_read"] = None
    return "completed"


def on_error(row, exc, error, job, clock):
    if isinstance(exc, DesktopReturned):
        row.update(decision="wait_exit", next_read=None, exit_probe_started=False)
        return
    if (
        error in ("quota", "rate_limit", "timeout", "stale_quota")
        or error.startswith("usage_")
        or ("checked_at" in row and "quota" not in row and type(exc).__name__ == "QuotaUnknown")
    ):
        # Retry only if no claim was taken and the exact authorized checkpoint still exists.
        try:
            unchanged = job.inspect()["phase"] == "waiting"
        except Exception:
            unchanged = False
        if unchanged:
            row.update(
                decision="retry_read_only", next_read=(clock() + timedelta(minutes=30)).isoformat()
            )
