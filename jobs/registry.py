"""Only explicitly registered business adapters may be selected by a definition."""

from jobs.handoff04 import handoff_from_copy
from jobs.inventory.adapter import Inventory
from jobs.review03 import safe_home as safe_home
from jobs.review04 import check_copy, seed_from_copy
from jobs.translation import Translation
from kernel03.graph import require


# Old callers may supply their copy readers at construction time. Stock counts
# own their material loader and never invoke the manuscript readers.
_FACTORIES = {
    Translation.name: Translation,
    Inventory.name: lambda *_: Inventory(),
}


def adapter_for(
    name: str, read_seed=seed_from_copy, read_handoff=handoff_from_copy, read_copy=check_copy
):
    """Resolve a registered name without importing arbitrary paths supplied by a plan."""
    if name == "edition":
        from jobs.edition.adapter import Edition

        return Edition()
    require(isinstance(name, str) and name in _FACTORIES, "未注册业务适配器")
    return _FACTORIES[name](read_seed, read_handoff, read_copy)


def output_for(name: str):
    """Only the edition workflow has a separate, post-approval work-copy ledger."""
    if name == "edition":
        from jobs.edition import memory

        return memory
    return None
