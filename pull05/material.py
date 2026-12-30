"""One wire projection for admission and delivery. Never truncate a bound input."""

from kernel03.graph import encode, require
from pull05 import correction, skills


class MaterialBudget(ValueError):
    def __init__(self, required, limit):
        self.required = required
        self.limit = limit
        super().__init__(f"材料预算超限，至少需要 {required} 字节，授权上限 {limit} 字节")


def size(value):
    return len(encode(value).encode("utf-8"))


def scope(adapter, seed, host, instruction):
    limits = seed["delivery05"]
    require(
        host in limits["allowed_hosts"] and adapter.size(seed) <= limits["max_rows"],
        "宿主未经授权或批量超限",
    )
    if seed.get("definition05"):
        from pull05.plan import minimum_bytes

        return minimum_bytes(seed["definition05"], seed, host, instruction)
    return 0


def confirmation(adapter, seed, m, request, resume, read_only, *, preview):
    """Size precisely the same view and response the client will receive on confirm."""
    minimum = scope(adapter, seed, m["host"], m["instruction"])
    limit = seed["delivery05"]["max_request_bytes"]
    definition = seed.get("definition05")
    if not definition:
        # Pre-plan clients historically budget only the stored request.
        required = size(request)
        if required > limit:
            raise MaterialBudget(required, limit)
        if preview:
            return
    if preview and "correction" in m:
        # token_hex(16) always occupies 32 ASCII bytes. Do not mint a permit here.
        m = dict(m)
        m.setdefault("submit_token", "0" * 32)
    if preview and read_only:
        # Stop probes may claim without confirming. An adapter which rejects
        # quote-only confirmation still needs to fit its normal delivery.
        try:
            next_hint = adapter.confirm_next(True)
        except ValueError:
            next_hint = adapter.confirm_next(False)
    else:
        next_hint = adapter.confirm_next(read_only)
    response = {
        "current_status": adapter.confirm_status,
        **({"terms": definition["terms"]} if definition else {}),
        **resume,
        "predecessor": seed.get("predecessor"),
        "instruction": m["instruction"],
        "prior_open_questions": seed["issues"],
        "work": correction.check(m, request),
        **correction.issue(m, read_only),
        "next": next_hint,
    }
    if "skill" in request:
        require(definition and (preview or not read_only), "本次确认不得调度 Skill")
        response["skill"] = skills.dispatch(seed, m, request["skill"], response["work"])
    if definition:
        required = max(minimum, size([seed["fixed"]["handoff"]["view"], response]))
        if required > limit:
            raise MaterialBudget(required, limit)
    if not preview:
        return response
