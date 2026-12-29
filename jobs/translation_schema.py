"""Legacy bilingual review and its literal excerpt progress record."""

from jobs.descartes import SCHEMA as SUBMIT
from jobs.schema import TEXT


__all__ = ["SUBMIT", "PROGRESS"]

PROGRESS = (
    "核对工作单中的一组逐字引文，只记录进度。",
    {"line": {"type": "integer"}, "latin": TEXT, "chinese": TEXT},
)
