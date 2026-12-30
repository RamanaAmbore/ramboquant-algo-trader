"""#172: closed-hours holdings Day P&L = remaining qty x (ltp - prior session's
settlement LTP); the stored broker day_pnl is used only without a settlement."""
from datetime import datetime, timezone
from unittest.mock import AsyncMock, patch

import pytest

from backend.api.routes import holdings as h
from backend.api.schemas import HoldingRow

# Saturday 00:09 IST: a batch captured after midnight, belonging to Friday's session.
_AFTER_MIDNIGHT = datetime(2026, 12, 25, 18, 39, tzinfo=timezone.utc)


def _raw(*, ltp=2100.0, prev_close=2050.0, day_pnl=500.0, settle=2080.0, qty=10):
    return ("ZG0001", "RELIANCE", "NSE", qty, 2000.0, ltp, prev_close, day_pnl,
            1000.0, _AFTER_MIDNIGHT, 2050.0, None, settle)


def _build(**kw):
    return h._build_holding_row_from_snapshot(_raw(**kw))[0]


def test_settlement_wins_over_the_stored_broker_day_pnl():
    row = _build()
    assert row.day_change_val == pytest.approx(200.0)
    assert row.prev_close == 2080.0
    assert row.day_change_percentage == pytest.approx(200.0 / 20800.0 * 100)


def test_flat_day_is_zero_not_the_stored_value():
    row = _build(settle=2100.0)
    assert row.day_change_val == 0.0 and row.prev_close == 2100.0


@pytest.mark.parametrize("settle", [None, 0])
def test_without_a_settlement_the_stored_day_pnl_stays(settle):
    row = _build(settle=settle)
    assert row.day_change_val == 500.0 and row.prev_close == 2050.0


def test_null_ltp_gives_no_phantom_loss():
    assert _build(ltp=None).day_change_val == 500.0


def test_query_reads_the_session_before_the_batch():
    sql = h._HOLDINGS_SNAPSHOT_SQL
    cte = h._settle_batch_cte()
    assert cte in sql and "sb.settle_ltp" in sql
    assert "db.captured_at < (date_trunc('day', (lb.max_at AT TIME ZONE 'Asia/Kolkata')" in cte


def _live_row(**kw):
    base = dict(account="ZG0001", tradingsymbol="RELIANCE", exchange="NSE", quantity=10,
                opening_quantity=10, average_price=2000.0, last_price=2100.0,
                prev_close=2100.0, day_change_val=0.0)
    base.update(kw)
    return HoldingRow(**{**{f: 0.0 for f in ("inv_val", "cur_val", "pnl", "pnl_percentage",
                                             "day_change_percentage")}, **base})


async def _overlay(row, settle):
    with patch.object(h, "is_exchange_closed_now", lambda e: True), \
         patch.object(h, "latest_snapshot_ltp_map",
                      AsyncMock(return_value={("ZG0001", "RELIANCE"): (2100.0, 500.0)})), \
         patch.object(h, "_snapshot_settlement_map",
                      AsyncMock(return_value=settle)):
        return (await h._overlay_snapshot_for_closed_exchanges([row]))[0]


@pytest.mark.asyncio
async def test_saturday_overlay_uses_the_batch_settlement_not_the_rows_prev_close():
    # the live path's prev_close is Friday's own close on a Saturday
    out = await _overlay(_live_row(), {("ZG0001", "RELIANCE"): 2080.0})
    assert out.day_change_val == pytest.approx(200.0)
    assert out.prev_close == 2080.0 and out.day_change == pytest.approx(20.0)


@pytest.mark.asyncio
async def test_overlay_sold_holding_carries_no_day_pnl():
    out = await _overlay(_live_row(quantity=0), {("ZG0001", "RELIANCE"): 2080.0})
    assert out.day_change_val == 0.0


@pytest.mark.asyncio
async def test_overlay_without_a_settlement_keeps_the_stored_day_pnl():
    out = await _overlay(_live_row(), {})
    assert out.day_change_val == 500.0 and out.prev_close == 2100.0



@pytest.mark.asyncio
async def test_settlement_lookup_failure_leaves_the_stored_value():
    from backend.api.routes import holdings_settlement

    with patch("backend.api.database.async_session", side_effect=RuntimeError("db down")):
        assert await holdings_settlement._snapshot_settlement_map() == {}


@pytest.mark.parametrize("hh, mm, closed", [(8, 30, False), (9, 10, False), (16, 0, True)])
def test_the_overlay_does_not_reach_nse_rows_before_the_open(hh, mm, closed):
    """Pending-open rows (08:00-09:15) are not "closed", so the overlay never moves
    their prev_close to the session before the snapshot's."""
    from types import SimpleNamespace

    from backend.api.helpers import exchange_clock as ec

    rows = [SimpleNamespace(**{"date": None, **r}) for r in ec._SEED_ROWS]
    now = datetime(2026, 12, 29, hh, mm, tzinfo=ec._now_ist().tzinfo)
    with patch.object(ec, "_CACHE", rows), patch.object(ec, "_now_ist", lambda: now):
        assert h.is_exchange_closed_now("NSE") is closed
