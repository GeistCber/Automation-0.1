"""Operator-only views are separate from the frozen agent delivery contracts."""

from jobs.edition import review
from jobs.edition.adapter import Edition


REPORTS = {Edition.name: review}
