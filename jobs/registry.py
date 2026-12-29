"""Only explicitly registered business adapters may be selected by a definition."""

from collections.abc import Callable
from dataclasses import dataclass
from types import ModuleType

from jobs import translation_schema
from jobs.edition import memory, schema as edition_schema
from jobs.edition.adapter import Edition
from jobs.handoff04 import handoff_from_copy
from jobs.inventory import schema as inventory_schema
from jobs.inventory.adapter import Inventory
from jobs.review03 import safe_home as safe_home
from jobs.review04 import check_copy, seed_from_copy
from jobs.translation import Translation
from kernel03.graph import require


@dataclass(frozen=True)
class Job:
    factory: Callable
    submit: dict
    progress: tuple[str, dict] | None = None
    output: ModuleType | None = None
    local_modes: bool = False


# Order is part of the public tools/list contract. Each factory supplies a fresh
# adapter so a bound revision cannot change a different work order's rules.
JOBS = {
    Translation.name: Job(Translation, translation_schema.SUBMIT, translation_schema.PROGRESS),
    Inventory.name: Job(lambda *_: Inventory(), inventory_schema.SUBMIT, local_modes=True),
    Edition.name: Job(lambda *_: Edition(), edition_schema.SUBMIT, edition_schema.PROGRESS, memory),
}


def adapter_for(
    name: str, read_seed=seed_from_copy, read_handoff=handoff_from_copy, read_copy=check_copy
):
    """Resolve a registered name without importing arbitrary paths supplied by a plan."""
    require(isinstance(name, str) and name in JOBS, "未注册业务适配器")
    return JOBS[name].factory(read_seed, read_handoff, read_copy)


def output_for(name: str):
    """Return the optional post-approval ledger for this job."""
    job = JOBS.get(name) if isinstance(name, str) else None
    return job.output if job else None


def allows_local_modes(name: str) -> bool:
    job = JOBS.get(name)
    return bool(job and job.local_modes)
