"""#172: a mid-session restart must not turn the later real close into a "late replay".

Production, 29 Dec: a 14:41 restart flagged every exchange as replay. The NSE close then
forced end-of-day on the still-open MCX and stored its afternoon price marked settled, so
the MCX close and settlement writes were skipped as "settled EOD row exists"."""
import asyncio
import json
from datetime import date, datetime
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.api.algo import daily_snapshot as ds
from backend.api.algo import market_lifecycle_handlers as mlh
from backend.api.helpers import exchange_clock as ec
from backend.shared.helpers.date_time_utils import INDIAN_TIMEZONE
from backend.tests.test_market_lifecycle import (  # noqa: F401  (fixtures)
    _FakeHydrateSession, freeze_audit, freeze_now, lifecycle, stub_holidays, stub_segments,
)

D = date(2026, 12, 29)
NOW = datetime(2026, 12, 29, 15, 46, tzinfo=INDIAN_TIMEZONE)
RAW = {"tradingsymbol": "GOLDM27JANFUT", "exchange": "MCX", "quantity": -70,
       "overnight_quantity": -70, "average_price": 122400.0, "last_price": 124552.0,
       "close_price": 123800.0, "pnl": -100.0, "multiplier": 10}


@pytest.mark.asyncio
async def test_restart_while_open_then_real_close_is_not_a_replay(
    lifecycle, stub_segments, stub_holidays, freeze_audit, freeze_now,
):
    from backend.api.algo import market_lifecycle as ml_mod

    freeze_now["now"] = freeze_now["now"].replace(hour=14, minute=41)
    rows = [("mcx", "open", freeze_now["now"].replace(hour=9, minute=0))]
    seen = []

    async def cb(e, t):
        seen.append(lifecycle.is_replay_close(e))
    lifecycle.register("mcx:close", cb)
    lifecycle.register("mcx:close_settled", cb)
    with patch("backend.api.database.async_session", _FakeHydrateSession(rows)):
        ml_mod._test_state_fn = lambda exch, now: exch == "mcx"
        await lifecycle.poll()
        assert not lifecycle.is_replay_close("mcx")
        freeze_now["now"] = freeze_now["now"].replace(hour=23, minute=56)
        ml_mod._test_state_fn = lambda exch, now: False
        await lifecycle.poll()
    assert seen == [False]


@pytest.mark.parametrize("mcx_open, final", [(True, False), (False, True)])
def test_only_a_final_row_is_flagged_settled(mcx_open, final):
    holding = {"tradingsymbol": "INFY", "exchange": "MCX", "quantity": 1,
               "average_price": 1.0, "last_price": 2.0, "close_price": 1.5, "pnl": 1.0}
    with patch.object(ds, "snapshot_mid_session", lambda e, m: mcx_open):
        rows = (ds._positions_rows("A", D, [RAW], NOW, settled=True)
                + ds._holdings_rows("A", D, [holding], NOW, settled=True))
    flags = [json.loads(r["payload_json"])["snapshot_extras"]["settled"] for r in rows]
    assert flags == [final, final]


def _run_snapshot(**kwargs):
    """`snapshot_daily_book` at 15:46 with MCX open; returns (position rows, prune flag)."""
    broker = MagicMock(account="A")
    raw = {"holdings": [], "positions": [RAW], "trades": [], "funds": [],
           "positions_confirmed": True, "fetch_errors": []}
    conns = MagicMock(conn={"A": object()})
    upsert, prune = AsyncMock(return_value=0), AsyncMock()
    with patch.object(ds, "_get_connections", lambda: conns), \
         patch("backend.brokers.registry.all_brokers", lambda: [broker]), \
         patch.object(ds, "_fetch_account_data", lambda *a: raw), \
         patch.object(ds, "_upsert_rows", upsert), \
         patch.object(ds, "_prune_and_mark_positions", prune), \
         patch("backend.api.algo.daily_snapshot_alerts.alert_zero_row_snapshot", AsyncMock()), \
         patch.object(ec, "_CACHE", []), \
         patch.object(ec, "is_exchange_open", lambda e: e == "MCX"):
        asyncio.run(ds.snapshot_daily_book(target_date=D, **kwargs))
    return upsert.call_args_list[1].args[0], prune.call_args.args[4]


def test_replay_does_not_store_an_open_exchange_price_as_its_close():
    rows, prune_allowed = _run_snapshot(settled=True, market_open=False, force_eod=False)
    assert rows[0]["ltp"] is None
    assert json.loads(rows[0]["payload_json"])["snapshot_extras"]["settled"] is False
    assert prune_allowed is False               # GAP-72 stays


def test_forced_end_of_day_still_applies_by_default():
    rows, _ = _run_snapshot(market_open=False)
    assert rows[0]["ltp"] == 124552.0


@pytest.mark.parametrize("replay", [True, False])
def test_lifecycle_close_never_forces_end_of_day(replay):
    snap = AsyncMock(return_value={"errors": []})
    with patch.object(mlh, "_replay_redundant", AsyncMock(return_value=False)), \
         patch.object(ds, "snapshot_daily_book", snap), \
         patch.object(ds, "snapshot_sparkline", AsyncMock(return_value={})), \
         patch("backend.api.algo.market_lifecycle.market_lifecycle.is_replay_close",
               lambda e: replay):
        asyncio.run(mlh._snapshot_close("nse", "close"))
    assert snap.call_args.kwargs == {
        "settled": False, "market_open": not replay, "force_eod": False}


def test_replay_close_holds_with_a_populated_leftover_schedule(monkeypatch):
    """#221: an earlier test can leave a populated `exchange_clock._CACHE`; the
    replay snapshot must still store a NULL close, not crash on the cache."""
    from types import SimpleNamespace
    leftover = [SimpleNamespace(gate="MCX", exchanges=["MCX"], date=None)]
    monkeypatch.setattr(ec, "_CACHE", leftover)
    rows, prune_allowed = _run_snapshot(settled=True, market_open=False, force_eod=False)
    assert rows[0]["ltp"] is None, f"replay stored ltp {rows[0]['ltp']} as close"
    assert ec._CACHE is leftover, "_run_snapshot must not leave the schedule cache swapped"
    assert prune_allowed is False
