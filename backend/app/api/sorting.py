"""Ordinal sort keys for enum-like string columns (so CRITICAL > HIGH > MEDIUM > LOW, not alphabetical)."""
from __future__ import annotations

from typing import Any

from sqlalchemy import case

SEVERITY_ORDER = ("LOW", "MEDIUM", "HIGH", "CRITICAL")
# Case lifecycle order, with the exception queue last.
CASE_STATUS_ORDER = ("RECEIVED", "VALIDATED", "PLANNED", "AWAITING_APPROVAL", "EXECUTING", "VERIFIED", "ESCALATED")


def rank(column: Any, order: tuple[str, ...]) -> Any:
    return case({v: i for i, v in enumerate(order)}, value=column, else_=-1)
