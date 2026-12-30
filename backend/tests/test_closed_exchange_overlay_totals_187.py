"""#187: a closed-exchange row and the summaries/TOTAL show one Day P&L."""
from __future__ import annotations

from datetime import date, datetime
from unittest.mock import AsyncMock, patch
from zoneinfo import ZoneInfo

import pytest

from backend.api.routes import holdings as h
from backend.api.routes import holdings_settlement as hs
from backend.api.routes import positions as pos
from backend.api.routes.positions_helpers import (_row_baseline_diff_day_pnl,
                                                  build_summary_from_rows)
from backend.api.schemas import HoldingRow, PositionRow

IST = ZoneInfo("Asia/Kolkata")
SYM = "NIFTY26DECFUT"


def _row(**kw):
    base = dict(account="A", tradingsymbol=SYM, exchange="NFO", product="NRML", quantity=100,
                average_price=100.0, last_price=110.0, prev_close=110.0, pnl=1000.0,
                unrealised=1000.0, prev_settlement_pnl=1000.0, overnight_quantity=100)
    return PositionRow(**{**base, **kw})


async def _overlay(rows, settle, snap, stale_keys=(), unowned_keys=()):
    async def _map(kind, stale=None, unowned=None):
        stale.update(stale_keys)
        unowned.update(unowned_keys)
        return settle

    with patch.object(pos, "is_exchange_closed_now", lambda e: True), \
         patch.object(pos, "latest_snapshot_ltp_map", AsyncMock(return_value=snap)), \
         patch.object(pos, "_snapshot_settlement_map", _map):
        return await pos._overlay_snapshot_for_closed_exchanges(rows, kind="positions")


def _agree(rows, total):
    assert sum(r.day_change_val for r in rows) == pytest.approx(total)
    assert sum(_row_baseline_diff_day_pnl(r) for r in rows) == pytest.approx(total)
    assert build_summary_from_rows(rows)[-1].day_change_val == pytest.approx(total)


@pytest.mark.asyncio
async def test_weekend_row_and_total_show_the_last_sessions_move():
    """Live base equals the snapshot itself on a Saturday (Day 0 before the fix)."""
    out = await _overlay([_row()], {("A", SYM): 120.0}, {("A", SYM): (110.0, 500.0)})
    _agree(out, -1000.0)
    assert out[0].pnl == 1000.0 and out[0].prev_close == 120.0


@pytest.mark.asyncio
async def test_traded_row_uses_the_decomposed_formula():
    # carried 100, bought 50 @ 112 today, settle 120, now 110
    row = _row(quantity=150, day_buy_quantity=50, day_buy_value=5600.0, pnl=900.0,
               unrealised=900.0)
    out = await _overlay([row], {("A", SYM): 120.0}, {("A", SYM): (110.0, None)})
    _agree(out, -1100.0)


@pytest.mark.asyncio
async def test_opened_today_gap_and_stale_batch_rows():
    new = _row(account="N", overnight_quantity=0, day_buy_quantity=100,
               day_buy_value=10000.0, prev_settlement_pnl=None)
    gap = _row(account="G", prev_settlement_pnl=None, baseline_stale=True)
    out = await _overlay([new, gap], {("N", SYM): 120.0, ("G", SYM): 120.0},
                         {("N", SYM): (110.0, None), ("G", SYM): (110.0, None)})
    _agree(out, 2000.0)
    # batch of an older session (before the settled write): nothing is overlaid
    live = _row(prev_settlement_pnl=1500.0, day_change_val=-500.0, last_price=110.0)
    out = await _overlay([live], {("A", SYM): 130.0}, {("A", SYM): (125.0, 700.0)},
                         stale_keys={("A", SYM)})
    assert out[0].day_change_val == -500.0 and out[0].last_price == 110.0


@pytest.mark.parametrize("now, captured, current", [
    (datetime(2026, 12, 29, 15, 35), datetime(2026, 12, 28, 15, 45), False),
    (datetime(2026, 12, 29, 15, 50), datetime(2026, 12, 29, 15, 45), True),
    (datetime(2026, 12, 30, 0, 30), datetime(2026, 12, 29, 15, 45), True),
    (datetime(2027, 1, 2, 12, 0), datetime(2027, 1, 1, 15, 45), True),
])
def test_batch_is_current(now, captured, current):
    with patch.object(hs, "is_session_day", lambda ex, d: d.weekday() < 5), \
         patch.object(hs, "last_completed_session", lambda ex, n=None: date(2027, 1, 1)):
        assert hs._batch_is_current("NSE", captured.replace(tzinfo=IST),
                                    now.replace(tzinfo=IST)) is current


@pytest.mark.asyncio
async def test_holdings_total_is_built_after_the_overlay():
    row = HoldingRow(
        account="A", tradingsymbol="INFY", exchange="NSE", quantity=10, opening_quantity=10,
        average_price=100.0, last_price=110.0, prev_close=110.0, day_change_val=0.0,
        inv_val=1000.0, cur_val=1100.0, pnl=100.0, pnl_percentage=10.0,
        day_change_percentage=0.0)

    async def _map(kind="holdings", stale=None):
        return {("A", "INFY"): 120.0}

    with patch.object(h, "is_exchange_closed_now", lambda e: True), \
         patch.object(h, "latest_snapshot_ltp_map",
                      AsyncMock(return_value={("A", "INFY"): (110.0, 0.0)})), \
         patch.object(h, "_snapshot_settlement_map", _map):
        rows = await h._overlay_snapshot_for_closed_exchanges([row])
    assert h._rebuild_holdings_summary_from_rows(rows)[-1].day_change_val == -100.0
    import inspect
    src = inspect.getsource(h.HoldingsController.get_holdings.fn)
    assert "summary=_rebuild_holdings_summary_from_rows(_new_rows)" in src
    assert "summary = build_summary_from_rows(rows)" in inspect.getsource(pos._fetch)


@pytest.mark.asyncio
async def test_opened_today_without_an_intraday_split_keeps_its_own_pnl():
    """A borrowed settlement must not price a row that was bought today."""
    row = _row(overnight_quantity=0, prev_settlement_pnl=None)
    out = await _overlay([row], {("A", SYM): 120.0}, {("A", SYM): (110.0, None)})
    _agree(out, 1000.0)


@pytest.mark.asyncio
async def test_break_even_row_opened_today_stays_zero():
    row = _row(overnight_quantity=0, day_buy_quantity=100, day_buy_value=11000.0,
               pnl=0.0, unrealised=0.0, last_price=110.0, prev_settlement_pnl=None)
    out = await _overlay([row], {("A", SYM): 120.0}, {("A", SYM): (110.0, None)})
    _agree(out, 0.0)


@pytest.mark.asyncio
async def test_borrowed_settlement_on_an_older_batch_uses_the_stored_day_pnl():
    """Holiday/weekend: bought in the batch session, the split has rolled over."""
    out = await _overlay([_row(prev_settlement_pnl=None)], {("A", SYM): 90.0},
                         {("A", SYM): (110.0, 300.0)}, unowned_keys={("A", SYM)})
    _agree(out, 300.0)


@pytest.mark.asyncio
async def test_settlement_map_reports_borrowed_references_of_an_older_batch():
    batch = datetime(2026, 12, 29, 15, 45, tzinfo=IST)

    class _R:
        def all(self):
            return [("A", "X", "NSE", None, None, batch), ("B", "X", "NSE", 5.0, batch, batch)]

    class _S:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def execute(self, *a):
            return _R()

    async def _bound(rows, **kw):
        return [(*r[:3], 7.0, *r[4:]) if r[3] is None else r for r in rows]

    for now, expected in ((datetime(2026, 12, 29, 18, 0), set()),
                          (datetime(2026, 12, 30, 10, 0), {("A", "X")})):
        unowned: set = set()
        with patch("backend.api.database.async_session", _S), \
             patch.object(hs, "bound_snapshot_rows", _bound), \
             patch.object(hs, "timestamp_indian", lambda: now.replace(tzinfo=IST)):
            await hs._snapshot_settlement_map("positions", set(), unowned)
        assert unowned == expected
