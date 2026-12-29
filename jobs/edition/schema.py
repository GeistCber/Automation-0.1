"""Paragraph submissions use the same excerpt check as bilingual review."""

from jobs.schema import TEXT, obj
from jobs.translation_schema import PROGRESS as PROGRESS


SUBMIT = obj(
    {
        "attempt": TEXT,
        "batch": TEXT,
        "rows": {
            "type": "array",
            "items": obj(
                {
                    "paragraph": {"type": "integer"},
                    "latin": TEXT,
                    "translation": TEXT,
                    "note": TEXT,
                    "issue": {"type": "string"},
                }
            ),
        },
    }
)
