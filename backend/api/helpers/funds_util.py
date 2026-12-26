"""Margin utilisation for one funds row, computed once in the backend.

Mirrors frontend/src/lib/data/fundsAggregate.js `fundsRowUtilPct` /
`fundsRowUtilPctOrNull` (#76 DRV-19): ``used / (used + avail) * 100`` on a
0-100 scale; a missing leg counts as 0 (JS ``Number(x || 0)``). Empty or
non-positive capacity gives 0 for the plain form and None for the OrNull form.
"""
from __future__ import annotations

from typing import Any


def _num(x: Any) -> float:
    try:
        return float(x or 0)
    except (TypeError, ValueError):
        return 0.0


def margin_capacity(used: Any, avail: Any) -> float:
    """used + avail, the full margin capacity (JS `used_margin + avail_margin`)."""
    return _num(used) + _num(avail)


def util_pct_or_null(used: Any, avail: Any) -> float | None:
    """fundsRowUtilPctOrNull: None when capacity is not positive."""
    total = margin_capacity(used, avail)
    return (_num(used) / total) * 100 if total > 0 else None


def util_pct(used: Any, avail: Any) -> float:
    """fundsRowUtilPct: 0 (confirmed-zero) when capacity is not positive."""
    v = util_pct_or_null(used, avail)
    return 0.0 if v is None else v
