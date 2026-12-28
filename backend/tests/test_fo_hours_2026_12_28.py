"""Equity F&O (NFO, BFO) closes 15:45; cash keeps 15:30; an expiring index contract
stops at the cash close, an expiring stock contract does not (#140, SEBI circular
HO/47/11/11(3)2025-MRD-POD2/I/23843/2026). The day used: a Tuesday with MCX closed,
so MCX being open cannot hide a reader that applies cash hours to F&O."""
import asyncio
from datetime import date, datetime, time, timezone
from types import SimpleNamespace

import pytest
from unittest.mock import AsyncMock

from backend.api.algo import actions, actions_paper, agent_engine, grammar, market_lifecycle
from backend.api.algo import market_lifecycle_handlers as handlers
from backend.api.algo import snapshot_replay_guard as guard
from backend.api.algo import expiry_cycle_offsets as offs
from backend.api.algo.expiry_terminal_check import _bucket
from backend.api.background_tasks import market_status as ms
from backend.api.helpers import exchange_clock as ec
from backend.api.helpers import exchange_clock_holidays as ech
from backend.api.helpers import fo_contract as fo
from backend.api.helpers import market_status_resolver as msr
from backend.brokers import broker_apis as ba
from backend.brokers.service import schedule_gate
from backend.shared.helpers import date_time_utils as dtu

DAY = date(2027, 1, 5)
INDEX_OPT, STOCK_OPT = "NIFTY2710524000CE", "RELIANCE27JAN2800CE"
IST = dtu.INDIAN_TIMEZONE


def at(hh, mm):
    return datetime(2027, 1, 5, hh, mm, tzinfo=IST)


def _row(gate, exchanges, open_time, close_time, day=None, is_open=True):
    return SimpleNamespace(gate=gate, exchanges=exchanges, date=day, weekdays=[0, 1, 2, 3, 4],
                           session_name="regular", is_open=is_open, open_time=open_time,
                           close_time=close_time, source="operator", reason=None,
                           snapshot_time=None, snapshot_reset_time=time(8, 0))


DEFAULTS = [_row("NON-MCX", ["NSE", "BSE", "NFO", "BFO", "CDS"], time(8), time(15, 30)),
            _row("MCX", ["MCX", "NCO"], time(8), time(23, 55)),
            _row("CURRENCY", ["CDS", "BCD"], time(9), time(17))]
MCX_SHUT = _row("MCX", ["MCX", "NCO"], None, None, DAY, False)


@pytest.fixture
def world(monkeypatch):
    clock = SimpleNamespace(now=at(15, 40))
    monkeypatch.setattr(ec, "_CACHE", DEFAULTS + [MCX_SHUT])
    monkeypatch.setattr(ec, "_now_ist", lambda: clock.now)
    monkeypatch.setattr(ech, "is_feed_holiday", lambda gate, d: False)
    monkeypatch.setattr(ba, "fetch_holidays", lambda e="NSE": set())
    monkeypatch.setattr(ba, "fetch_special_sessions", lambda e="NSE": [])
    monkeypatch.setattr(dtu, "is_trading_day", lambda d, h, **kw: d.weekday() < 5 and d not in h)
    monkeypatch.setattr(dtu, "_parse_extra_trading_days", lambda: set())
    monkeypatch.setattr(dtu, "timestamp_indian", lambda: clock.now)
    monkeypatch.setattr(grammar, "_real_expiry_date_for_symbol", lambda s: DAY)
    dtu._CLOSE_TIME_CACHE.clear()
    yield clock
    dtu._CLOSE_TIME_CACHE.clear()


@pytest.mark.parametrize("exchange, is_open", [("NFO", True), ("BFO", True),
                                               ("NSE", False), ("BSE", False)])
def test_clock_between_cash_and_fo_close(world, exchange, is_open):
    assert ec.is_exchange_open(exchange) is is_open


def test_any_segment_open_keeps_cash_only_questions_on_cash(world):
    assert ec.is_any_segment_open() is True
    assert ec.is_any_segment_open(["NSE"]) is False
    world.now = at(15, 46)  # currency is still open, the stock day is not
    assert ec.is_any_segment_open(["NSE", "NFO"]) is False


def test_stock_day_snapshot_and_teardown_follow_the_fo_close(world):
    row = ec._effective_gate_rows("NON-MCX")[0]
    assert row.close_time == time(15, 45)
    assert ec._effective_snapshot_time(row) == time(16, 0)
    assert msr.session_close(ec._effective_gate_rows("NON-MCX"), "NSE", DAY) == time(15, 45)
    nse = [s for s in ms._get_segments() if s["name"] == "NON-MCX"]
    assert nse[0]["hours_end"] == time(15, 45)
    assert DEFAULTS[0].close_time == time(15, 30)  # the stored row is untouched


def test_dated_row_applies_to_cash_and_fo_as_written(world, monkeypatch):
    early = _row("NON-MCX", ["NSE", "NFO"], time(9, 15), time(13), DAY)
    monkeypatch.setattr(ec, "_CACHE", DEFAULTS + [MCX_SHUT, early])
    assert ec._effective_gate_rows("NON-MCX")[0].close_time == time(13)
    assert dtu.close_time_for_exchange("NFO", DAY) == (13, 0)


def test_close_times_per_exchange_and_contract(world):
    assert dtu.close_time_for_exchange("NSE", DAY) == (15, 30)
    assert dtu.close_time_for_exchange("NFO", DAY) == (15, 45)
    assert dtu.close_time_for_exchange("CDS", DAY) == (17, 0)
    assert fo.contract_close_hm("NFO", DAY, INDEX_OPT) == (15, 30)
    assert fo.contract_close_hm("BFO", DAY, "SENSEX") == (15, 30)
    assert fo.contract_close_hm("NFO", DAY, STOCK_OPT) == (15, 45)
    assert fo.analytics_close_hm("NIFTY", DAY) == (15, 30)
    assert fo.analytics_close_hm("RELIANCE", DAY) == (15, 45)


def test_expiry_close_cycle_stays_on_the_index_close(world):
    """Expiry close order timing is unchanged: every NFO cycle instant still counts
    back from 15:30, the earliest close among the expiring contracts."""
    close = datetime(2027, 1, 5, 10, 0, tzinfo=timezone.utc)  # 15:30 IST
    assert offs.resolved_close_utc("NFO", DAY) == close
    assert offs.close_hm("NFO", DAY) == (15, 30)
    assert _bucket("NFO") == "NFO" and _bucket("MCX") == "MCX"


@pytest.mark.parametrize("hh, mm, exchange, symbol, allowed", [
    (15, 40, "NFO", STOCK_OPT, True),    # stock expiry trades to 15:45
    (15, 40, "NFO", INDEX_OPT, False),   # expiring index stopped at 15:30
    (15, 40, "NFO", None, True),
    (15, 20, "NFO", INDEX_OPT, True),
    (15, 40, "NSE", None, False),        # cash unchanged
    (15, 46, "NFO", STOCK_OPT, False),
])
def test_order_gate(world, hh, mm, exchange, symbol, allowed):
    world.now = at(hh, mm)
    ctx = agent_engine._build_context(world.now)
    assert agent_engine._symbol_exchange_open(exchange, ctx, symbol) is allowed


def test_nse_minute_tokens_stay_on_cash(world):
    ctx = agent_engine._build_context(at(15, 20))
    assert ctx["nse_open"] and ctx["nfo_open"]
    assert ctx["minutes_until_nse_close"] == 10
    assert ctx["minutes_until_nfo_close"] == 25


def test_a_closed_date_row_still_blocks_fo(world, monkeypatch):
    shut = _row("NON-MCX", ["NSE", "BSE", "NFO", "BFO"], None, None, DAY, False)
    monkeypatch.setattr(ec, "_CACHE", DEFAULTS + [MCX_SHUT, shut])
    ctx = agent_engine._build_context(at(11, 0))
    ctx.update(msr.gate_keys(at(11, 0), {"equity": {"holiday_exchange": "NSE", "hours_start": "09:15",
                                                  "hours_end": "15:30"}}, None))
    assert agent_engine._symbol_exchange_open("NFO", ctx) is False


def test_lifecycle_has_an_fo_close_after_cash(world):
    segments = market_lifecycle._enumerate_exchanges(DAY)
    assert segments["nse"]["hours_end"] == time(15, 30)
    assert segments["nfo"]["hours_end"] == time(15, 45)
    assert segments["nfo"]["calendar"] == "NSE"
    assert market_lifecycle._exchange_is_open(segments["nfo"], at(15, 40)) is True
    assert market_lifecycle._exchange_is_open(segments["nse"], at(15, 40)) is False


def test_connection_service_reads_fo_on_the_stock_gate(world, monkeypatch):
    async def _dated(day):
        return [vars(_row("NON-MCX", ["NFO"], time(9, 15), time(13), DAY))]

    monkeypatch.setattr(schedule_gate, "_read_dated_rows", _dated)
    schedule_gate.reset()
    cfg = {"holiday_exchange": "NSE", "exchanges": ["NFO"]}
    assert asyncio.run(schedule_gate.segment_now(cfg, at(12, 0))) is True
    assert asyncio.run(schedule_gate.segment_now(cfg, at(14, 0))) is False
    schedule_gate.reset()


def test_a_today_pin_row_keeps_the_expiry_anchor_on_the_cash_close(world, monkeypatch):
    pin = _row("NON-MCX", ["NSE", "BSE", "NFO", "BFO"], time(8), time(15, 30), DAY)
    pin.source, pin.reason = "system", "pinned: market probe"
    monkeypatch.setattr(ec, "_CACHE", DEFAULTS + [MCX_SHUT, pin])
    assert ec._effective_gate_rows_for_date("NON-MCX", DAY)[0].close_time == time(15, 45)
    assert offs.resolved_close_utc("NFO", DAY) == datetime(2027, 1, 5, 10, 0, tzinfo=timezone.utc)
    assert dtu.close_time_for_exchange("NSE", DAY) == (15, 30)
    assert fo.contract_close_hm("NFO", DAY, INDEX_OPT) == (15, 30)
    assert fo.contract_ceased("NFO", INDEX_OPT, at(15, 40)) is True


def test_a_shut_mcx_is_not_opened_by_the_stock_row(world):
    assert ec.is_any_segment_open(["NSE", "MCX"]) is False
    assert ec.is_any_segment_open(["NSE", "NFO"]) is True


def test_agent_action_gate_reads_the_contract(world):
    context = {"segment_flags": agent_engine._build_context(world.now)}
    for symbol, allowed in ((STOCK_OPT, True), (INDEX_OPT, False)):
        got, _ = actions._exchange_gate_passes(
            "place_order", {"exchange": "NFO", "tradingsymbol": symbol}, context)
        assert got is allowed


def test_paper_dte_uses_the_contract_close(world):
    ref = at(15, 30)
    assert actions_paper._ap_dte(DAY, "NFO", ref, INDEX_OPT) == 0
    assert actions_paper._ap_dte(DAY, "NFO", ref, STOCK_OPT) > 0


@pytest.mark.parametrize("rows, pending", [
    ((0, None), False),
    ((2, None), True),
    ((2, datetime(2027, 1, 5, 10, 15, tzinfo=timezone.utc)), True),   # 15:45 cash pass
    ((2, datetime(2027, 1, 5, 10, 30, tzinfo=timezone.utc)), False),  # 16:00 F&O pass
])
def test_fo_final_write_is_pending_until_the_fo_settled_time(world, monkeypatch, rows, pending):
    session = SimpleNamespace(execute=AsyncMock(return_value=SimpleNamespace(one=lambda: rows)))

    class _Ctx:
        async def __aenter__(self):
            return session

        async def __aexit__(self, *a):
            return False

    monkeypatch.setattr(guard, "async_session", lambda: _Ctx())
    assert asyncio.run(guard.fo_final_pending(DAY)) is pending


@pytest.mark.parametrize("exchange, pending, skipped", [
    ("nfo", True, False), ("nfo", False, True), ("nse", True, True)])
def test_replay_skip_for_fo_needs_the_fo_final_row(world, monkeypatch, exchange, pending, skipped):
    monkeypatch.setattr(market_lifecycle.market_lifecycle, "is_replay_close", lambda e: True)
    monkeypatch.setattr(guard, "settled_gates", AsyncMock(return_value={"NON-MCX"}))
    monkeypatch.setattr(guard, "fo_final_pending", AsyncMock(return_value=pending))
    assert asyncio.run(handlers._replay_redundant(exchange, "close_settled")) is skipped
