"""Sprint 1 of #25, group Snapshots, data-loss gaps (GAP-04, GAP-72, GAP-44, GAP-03)."""
from __future__ import annotations

import asyncio
from datetime import date, datetime
from unittest.mock import AsyncMock, patch

import backend.api.algo.daily_snapshot as ds

ACC = "ZX0001"
D = date(2026, 12, 23)
NOW = datetime(2026, 12, 23, 15, 45)


def _run(raw, market_open=True):
    with patch.object(ds, "_delete_orphan_positions", new=AsyncMock(return_value=3)) as p1, \
         patch.object(ds, "_delete_prior_orphan_positions", new=AsyncMock(return_value=0)) as p2, \
         patch.object(ds, "_write_confirmed_empty_marker", new=AsyncMock()):
        asyncio.run(ds._prune_and_mark_positions(ACC, D, raw, [], market_open, NOW))
    return p1, p2


def test_gap04_ambiguous_reply_never_prunes():
    """None/{}/no-net reply is coerced to [] by the fetch; prune must not run on it."""
    p1, p2 = _run({"positions": [], "positions_confirmed": False})
    p1.assert_not_awaited()
    p2.assert_not_awaited()


def test_gap04_confirmed_empty_still_prunes():
    p1, p2 = _run({"positions": [], "positions_confirmed": True})
    p1.assert_awaited_once()
    p2.assert_awaited_once()
