"""Characterisation of TODAY's close-price snapshot behaviour (#141, sprint S3).

Pins what the code does now, including the gaps, so the S3 change shows up as
a deliberate test edit. Real function bodies run; only DB, broker writers and
the clock are stubbed. Design brief: docs/features/price-snapshot.md.

S3 replaced the MCX/NSE SessionGuard recovery steps and the startup whole-book
snapshot with the close-price tasks, so their pins (gaps G1-G4) are gone; the new
behaviour is in test_price_snapshot_capture_2026_12_28.py.

Calendar used: Fri 2026-12-18 session, then Sat/Sun closed, Mon 2026-12-21.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

from backend.api.background_tasks import session_cycle as sc

IST = ZoneInfo("Asia/Kolkata")
FRI, SAT, SUN, MON = (date(2026, 12, d) for d in (18, 19, 20, 21))


def at(d: date, h: int, m: int = 0) -> datetime:
    return datetime(d.year, d.month, d.day, h, m, tzinfo=IST)


def _row(close: time):
    return SimpleNamespace(close_time=close, snapshot_time=None)


def _fake_session(result):
    """async_session() replacement returning *result* from every execute()."""
    session = AsyncMock()
    session.execute = AsyncMock(return_value=result)
    session.__aenter__ = AsyncMock(return_value=session)
    session.__aexit__ = AsyncMock(return_value=None)
    return MagicMock(return_value=session), session


@pytest.fixture
def fired(monkeypatch):
    """Capture _snapshot_fire calls and give each test clean sentinels."""
    mock = AsyncMock(return_value=True)
    monkeypatch.setattr(sc, "_snapshot_fire", mock)
    monkeypatch.setattr(sc, "_snapshot_fired_today", {"NON-MCX": None, "MCX": None})
    return mock


# -- MCX restart recovery (_sg_recover_mcx_snapshot) --------------------------

# -- NSE restart recovery (_sg_recover_nonmcx_snapshot) -----------------------

# -- Process-start whole-book snapshot (_ds_startup_snapshot) -----------------

# -- Lifecycle restart hydration ----------------------------------------------

async def _hydrate(monkeypatch, now, rows):
    from backend.api import database
    from backend.api.algo import market_lifecycle as ml
    result = MagicMock()
    result.all.return_value = rows
    factory, session = _fake_session(result)
    monkeypatch.setattr(database, "async_session", factory)
    monkeypatch.setattr(ml, "timestamp_indian", lambda: now)
    monkeypatch.setattr(ml, "_settled_offset_minutes", lambda: 15)
    obj = object.__new__(ml.MarketLifecycle)
    obj._init_state()
    await obj._hydrate_from_audit()
    return obj, session


@pytest.mark.asyncio
async def test_hydrate_never_recorded_close_is_replayed_within_26h(monkeypatch):
    now = at(SAT, 7, 0)
    obj, session = await _hydrate(monkeypatch, now, [("mcx", "open", at(FRI, 9, 0))])
    assert obj._open_state["mcx"] is True  # next poll fires the close
    params = session.execute.await_args.args[0].compile().params
    assert now - timedelta(hours=26) in params.values()  # older rows not read


@pytest.mark.asyncio
@pytest.mark.parametrize("now,marked_settled", [
    (at(FRI, 23, 40), False),  # control: still inside close + 15 min
    (at(SAT, 0, 30), True),    # gap: missed settled write is never made up
])
async def test_hydrate_missed_settled_write(monkeypatch, now, marked_settled):
    obj, _ = await _hydrate(monkeypatch, now, [("mcx", "close", at(FRI, 23, 30))])
    assert obj._settled_fired["mcx"] is marked_settled


# -- Previous close: held symbols vs watched symbols --------------------------

@pytest.mark.asyncio
async def test_holdings_prev_close_comes_from_snapshot_ltp(monkeypatch):
    from backend.api import database
    from backend.api.helpers import exchange_clock
    from backend.api.routes.holdings import _override_stale_close_for_holdings
    result = MagicMock()
    result.all.return_value = [("A1", "HELD", 100.0)]
    factory, _ = _fake_session(result)
    monkeypatch.setattr(database, "async_session", factory)
    monkeypatch.setattr(exchange_clock, "settlement_cutoff_for",
                        AsyncMock(return_value=at(MON, 8, 0)))
    raw = pd.DataFrame([
        {"account": "A1", "tradingsymbol": s, "exchange": "NSE", "quantity": 2,
         "last_price": 105.0, "prev_close": 90.0, "day_change": 0.0,
         "day_change_val": 0.0, "day_change_percentage": 0.0}
        for s in ("HELD", "NOSNAP")
    ])
    await _override_stale_close_for_holdings(raw)
    assert raw.loc[0, "prev_close"] == 100.0
    assert raw.loc[0, "day_change_val"] == 10.0
    assert raw.loc[1, "prev_close"] == 90.0  # no snapshot row: broker value stays


def test_watched_symbol_uses_broker_close_and_is_not_pinned():
    """The row builder is the raw broker quote; stored prices are applied after it
    (`price_for.overlay`, test_price_snapshot_readers_2026_12_28.py)."""
    from backend.api.routes.watchlist_quotes import _build_watchlist_quote_row
    item = SimpleNamespace(id=1, tradingsymbol="WATCHED", exchange="NSE")
    quote = {"NSE:WATCHED": {"last_price": 105.0, "ohlc": {"close": 98.0}}}
    row = _build_watchlist_quote_row(item, "NSE:WATCHED", "WATCHED", quote, {})
    assert (row.ltp, row.close, row.change) == (105.0, 98.0, 7.0)


@pytest.mark.parametrize("now,pinned", [(at(MON, 8, 30), True), (at(MON, 10, 0), False)])
def test_held_rows_are_pinned_before_the_open(now, pinned):
    """Positive control for the test above: held rows do get the 08:00 pin."""
    from backend.api.routes.holdings import _pin_pending_open_holdings
    raw = pd.DataFrame([{
        "tradingsymbol": "HELD", "exchange": "NSE", "quantity": 2,
        "average_price": 80.0, "last_price": 105.0, "prev_close": 100.0,
        "cur_val": 210.0, "inv_val": 160.0, "pnl": 50.0, "day_change": 5.0,
        "day_change_val": 10.0, "day_change_percentage": 5.0,
    }])
    with patch("backend.shared.helpers.date_time_utils.timestamp_indian", return_value=now), \
         patch("backend.api.helpers.snapshot_gate.is_segment_pending_open",
               lambda _e, n: n.time() < time(9, 15)), \
         patch("backend.api.routes.positions_pending_open"
               ".is_segment_preopen_estimate_window", lambda *_: False):
        _pin_pending_open_holdings(raw)
    assert raw.loc[0, "last_price"] == (100.0 if pinned else 105.0)
    assert raw.loc[0, "day_change_val"] == (0.0 if pinned else 10.0)


# -- Sparkline snapshot symbol set --------------------------------------------

@pytest.mark.asyncio
async def test_sparkline_universe_is_watchlist_and_book_only(monkeypatch):
    """Winners/losers (movers) are not read, so they get no close series."""
    from backend.api.algo import daily_snapshot as ds
    watch, book = MagicMock(), MagicMock()
    watch.all.return_value = [("WATCHED", "NSE")]
    book.all.return_value = [("HELD", "NSE")]
    factory, session = _fake_session(None)
    session.execute = AsyncMock(side_effect=[watch, book])
    monkeypatch.setattr(ds, "async_session", factory)
    assert await ds._sparkline_universe_symbols() == [("HELD", "NSE"), ("WATCHED", "NSE")]
    sql = " ".join(str(c.args[0]) for c in session.execute.await_args_list)
    assert "movers" not in sql


# -- Movers snapshot keeps the broker's previous close ------------------------

@pytest.mark.asyncio
async def test_movers_offhours_serves_stored_broker_prices(monkeypatch):
    import json
    from backend.api.routes import watchlist as wl
    snap = SimpleNamespace(payload_json=json.dumps([{
        "tradingsymbol": "MOVER", "exchange": "NSE", "last_price": 110.0,
        "previous_close": 100.0, "change_pct": 10.0, "peak_pct": 10.0,
    }]))
    monkeypatch.setattr(wl, "_load_latest_movers_snapshot", AsyncMock(return_value=snap))
    rows, reason = await wl._get_movers_now_off_hours()
    assert reason == "snapshot"
    # At/after 08:00 the same stored pair is served: no rebase, day change stays.
    assert (rows[0].last_price, rows[0].previous_close, rows[0].change_pct) == (110.0, 100.0, 10.0)


# -- Held symbol whose last session was never snapshotted ----------------------

@pytest.mark.asyncio
async def test_holdings_prev_close_query_has_no_lower_bound(monkeypatch):
    """Friday's row missing: Thursday's ltp is taken, so a reader that only
    falls back when daily_book is EMPTY would never use a late Friday price."""
    from backend.api import database
    from backend.api.helpers import exchange_clock
    from backend.api.routes.holdings import _override_stale_close_for_holdings
    result = MagicMock()
    result.all.return_value = [("A1", "HELD", 95.0, at(date(2026, 12, 17), 15, 45))]
    factory, session = _fake_session(result)
    monkeypatch.setattr(database, "async_session", factory)
    monkeypatch.setattr(exchange_clock, "settlement_cutoff_for",
                        AsyncMock(return_value=at(MON, 8, 0)))
    raw = pd.DataFrame([{
        "account": "A1", "tradingsymbol": "HELD", "exchange": "NSE", "quantity": 1,
        "last_price": 105.0, "day_change": 0.0, "day_change_val": 0.0,
        "day_change_percentage": 0.0,
    }])
    await _override_stale_close_for_holdings(raw)
    assert raw.loc[0, "prev_close"] == 95.0
    sql = str(session.execute.await_args_list[0].args[0])   # own-account lookup
    assert "captured_at < :today_08" in sql and "captured_at >" not in sql


# -- Completeness is per gate, driven through the real sentinel preload --------

# -- Watchlist route fetch at 08:30 --------------------------------------------

@pytest.mark.asyncio
async def test_watchlist_fetch_at_0830_returns_live_broker_values(monkeypatch):
    from backend.api.routes import watchlist as wl
    from backend.shared.helpers import date_time_utils
    monkeypatch.setattr(date_time_utils, "timestamp_indian", lambda: at(MON, 8, 30))
    monkeypatch.setattr(wl, "_build_watchlist_key_map",
                        AsyncMock(return_value={1: ("NSE:WATCHED", "WATCHED")}))
    broker = AsyncMock(return_value={
        "NSE:WATCHED": {"last_price": 105.0, "ohlc": {"close": 98.0}}})
    monkeypatch.setattr(wl, "_batch_broker_quotes", broker)
    rows = await wl._fetch_quotes(
        [SimpleNamespace(id=1, tradingsymbol="WATCHED", exchange="NSE")])
    broker.assert_awaited_once()  # no closed or pre-open gate
    assert (rows[0].ltp, rows[0].close) == (105.0, 98.0)


# -- Batch quote: closed only when EVERY requested exchange is closed ----------

@pytest.mark.parametrize("exchanges,closed", [
    ({"NSE"}, True),
    ({"NSE", "MCX"}, False),  # gap: NSE symbols then go to the broker live
])
def test_mixed_batch_after_nse_close_takes_live_path(monkeypatch, exchanges, closed):
    from backend.api.routes import quote
    from backend.brokers import broker_apis
    from backend.shared.helpers import date_time_utils
    monkeypatch.setattr(date_time_utils, "timestamp_indian", lambda: at(MON, 18, 0))
    monkeypatch.setattr(broker_apis, "fetch_holidays", lambda *_a, **_k: set())
    assert quote._all_exchanges_closed(exchanges) is closed


# -- Movers: replayed close date, and the same-date NSE merge ------------------

@pytest.mark.asyncio
async def test_forced_movers_snapshot_is_dated_by_wall_clock(monkeypatch):
    from backend.api import cache
    from backend.api.routes import watchlist as wl
    from backend.brokers import registry
    from backend.shared.helpers import date_time_utils
    save = AsyncMock()
    broker = SimpleNamespace(quote=lambda _k: {
        "NSE:MOVER": {"last_price": 110.0, "ohlc": {"close": 100.0}}})
    monkeypatch.setattr(date_time_utils, "timestamp_indian", lambda: at(SAT, 0, 30))
    monkeypatch.setattr(cache, "get_or_fetch", AsyncMock(return_value=None))
    monkeypatch.setattr(registry, "get_market_data_broker", lambda: broker)
    monkeypatch.setattr(wl, "_force_movers_build_key_map", lambda _i: {"NSE:MOVER": "MOVER"})
    monkeypatch.setattr(wl, "_save_movers_snapshot", save)
    assert await wl._force_movers_snapshot() == 1
    assert save.await_args.args[1] == SAT.isoformat()  # Friday's session, Saturday's date


@pytest.mark.asyncio
@pytest.mark.parametrize("today,count", [(FRI, 1), (SAT, 0)])
async def test_nse_snapshot_merge_is_same_date_only(monkeypatch, today, count):
    import json
    from backend.api.routes import watchlist as wl
    snap = SimpleNamespace(captured_at=at(FRI, 15, 30), payload_json=json.dumps([{
        "tradingsymbol": "MOVER", "exchange": "NSE", "last_price": 110.0,
        "previous_close": 100.0, "change_pct": 10.0, "peak_pct": 10.0,
    }]))
    monkeypatch.setattr(wl, "_load_latest_movers_snapshot", AsyncMock(return_value=snap))
    assert len(await wl._nse_snapshot_as_live_dict(today.isoformat())) == count
