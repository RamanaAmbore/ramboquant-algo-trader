"""GAP-21 (#25): sparkline and NAV default rows use the 08:00 session date,
so MCX close_settled at 00:10 (winter) lands on the session that just ended."""
from datetime import date, datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch

import pytest

IST = timezone(timedelta(hours=5, minutes=30))
AFTER_MIDNIGHT = datetime(2026, 12, 24, 0, 10, tzinfo=IST)   # session of 2026-12-23


@pytest.mark.asyncio
async def test_sparkline_row_dated_by_session():
    from backend.api.algo import daily_snapshot as ds
    bars = [{"date": date(2026, 12, 22), "close": 10.0, "open": 1, "high": 1, "low": 1, "volume": 1}]
    with patch.object(ds, "timestamp_indian", return_value=AFTER_MIDNIGHT), \
         patch.object(ds, "_sparkline_universe_symbols", AsyncMock(return_value=[("RELIANCE", "NSE")])), \
         patch("backend.api.algo.symbol_resolver.resolve_virtual_roots",
               AsyncMock(side_effect=lambda u: u)), \
         patch("backend.api.persistence.ohlcv_store.get_or_fetch_daily", AsyncMock(return_value=bars)), \
         patch.object(ds, "_snap_bars_to_points", return_value=[{"ltp": 10.0}]), \
         patch.object(ds, "_upsert_rows", AsyncMock(return_value=1)) as m_up:
        await ds.snapshot_sparkline(settled=True)
    rows = m_up.await_args.args[0]
    assert rows and all(r["date"] == date(2026, 12, 23) for r in rows)


@pytest.mark.asyncio
async def test_nav_default_target_is_session_date():
    from backend.api.algo import nav as nav_mod
    seen = {}

    async def _cf(target, snap):
        seen["target"] = target
        return {"carried_forward": True}

    with patch.object(nav_mod, "compute_firm_nav", new=AsyncMock(return_value={"errors": []})), \
         patch("backend.shared.helpers.date_time_utils.timestamp_indian", return_value=AFTER_MIDNIGHT), \
         patch.object(nav_mod, "_nav_carry_forward_if_closed", new=_cf):
        await nav_mod.write_nav_snapshot()
    assert seen["target"] == date(2026, 12, 23)
