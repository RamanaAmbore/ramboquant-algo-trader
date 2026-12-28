"""Currency (CDS, BCD) follows its own 09:00-17:00 weekday hours in every reader, and
in the market cycle (#142). The day used: a Tuesday with MCX closed, so MCX being open
cannot hide a reader that applies equity hours to currency."""
import asyncio
from datetime import date, datetime, time
from types import SimpleNamespace

import pytest

from backend.api.algo import market_cycle_calendar as cal
from backend.api.algo.market_cycle_stages import CDS_OPEN, CYCLE, EXCHANGES_OF
from backend.api.algo.market_cycle_types import UNKNOWN_HOURS
from backend.api.background_tasks import market_status as ms
from backend.api.helpers import exchange_clock as ec
from backend.api.helpers import exchange_clock_holidays as ech
from backend.api.helpers import market_status_resolver as msr
from backend.api.helpers import segment_cfg
from backend.api.persistence import intraday_store
from backend.api.routes import quote
from backend.brokers import broker_apis as ba
from backend.brokers.service import calendar_gate, schedule_gate
from backend.shared.helpers import date_time_utils as dtu

DAY, SAT = date(2027, 1, 5), date(2027, 1, 9)


def _times(d):
    h = cal.hours(d, "CDS")
    return h.open, h.close


def _close_trigger(d):
    return CYCLE.stages["1700-cds-close"].at(d)


def _row(gate, exchanges, open_time, close_time, day=None, is_open=True):
    return SimpleNamespace(gate=gate, exchanges=exchanges, date=day, weekdays=[0, 1, 2, 3, 4],
                           session_name="regular", is_open=is_open, open_time=open_time,
                           close_time=close_time, source="operator", reason=None,
                           snapshot_time=None, snapshot_reset_time=time(8, 0))


DEFAULTS = [_row("NON-MCX", ["NSE", "BSE", "NFO", "BFO", "CDS"], time(8), time(15, 30)),
            _row("MCX", ["MCX", "NCO"], time(8), time(23, 55)),
            _row("CURRENCY", ["CDS", "BCD"], time(9), time(17))]
MCX_SHUT = _row("MCX", ["MCX", "NCO"], None, None, DAY, False)
STOCKS_SHUT = _row("NON-MCX", ["NSE", "BSE", "NFO", "BFO"], None, None, DAY, False)


@pytest.fixture
def world(monkeypatch):
    state = SimpleNamespace(holidays=set(), special={})
    monkeypatch.setattr(ec, "_CACHE", DEFAULTS + [MCX_SHUT])
    monkeypatch.setattr(ech, "_HOLIDAYS", {"NSE": set(), "MCX_FULL": set()})
    monkeypatch.setattr(ech, "is_feed_holiday", lambda gate, d: d in state.holidays)
    monkeypatch.setattr(ba, "fetch_holidays", lambda e="NSE": state.holidays)
    monkeypatch.setattr(ba, "fetch_special_sessions", lambda e="NSE": state.special.get(e, []))

    async def _special(exchange, day):
        return state.special.get(exchange, [])

    async def _holidays(exchange):
        return state.holidays

    async def _dated(day):
        return [vars(r) for r in ec._CACHE if r.date == day]

    monkeypatch.setattr(ba, "_read_special_sessions_async", _special)
    monkeypatch.setattr(ba, "_read_market_holidays_async", _holidays)
    monkeypatch.setattr(schedule_gate, "_read_dated_rows", _dated)
    monkeypatch.setattr(calendar_gate, "resolve_mcx_gate_bounds",
                        lambda d: asyncio.sleep(0, (time(8), time(23, 55))))
    monkeypatch.setattr(dtu, "is_trading_day",
                        lambda d, h, **kw: d.weekday() < 5 and d not in h)
    monkeypatch.setattr(dtu, "_parse_extra_trading_days", lambda: set())
    schedule_gate.reset()
    ms._MARKET_STATUS_CACHE.clear()
    monkeypatch.setattr(ms, "_MARKET_STATUS_CACHE_DATE", None)
    yield state
    schedule_gate.reset()
    ms._MARKET_STATUS_CACHE.clear()


def _at(monkeypatch, hh, mm, day=DAY):
    now = datetime(day.year, day.month, day.day, hh, mm, tzinfo=dtu.INDIAN_TIMEZONE)
    monkeypatch.setattr(dtu, "timestamp_indian", lambda: now)
    monkeypatch.setattr(ec, "_now_ist", lambda: now)
    return now


@pytest.mark.parametrize("hh,mm,is_open", [(8, 59, False), (9, 5, True), (16, 0, True), (17, 1, False)])
@pytest.mark.parametrize("extra", [[], [STOCKS_SHUT]])
def test_every_reader_uses_currency_hours(world, monkeypatch, hh, mm, is_open, extra):
    monkeypatch.setattr(ec, "_CACHE", DEFAULTS + [MCX_SHUT] + extra)
    now = _at(monkeypatch, hh, mm)
    ms._MARKET_STATUS_CACHE["NON-MCX"] = {"is_trading_day": not extra, "open_time": time(8),
                                          "close_time": time(15, 30)}
    monkeypatch.setattr(ms, "_MARKET_STATUS_CACHE_DATE", DAY)
    for code in ("CDS", "BCD"):
        assert quote._is_exchange_segment_closed(code) is (not is_open), code
        assert ms.is_segment_open_cached(code, now) is is_open, code
    assert segment_cfg.currency_open(now) is is_open
    if extra or hh >= 16:  # the stock segment is shut, so only currency can answer
        assert dtu.is_any_segment_open(now) is is_open
        # ticker failover checks stay off: with no currency token subscribed, silence
        # would read as a dead account and swap it
        assert asyncio.run(calendar_gate.any_segment_open_now()) is False
        assert ms.is_any_segment_open_cached(now) is is_open


@pytest.mark.parametrize("code", ["NSE", "NFO", "BFO"])
def test_stock_exchanges_keep_their_hours(world, monkeypatch, code):
    _at(monkeypatch, 16, 0)
    assert quote._is_exchange_segment_closed(code) is True
    _at(monkeypatch, 15, 0)
    assert quote._is_exchange_segment_closed(code) is False


@pytest.mark.parametrize("code", ["MCX", "NCO"])
def test_commodity_exchanges_follow_mcx(world, monkeypatch, code):
    monkeypatch.setattr(ec, "_CACHE", DEFAULTS)
    _at(monkeypatch, 18, 0)
    assert quote._is_exchange_segment_closed(code) is False
    assert dtu.close_time_for_exchange(code, DAY) == dtu.close_time_for_exchange("MCX", DAY)


def test_close_time_without_a_schedule_is_the_exchange_own(world, monkeypatch):
    monkeypatch.setattr(ec, "_CACHE", [])
    dtu.clear_close_time_cache()
    assert dtu.close_time_for_exchange("CDS", DAY) == (17, 0)
    assert dtu.close_time_for_exchange("BCD", DAY) == (17, 0)
    assert dtu.close_time_for_exchange("NFO", DAY) == (15, 30)
    dtu.clear_close_time_cache()


@pytest.mark.parametrize("exchange,utc,complete", [  # IST = UTC + 05:30
    ("CDS", "10:00", False), ("CDS", "10:30", True), ("BCD", "10:00", False),
    ("NCO", "10:00", False), ("NCO", "17:30", True), ("NFO", "09:30", True)])
def test_cached_bars_are_complete_only_at_the_own_close(exchange, utc, complete):
    bar = {"bar_ts": f"2027-01-05T{utc}:00Z"}
    assert intraday_store._is_complete_historical([bar], exchange) is complete


def test_market_cycle_currency_day_and_times(world, monkeypatch):
    md = lambda d, x="CDS": asyncio.run(cal.market_day(d, x))
    assert EXCHANGES_OF[CDS_OPEN] == ("CDS",)
    assert md(DAY) == cal.OPEN and md(DAY, "BCD") == cal.OPEN and md(DAY, "NCO") == cal.CLOSED
    assert md(SAT) == cal.CLOSED
    assert _times(DAY) == (time(9), time(17))
    assert _times(SAT) == (time(9), time(17))  # a trigger always resolves
    assert _close_trigger(DAY).time() == time(17)
    world.holidays = {DAY}
    assert md(DAY) == cal.CLOSED


def test_market_cycle_currency_overrides(world, monkeypatch):
    monkeypatch.setattr(ec, "_CACHE", DEFAULTS + [STOCKS_SHUT])
    assert asyncio.run(cal.market_day(DAY, "CDS")) == cal.OPEN
    dated = _row("CURRENCY", ["CDS", "BCD"], time(10), time(13), DAY)
    monkeypatch.setattr(ec, "_CACHE", DEFAULTS + [dated])
    assert _times(DAY) == (time(10), time(13))
    assert _close_trigger(DAY).time() == time(13)
    shut = _row("CURRENCY", ["CDS", "BCD"], None, None, SAT, False)
    monkeypatch.setattr(ec, "_CACHE", DEFAULTS + [shut])
    assert asyncio.run(cal.market_day(SAT, "CDS")) == cal.CLOSED


def test_market_cycle_currency_without_a_default_row(world, monkeypatch):
    monkeypatch.setattr(ec, "_CACHE", DEFAULTS[:2])
    assert asyncio.run(cal.market_day(DAY, "CDS")) == cal.OPEN
    assert asyncio.run(cal.market_day(SAT, "CDS")) == cal.CLOSED


def test_cds_close_stage_sits_after_the_start_stage():
    assert list(CYCLE.stages) == ["0530-all-start", "1530-nse-close", "1700-cds-close",
                                  "2330-mcx-close"]
    CYCLE.finalize()


def test_cds_close_trigger_resolves_while_the_schedule_is_not_loaded(world, monkeypatch):
    monkeypatch.setattr(ec, "_CACHE", [])
    assert cal.hours(DAY, "CDS") == UNKNOWN_HOURS
    assert _close_trigger(DAY).time() == time(17)
    assert _close_trigger(DAY).tzinfo == dtu.INDIAN_TIMEZONE
    CYCLE.finalize()


def test_a_closed_date_row_wins_over_a_special_session(world, monkeypatch):
    world.special = {"NSE": [{"date": SAT, "start": time(18), "end": time(19)}]}
    shut = _row("CURRENCY", ["CDS", "BCD"], None, None, SAT, False)
    monkeypatch.setattr(ec, "_CACHE", DEFAULTS + [shut])
    assert asyncio.run(cal.market_day(SAT, "CDS")) == cal.CLOSED
    assert _times(SAT) == (time(9), time(17))


@pytest.mark.parametrize("flags,expected", [
    ({"cds_open": True}, True), ({"cds_open": False}, False), ({"nse_open": True}, True)])
async def test_agent_dry_run_counts_currency_as_market_open(monkeypatch, flags, expected):
    from backend.api import background
    from backend.api.algo import agent_engine
    from backend.api.routes import agents_dry_run
    empty = lambda: (_ for _ in ()).throw(RuntimeError("no broker in tests"))
    monkeypatch.setattr(background, "_fetch_holdings_direct", empty)
    monkeypatch.setattr(background, "_fetch_positions_direct", empty)
    monkeypatch.setattr(ba, "fetch_margins", empty)
    monkeypatch.setattr(ba, "warm_special_sessions_cache", lambda: asyncio.sleep(0))
    monkeypatch.setattr(agent_engine, "_build_context", lambda now: dict(flags))
    ctx = await agents_dry_run._dry_run_context(datetime(2027, 1, 5, 16, 0))
    assert bool(ctx["any_market_open"]) is expected


async def test_direct_ticker_unsubscribe_keeps_currency_and_nco(monkeypatch):
    from backend.api.persistence import instruments_store
    from backend.brokers import kite_ticker
    tokens = {"MCX": 1, "NCO": 2, "CDS": 3, "BCD": 4}

    async def _instruments(code):
        return {code: tokens[code]}

    monkeypatch.setattr(instruments_store, "get_or_fetch_instruments", _instruments)
    dropped = []
    ticker = kite_ticker.TickerManager.__new__(kite_ticker.TickerManager)
    ticker._lock, ticker._subscribed = __import__("threading").Lock(), {1, 2, 3, 4, 5}
    ticker.unsubscribe = dropped.extend
    await ticker.unsubscribe_non_mcx()
    assert dropped == [5]


def test_special_session_filed_under_nse_moves_currency_day_and_times(world, monkeypatch):
    world.special = {"NSE": [{"date": SAT, "start": time(18), "end": time(19)}]}
    assert asyncio.run(cal.market_day(SAT, "CDS")) == cal.OPEN
    assert _times(SAT) == (time(18), time(19))


@pytest.mark.parametrize("cds_open,fired", [(True, 0), (False, 1)])
async def test_startup_snapshot_waits_while_only_currency_is_open(monkeypatch, cds_open, fired):
    from backend.api.background_tasks import session_cycle as sc
    from backend.api.background_tasks import startup_snapshot_guard as guard
    from backend.api.algo import snapshot_replay_guard as replay
    calls = []

    async def _fire(label, **kw):
        calls.append(label)

    monkeypatch.setattr(sc, "_snapshot_fire", _fire)
    monkeypatch.setattr(sc, "_snapshot_fired_today", {})
    monkeypatch.setattr(sc, "is_trading_day_today", lambda d: True)
    monkeypatch.setattr(guard, "schedule_cold", lambda: asyncio.sleep(0, False))
    monkeypatch.setattr(replay, "settled_gates", lambda d: asyncio.sleep(0, set()))
    monkeypatch.setattr(ec, "is_exchange_open", lambda e: e == "CDS" and cds_open)
    await sc._ds_startup_snapshot(datetime(2027, 1, 5, 16, 0, tzinfo=dtu.INDIAN_TIMEZONE))
    assert len(calls) == fired


async def test_ticker_calendar_connects_for_currency_when_rows_close_the_rest(world, monkeypatch):
    from backend.api.background_tasks import session_cycle as sc
    monkeypatch.setattr(ec, "_CACHE", DEFAULTS + [MCX_SHUT, STOCKS_SHUT])
    monkeypatch.setattr(ec, "refresh", lambda: asyncio.sleep(0))
    assert await sc._ticker_calendar_verdict(DAY) == sc._CAL_OPEN
