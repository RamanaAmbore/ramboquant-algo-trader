"""conn_service follows exchange_schedule date rows (#142 S2c)."""
from __future__ import annotations

from datetime import date, datetime, time
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from zoneinfo import ZoneInfo

import pytest

from backend.brokers.service import calendar_gate as cg
from backend.brokers.service import schedule_gate as sg

_IST = ZoneInfo("Asia/Kolkata")
SEGMENTS = {
    "equity": {"holiday_exchange": "NSE", "hours_start": "09:15", "hours_end": "15:30",
               "exchanges": ["NSE", "BSE", "NFO", "BFO", "CDS", "BCD"]},
    "commodity": {"holiday_exchange": "MCX", "hours_start": "09:00", "hours_end": "23:30",
                  "exchanges": ["MCX", "NCO"], "evening_open_on_holidays": True},
}
NON_MCX = ["NSE", "BSE", "NFO", "BFO", "CDS", "BCD"]
TUE = date(2026, 10, 20)
SAT = date(2026, 10, 17)


def row(gate, exchanges, day, start=None, end=None, is_open=True, source="operator", reason=None):
    return {"gate": gate, "exchanges": exchanges, "date": day, "is_open": is_open,
            "open_time": start, "close_time": end, "source": source, "reason": reason,
            "weekdays": None}


def closed(gate, exchanges, day=TUE):
    return row(gate, exchanges, day, is_open=False)


@pytest.fixture(autouse=True)
def _reset():
    def _clear():
        cg._mcx_gate_bounds_cache = None
        sg.reset()

    _clear()
    with patch.object(cg, "_segments_config", return_value=SEGMENTS):
        yield
    _clear()


@pytest.fixture
def world(monkeypatch):
    """Mutable DB: ``rows`` (dated schedule rows), ``down``, ``now``, ``clock``."""
    w = SimpleNamespace(rows=[], down=False, now=datetime(2026, 10, 20, 12, tzinfo=_IST),
                        clock=1000.0, holidays=set(), extra=set(), special={})

    async def _dated(day):
        if w.down:
            raise RuntimeError("db down")
        return [r for r in w.rows if r["date"] == day]

    async def _mcx(gate, day):
        dflt = dict(row("MCX", ["MCX"], None, time(8), time(23, 30)))
        return [r for r in await _dated(day) if r["gate"] == gate] + [dflt]

    monkeypatch.setattr(sg, "_read_dated_rows", _dated)
    monkeypatch.setattr(sg._clock, "monotonic", lambda: w.clock)
    monkeypatch.setattr("backend.brokers.broker_apis._read_exchange_schedule_rows_async", _mcx)
    monkeypatch.setattr("backend.brokers.broker_apis._read_market_holidays_async",
                        AsyncMock(side_effect=lambda ex: set(w.holidays)))
    monkeypatch.setattr("backend.brokers.broker_apis._read_special_sessions_async",
                        AsyncMock(side_effect=lambda ex, d: list(w.special.get(ex, []))))
    monkeypatch.setattr(cg, "_conn_extra_trading_days", AsyncMock(side_effect=lambda: set(w.extra)))
    monkeypatch.setattr("backend.shared.helpers.date_time_utils.timestamp_indian", lambda: w.now)
    return w


def at(w, h, m=0, day=TUE):
    w.now = datetime(day.year, day.month, day.day, h, m, tzinfo=_IST)


ALL_CLOSED = [closed("NON-MCX", NON_MCX), closed("MCX", ["MCX", "NCO"])]


# -- connect decision ------------------------------------------------------

async def test_closed_rows_for_all_gates_close_the_day(world):
    world.rows = ALL_CLOSED
    world.extra = {TUE}
    assert await cg.conn_calendar_verdict(TUE) == cg.CAL_CLOSED


async def test_mcx_closed_row_does_not_close_equity(world):
    world.rows = [closed("MCX", ["MCX", "NCO"])]
    assert await cg.conn_calendar_verdict(TUE) == cg.CAL_OPEN


async def test_open_row_on_weekend_connects(world):
    world.rows = [row("NON-MCX", ["NSE", "BSE"], SAT, time(18), time(19))]
    assert await cg.conn_calendar_verdict(SAT) == cg.CAL_OPEN


# -- health suppression ----------------------------------------------------

async def test_muhurat_row_beats_weekend(world):
    world.rows = [row("NON-MCX", ["NSE"], SAT, time(18), time(19))]
    at(world, 18, 30, SAT)
    assert await cg.any_segment_open_now() is True
    at(world, 19, 0, SAT)
    assert await cg.any_segment_open_now() is False


async def test_all_closed_rows_suppress_health_check(world):
    world.rows = ALL_CLOSED
    assert await cg.any_segment_open_now() is False


async def test_row_cannot_open_before_trading_open(world):
    world.rows = [row("NON-MCX", NON_MCX, TUE, time(8), time(10)), closed("MCX", ["MCX", "NCO"])]
    at(world, 8, 30)
    assert await cg.any_segment_open_now() is False
    at(world, 9, 30)
    assert await cg.any_segment_open_now() is True


async def test_pin_row_is_not_an_override(world):
    world.rows = [row("NON-MCX", NON_MCX, SAT, time(8), time(15, 30),
                      source="system", reason="pinned: x")]
    at(world, 11, 0, SAT)
    assert await cg.any_segment_open_now() is False


async def test_extra_trading_day_opens_health_check(world):
    world.extra = {SAT}
    at(world, 11, 0, SAT)
    assert await cg.any_segment_open_now() is True


async def test_zero_width_special_session_beats_extra_day(world):
    world.extra = {SAT}
    world.special = {"NSE": [{"date": SAT, "start": time(0), "end": time(0)}],
                     "MCX": [{"date": SAT, "start": time(0), "end": time(0)}]}
    at(world, 11, 0, SAT)
    assert await cg.any_segment_open_now() is False


# -- freshness and fail-safe -----------------------------------------------

async def test_same_day_edit_arrives_after_ttl(world):
    assert await cg.any_segment_open_now() is True
    world.rows = ALL_CLOSED
    world.clock += sg.TTL_S - 1
    assert await cg.any_segment_open_now() is True
    world.clock += 2
    assert await cg.any_segment_open_now() is False


async def test_failed_read_keeps_last_rows(world):
    world.rows = [row("MCX", ["MCX"], TUE, time(8), time(23, 55))]
    at(world, 23, 50)
    assert await cg.ticker_quiet_window_now() is False
    world.down = True
    world.clock += sg.TTL_S + 1
    assert await cg.ticker_quiet_window_now() is False


async def test_cold_failed_read_is_the_default_and_is_retried(world):
    world.down = True
    world.rows = ALL_CLOSED
    assert await cg.ticker_quiet_window_now() is False
    assert await cg.any_segment_open_now() is True
    assert await cg.conn_calendar_verdict(TUE) == cg.CAL_OPEN
    assert cg._mcx_gate_bounds_cache is None and sg._snapshot is None
    world.down = False
    assert await cg.any_segment_open_now() is False


# -- quiet window ----------------------------------------------------------

@pytest.mark.parametrize("rows,h,m,quiet", [
    # MCX opens late or closes early while NSE trades: ticker stays
    ([row("MCX", ["MCX"], TUE, time(17), time(23, 30))], 10, 0, False),
    ([row("MCX", ["MCX"], TUE, time(8), time(14))], 16, 0, False),
    ([row("MCX", ["MCX"], TUE, time(8), time(14))], 17, 1, True),
    # ... unless NSE is closed by a row too
    ([row("MCX", ["MCX"], TUE, time(17), time(23, 30)), closed("NON-MCX", NON_MCX)], 10, 0, True),
    # closed rows never narrow connectivity, with or without times
    (ALL_CLOSED, 12, 0, False),
    ([row("MCX", ["MCX"], TUE, time(17), time(18), is_open=False)], 12, 0, False),
    # several MCX rows: earliest open, latest close
    ([row("MCX", ["MCX"], TUE, time(8), time(12)),
      row("MCX", ["MCX"], TUE, time(17), time(23, 30))], 20, 0, False),
    # a date row that opens NSE keeps the currency hours under a narrowed MCX
    ([row("MCX", ["MCX"], TUE, time(8), time(14)),
      row("NON-MCX", ["NSE"], TUE, time(9, 15), time(12))], 16, 0, False),
    # another gate's row widens the window
    ([row("NON-MCX", ["NSE"], TUE, time(7), time(8))], 7, 30, False),
    # a close in the last minute must not wrap into "always quiet"
    ([row("MCX", ["MCX"], TUE, time(8), time(23, 59))], 12, 0, False),
])
async def test_quiet_window(world, rows, h, m, quiet):
    world.rows = rows
    at(world, h, m)
    assert await cg.ticker_quiet_window_now() is quiet


async def test_ticker_dropped_by_an_edit_reconnects_when_window_ends(world, monkeypatch):
    """Live ticker, same-day edit makes it quiet, then watchdog Phase 1 connects
    again at the new open (the 08:00 restart has already run today)."""
    import asyncio
    from unittest.mock import MagicMock
    from backend.brokers.service import app as svc_app

    ticker = MagicMock()
    # A bare MagicMock here is truthy and the watchdog would SIGTERM pytest.
    ticker.is_reactor_dead.return_value = False
    live = {"started": True}
    ticker.status.side_effect = lambda: dict(live)
    ticker.disconnect_keep_reactor.side_effect = lambda: live.update(started=False)
    monkeypatch.setattr("backend.brokers.kite_ticker.get_ticker", lambda: ticker)
    monkeypatch.setattr(cg, "record_daily_verdict_if_needed", AsyncMock())
    monkeypatch.setattr(cg, "_persist_verdict_row", AsyncMock())
    connect = MagicMock(return_value=True)
    monkeypatch.setattr(svc_app, "_try_start_ticker", connect)

    async def one_watchdog_tick():
        ticks = iter([None])

        async def _sleep(_s):
            if next(ticks, "stop") == "stop":
                raise asyncio.CancelledError

        with patch("asyncio.sleep", _sleep):
            try:
                await svc_app._ticker_watchdog()
            except asyncio.CancelledError:
                pass

    at(world, 10)
    assert await cg.ticker_quiet_window_now() is False
    world.rows = [row("MCX", ["MCX"], TUE, time(17), time(23, 30)), closed("NON-MCX", NON_MCX)]
    world.clock += sg.TTL_S + 1
    assert await cg.ticker_quiet_window_now() is True
    svc_app._disconnect_ticker_for_quiet_window()
    assert live["started"] is False
    await one_watchdog_tick()
    connect.assert_not_called()

    at(world, 17, 0)
    await one_watchdog_tick()
    connect.assert_called_once()


# -- parity with the API resolver ------------------------------------------

_ROWS = [
    [],
    ALL_CLOSED,
    [closed("NON-MCX", ["NSE", "CDS"])],
    [row("NON-MCX", ["NSE", "BSE"], TUE, time(8), time(10))],
    [row("NON-MCX", ["NSE"], TUE, time(18), time(19), is_open=False)],
    [row("CURRENCY", ["CDS"], TUE, time(9), time(12))],
    [row("MCX", ["MCX"], TUE, time(17), time(23, 30))],
    [row("MCX", ["MCX"], TUE)],
    [row("NON-MCX", NON_MCX, TUE, time(8), time(15), source="system", reason="pinned: x")],
]


@pytest.mark.parametrize("rows", _ROWS)
@pytest.mark.parametrize("exchange", ["NSE", "NFO", "CDS", "BCD", "MCX", "NCO"])
def test_override_parity_with_api_resolver(rows, exchange, monkeypatch):
    from backend.api.helpers import exchange_clock, market_status_resolver as msr
    monkeypatch.setattr(exchange_clock, "_CACHE", [SimpleNamespace(**r) for r in rows])
    hit = msr.override(TUE, exchange, time(9, 15))
    expected = None if hit is None else list(hit.windows)
    assert sg.override_windows(rows, exchange, time(9, 15)) == expected
