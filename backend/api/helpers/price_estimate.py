"""SSOT for the best-estimate / proxy price flag (operator 2026-12-24).

Standing rule: whenever an authoritative value cannot be found, use the best
available estimate or proxy and flag it so the UI renders a "*" suffix; an
estimate is never presented as a confirmed value. Every producer sets the
ONE additive field below (default False on the row structs); never invent a
second name. The flag is independent of `price_source` (e.g. "pending_open").
"""
from __future__ import annotations

import pandas as pd

#: Row/API field the frontend renders with a "*" suffix when True.
PRICE_ESTIMATED_FIELD = "price_estimated"


def mark_estimated_frame(raw: pd.DataFrame, mask: "pd.Series") -> None:
    """In-place: set the flag column (False default) True on *mask* rows."""
    if PRICE_ESTIMATED_FIELD not in raw.columns:
        raw[PRICE_ESTIMATED_FIELD] = False
    raw.loc[mask, PRICE_ESTIMATED_FIELD] = True


def mark_estimated_row(row, *extra):
    """msgspec row struct -> copy with the flag set (no-op for a struct
    lacking the field). *extra* is an optional dict of further replacements."""
    import msgspec
    if not hasattr(row, PRICE_ESTIMATED_FIELD):
        return row
    kw = {PRICE_ESTIMATED_FIELD: True}
    for e in extra:
        kw.update(e)
    return msgspec.structs.replace(row, **kw)
