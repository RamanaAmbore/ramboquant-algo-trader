"""Apply the prior-session settlement close to a live frame (#75, DRV-18).

The one step the live positions and live holdings overrides genuinely share:
match each row to its ``daily_book.ltp`` settlement price by
``(account, tradingsymbol)`` and write it to ``prev_close``. The reference
price itself is unchanged (CLAUDE.md "close_price / ltp invariant").

What is NOT shared, and stays with each caller on purpose:

* Live positions recompute Day P&L only on the rows this step CHANGED
  (snapshot differs from the broker value by more than 0.005), then run a
  second-pass fallback; an unmatched row keeps the broker's prev_close and
  the broker's day change. The column is created before the query.
* Live holdings recompute on EVERY row with prev_close > 0, matched or not,
  keep the existing value when last_price is 0 (cold-LTP guard), create the
  column only after a non-empty query (0.0 for unmatched rows), and drop map
  entries that are not > 0. A DB failure leaves the frame untouched.
* Snapshot holdings repair a missing or ltp-equal prev_close (within 0.01)
  from the backup, then the prior batch ltp (`_resolve_previous_close`).
* Snapshot positions read the stored prev_close as is: ltp == prev_close is
  valid at session open, so no corruption heuristic is applied.
"""
from __future__ import annotations

from typing import Mapping

import pandas as pd

CLOSE_EPSILON = 0.005


def apply_settlement_close(raw: pd.DataFrame, snapshot_map: Mapping) -> tuple[list, list]:
    """Write ``snapshot_map[(account, tradingsymbol)]`` into ``prev_close``.

    Returns ``(matched, changed)`` index lists: every row that had a map
    entry, and the subset whose previous value differed by more than
    ``CLOSE_EPSILON`` (a null or unparseable previous value counts as 0)."""
    matched: list = []
    changed: list = []
    for idx in raw.index:
        key = (str(raw.at[idx, 'account']), str(raw.at[idx, 'tradingsymbol']))
        ref = snapshot_map.get(key)
        if ref is None:
            continue
        try:
            current = float(raw.at[idx, 'prev_close']) if pd.notna(raw.at[idx, 'prev_close']) else 0.0
        except (TypeError, ValueError):
            current = 0.0
        raw.at[idx, 'prev_close'] = ref
        matched.append(idx)
        if abs(ref - current) <= CLOSE_EPSILON:
            continue
        changed.append(idx)
    return matched, changed
