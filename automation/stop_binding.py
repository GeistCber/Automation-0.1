"""Open a frozen work order for a passive stop hook, without loading release code."""

from contextlib import closing, contextmanager
from threading import get_ident

from jobs.registry import JOBS, Job
from kernel03.graph import digest, require
from kernel03.runtime import Runtime
from pull05.broker import Broker, dbpath
from . import catalog
from .plugins import _builtin_jobs, _lock


def _check_external(seed, business):
    pin = seed.get("package05")
    scope = seed.get("scope05")
    record = catalog.records().get(business)
    require(
        record
        and isinstance(scope, str)
        and scope.strip()
        and isinstance(pin, dict)
        and set(pin) == {"id", "version", "digest", "policy"}
        and pin["policy"] == digest(seed["delivery05"])
        and pin["id"] == record["id"]
        and record["approved"].get(pin["version"]) == pin["digest"]
        and any(
            entry["action"] == "retained"
            and entry["version"] == pin["version"]
            and entry["digest"] == pin["digest"]
            for entry in catalog.history(business)
        ),
        "停止入口缺少可核验的业务版本或冻结范围",
    )


def _open(home, event, business):
    # The frozen Broker constructor looks up a Job even when scope05 is already
    # persisted. Provide no business methods, and only during that lookup.
    owner = get_ident()

    def inert(*_):
        require(get_ident() == owner, "停止入口不能执行其他任务")
        return object()

    with _lock:
        previous = JOBS.get(business)
        JOBS[business] = Job(inert, {})
        try:
            return Broker(home, event)
        finally:
            if previous is None:
                del JOBS[business]
            else:
                JOBS[business] = previous


@contextmanager
def stop_broker(home, event):
    """Keep the original broker's event, host, generation and atomic stop checks."""
    with closing(Runtime(dbpath(home, event), readonly=True)) as rt:
        seed = rt.inputs(rt.state())
    business = seed.get("business05")
    if business is None or business in _builtin_jobs:
        with closing(Broker(home, event)) as broker:
            yield broker
        return
    _check_external(seed, business)
    with closing(_open(home, event, business)) as broker:
        require(broker.seed == seed and broker.scope == seed["scope05"], "停止对象已变更")
        yield broker
