"""#83 (DRV-26) paper-position P&L: characterisation table plus the two calls
taken on the admin's behalf.

Rows marked LEGACY-SAME were run against the pre-change code and produce the
same output; rows marked CHANGED carry the legacy value in a comment.
  1. an unresolved ltp is UNMARKED: priced at the estimate (prev_close, else
     the row's own average), flagged `price_estimated` ("*") and
     `last_price_stale`, Day P&L 0. Never a false full loss.
  2. realised P&L of a partly closed paper leg is included from the paper
     fills (open-side average, realised = (sell_avg - buy_avg) x closed qty).
Paper mode only: the builder is fed paper rows and never calls the broker.
"""
import inspect
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.api.algo import paper, paper_positions as pp

ACC = "ZZ0001"


def _row(sym, qty, avg, ltp, pc, **extra):
    d = {"account": ACC, "tradingsymbol": sym, "exchange": "NFO", "product": "NRML",
         "quantity": qty, "average_price": avg, "close_price": 0.0, "last_price": ltp,
         "prev_close": pc, "pnl": 0.0, "pnl_percentage": 0.0, "day_change_val": 0.0,
         "day_change_percentage": 0.0, "mode": "paper", "_prev_net_qty": 0, "_prev_notional": 0.0}
    d.update(extra)
    return d


async def _build(rows):
    async def _synth():
        return rows
    with patch("backend.api.algo.paper.synthesize_paper_positions", new=_synth), \
         patch("backend.api.routes.positions._override_stale_ltp_from_ticker", return_value=None), \
         patch("backend.api.routes.positions._override_stale_close_from_snapshot", new=AsyncMock()), \
         patch("backend.api.helpers.snapshot_gate.prewarm_pending_open_segments", new=AsyncMock()), \
         patch("backend.api.routes.positions._resolve_pending_open_exchanges", return_value=set()), \
         patch("backend.api.routes.positions._apply_pending_open_tag", side_effect=lambda r: r):
        from backend.api.routes.positions import _build_paper_positions_response
        return await _build_paper_positions_response()


FIELDS = ("last_price", "pnl", "pnl_percentage", "day_change", "day_change_val",
          "day_change_percentage", "realised", "unrealised", "price_estimated", "last_price_stale")

# name, synth row, expected FIELDS
CASES = [
    # LEGACY-SAME
    ("live_long", _row("A", 50, 100.0, 110.0, 105.0),
     (110.0, 500.0, 10.0, 5.0, 250.0, 250.0 / 5250.0 * 100, 0.0, 0.0, False, False)),
    ("live_short", _row("B", -50, 100.0, 90.0, 95.0),
     (90.0, 500.0, 10.0, -5.0, 250.0, 250.0 / 4750.0 * 100, 0.0, 0.0, False, False)),
    ("closed_hours_ltp_equals_close", _row("C", 50, 100.0, 105.0, 105.0),
     (105.0, 250.0, 5.0, 0.0, 0.0, 0.0, 0.0, 0.0, False, False)),
    ("live_no_prev_close", _row("D", 50, 100.0, 110.0, 0.0),
     (110.0, 500.0, 10.0, 110.0, 5500.0, 0.0, 0.0, 0.0, False, False)),
    ("zero_average", _row("E", 50, 0.0, 110.0, 105.0),
     (110.0, 5500.0, 0.0, 5.0, 250.0, 250.0 / 5250.0 * 100, 0.0, 0.0, False, False)),
    # CHANGED (1): legacy last_price 0.0, pnl -5000.0, pct -100.0, day -105.0 / -5250.0 / -100.0
    ("zero_ltp", _row("F", 50, 100.0, 0.0, 105.0),
     (105.0, 250.0, 5.0, 0.0, 0.0, 0.0, 0.0, 0.0, True, True)),
    # CHANGED (1): legacy last_price 0.0, pnl -5000.0, pct -100.0, day 0.0
    ("null_ltp_no_close", _row("G", 50, 100.0, None, 0.0),
     (100.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, True, True)),
    # CHANGED (1): legacy pnl +5000.0 (short priced at 0), day +4750.0
    ("zero_ltp_short", _row("H", -50, 100.0, 0.0, 95.0),
     (95.0, 250.0, 5.0, 0.0, 0.0, 0.0, 0.0, 0.0, True, True)),
    # CHANGED (2): realised from the fills rides on the row
    ("partly_closed", _row("I", 6, 100.0, 110.0, 100.0, realised=40.0),
     (110.0, 100.0, 100.0 / 600.0 * 100, 10.0, 60.0, 10.0, 40.0, 60.0, False, False)),
    ("partly_closed_unmarked", _row("J", 6, 100.0, 0.0, 0.0, realised=40.0),
     (100.0, 40.0, 40.0 / 600.0 * 100, 0.0, 0.0, 0.0, 40.0, 0.0, True, True)),
]


@pytest.mark.asyncio
@pytest.mark.parametrize("name,row,exp", CASES, ids=[c[0] for c in CASES])
async def test_paper_row_table(name, row, exp):
    resp = await _build([dict(row)])
    assert len(resp.rows) == 1
    r = resp.rows[0]
    assert tuple(getattr(r, f) for f in FIELDS) == exp
    assert r.mode == "paper"
    assert r.pnl == pytest.approx((r.last_price - r.average_price) * r.quantity + r.realised)


@pytest.mark.asyncio
async def test_unmarked_row_never_shows_a_full_loss_in_the_rollup():
    resp = await _build([dict(CASES[0][1]), dict(CASES[5][1])])
    assert sum(r.pnl for r in resp.rows) == 750.0          # legacy: 500 - 5000
    assert sum(r.day_change_val for r in resp.rows) == 250.0
    assert [r.price_estimated for r in resp.rows] == [False, True]


def _order(side, qty, px):
    o = MagicMock()
    o.account, o.symbol, o.exchange, o.product = ACC, "X", "NFO", "NRML"
    o.transaction_type, o.quantity, o.filled_quantity = side, qty, qty
    o.fill_price, o.initial_price = px, px
    o.filled_at = datetime.now(timezone.utc)
    return o


async def _synth(orders):
    scalars = MagicMock()
    scalars.all.return_value = orders
    result = MagicMock()
    result.scalars.return_value = scalars
    s = AsyncMock()
    s.__aenter__ = AsyncMock(return_value=s)
    s.__aexit__ = AsyncMock(return_value=False)
    s.execute = AsyncMock(return_value=result)
    with patch("backend.api.database.async_session", return_value=s), \
         patch("backend.api.helpers.exchange_clock.settlement_cutoff_for", new=AsyncMock(return_value=None)):
        return await paper.synthesize_paper_positions()


# name, fills, (qty, average_price, realised) or None when flat
LEDGER = [
    # LEGACY-SAME (never reduced: same average, realised 0)
    ("single_buy", [("BUY", 50, 100.0)], (50, 100.0, 0.0)),
    ("two_buys", [("BUY", 10, 6000.0), ("BUY", 10, 6200.0)], (20, 6100.0, 0.0)),
    ("single_sell", [("SELL", 10, 100.0)], (-10, 100.0, 0.0)),
    ("uneven_buys", [("BUY", 3, 101.37), ("BUY", 7, 99.13)], (10, abs(3 * 101.37 + 7 * 99.13) / 10, 0.0)),
    ("flat", [("BUY", 10, 100.0), ("SELL", 10, 110.0)], None),
    # CHANGED (2): legacy average is the break-even abs(net notional)/abs(net qty), realised absent
    ("partly_closed", [("BUY", 10, 100.0), ("SELL", 4, 110.0)], (6, 100.0, 40.0)),          # legacy avg 93.33
    ("realised_exceeds_cost", [("BUY", 10, 100.0), ("SELL", 8, 200.0)], (2, 100.0, 800.0)),  # legacy avg 300.0
    ("short_partly_covered", [("SELL", 10, 100.0), ("BUY", 4, 90.0)], (-6, 100.0, 40.0)),    # legacy avg 106.67
    ("through_zero", [("BUY", 10, 100.0), ("SELL", 15, 110.0)], (-5, 110.0, 100.0)),         # legacy avg 130.0
]


@pytest.mark.asyncio
@pytest.mark.parametrize("name,fills,exp", LEDGER, ids=[c[0] for c in LEDGER])
async def test_paper_ledger_table(name, fills, exp):
    rows = await _synth([_order(*f) for f in fills])
    if exp is None:
        assert rows == []
        return
    assert len(rows) == 1
    r = rows[0]
    assert (r["quantity"], r["average_price"], r["realised"]) == exp
    # realised + unrealised equals the cash identity ltp x net - net notional, at any ltp
    net_notional = sum((1 if s == "BUY" else -1) * q * p for s, q, p in fills)
    for ltp in (50.0, 100.0, 250.0):
        total = r["realised"] + (ltp - r["average_price"]) * r["quantity"]
        assert total == pytest.approx(ltp * r["quantity"] - net_notional)


@pytest.mark.asyncio
async def test_realised_exceeds_cost_end_to_end():
    """BUY 10 @ 100, SELL 8 @ 200, ltp 150: 800 realised + 100 open = 900.
    Legacy priced the open 2 at a 300 break-even average: -300."""
    rows = await _synth([_order("BUY", 10, 100.0), _order("SELL", 8, 200.0)])
    rows[0]["last_price"], rows[0]["prev_close"] = 150.0, 150.0
    r = (await _build(rows)).rows[0]
    assert (r.pnl, r.realised, r.unrealised, r.average_price) == (900.0, 800.0, 100.0, 100.0)


def test_paper_only_and_single_formula():
    from backend.api.routes import positions
    src = inspect.getsource(positions._build_paper_positions_response)
    assert "apply_paper_pnl(raw)" in src and "_avg) * _qty" not in src
    mod = inspect.getsource(pp)
    assert "broker" not in mod.replace("broker row", "") and "fetch_positions" not in mod
    assert paper._paper_accumulate_groups is pp._paper_accumulate_groups
