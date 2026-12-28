"""#142 S2b: answers of the remaining readers with NO override, one table.

Written to run unchanged before and after the change: any line that differs at the
base commit is a deliberate difference of the slice.
"""
from __future__ import annotations

from datetime import date, datetime, time
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from zoneinfo import ZoneInfo

import pytest

from backend.api.helpers import exchange_clock as ec
from backend.api.helpers import exchange_clock_holidays as ech

IST = ZoneInfo("Asia/Kolkata")
WD, SAT, HOL, ZERO, DST = (date(2026, 12, 28), date(2027, 1, 2), date(2026, 12, 29),
                           date(2026, 12, 30), date(2026, 7, 6))


def _default(gate, exchanges, close):
    return SimpleNamespace(
        gate=gate, exchanges=exchanges, date=None, weekdays=[0, 1, 2, 3, 4], is_open=True,
        open_time=time(8, 0), close_time=close, snapshot_time=None, snapshot_reset_time=None,
        session_name="regular", source="system", reason=None)


ROWS = [_default("NON-MCX", ["NSE", "BSE", "NFO", "BFO", "CDS"], time(15, 30)),
        _default("MCX", ["MCX", "NCO"], time(23, 55))]
ZERO_ROW = {"date": ZERO, "start": time(0), "end": time(0)}

# day: (NSE, MCX, CDS open at 11:00, NSE/MCX close, NSE open, ticker verdict,
#       MCX window end, NSE alert, equity status open, simulator blocked, next NSE open)
EXPECTED = {
    "weekday": (WD, (True, True, True, (15, 30), (23, 55), time(8, 0), "open",
                     time(23, 55), (True, "09:15"), True, True, date(2026, 12, 30))),
    "weekend": (SAT, (False, False, False, (15, 30), (23, 55), time(8, 0), "closed",
                      time(23, 55), (False, "09:15"), False, False, date(2027, 1, 4))),
    "holiday, MCX evening": (HOL, (False, True, False, (15, 30), (23, 55), None, "open",
                                   time(23, 55), (False, "09:15"), False, False, date(2026, 12, 30))),
    "zero-width MCX row": (ZERO, (True, False, True, (15, 30), (23, 55), time(8, 0), "open",
                                  time(23, 55), (True, "09:15"), True, True, date(2026, 12, 31))),
    "US daylight saving": (DST, (True, True, True, (15, 30), (23, 30), time(8, 0), "open",
                                 time(23, 55), (True, "09:15"), True, True, date(2026, 7, 7))),
}


@pytest.mark.parametrize("name", list(EXPECTED))
async def test_no_override_answers(name, monkeypatch):
    from backend.api.algo import expiry_freeze
    from backend.api.algo.agent_fire_at import open_plan
    from backend.api.algo.grammar_tokens.action_send_market_status import _market_status_for_segment
    from backend.api.background_tasks import session_cycle
    from backend.api.persistence import holidays_store
    from backend.api.routes import simulator
    from backend.brokers import broker_apis as ba
    from backend.shared.helpers import date_time_utils as dtu, market_probe

    day, want = EXPECTED[name]
    now = datetime(day.year, day.month, day.day, 11, 0, tzinfo=IST)
    holidays = {HOL}
    specials = lambda e="NSE": [ZERO_ROW] if (e == "MCX" and day == ZERO) else []

    async def _load():
        ec._CACHE, ec._cache_loaded_at = list(ROWS), __import__("time").monotonic()

    monkeypatch.setattr(ec, "_CACHE", list(ROWS))
    monkeypatch.setattr(ec, "_cache_loaded_at", __import__("time").monotonic())
    monkeypatch.setattr(ec, "_force_refresh", _load)
    monkeypatch.setattr(ec, "_TODAY_NSE_OPEN", None if day == HOL else time(8, 0))
    monkeypatch.setattr(ech, "_HOLIDAYS", {"NSE": frozenset(holidays), "MCX_FULL": frozenset()})
    monkeypatch.setattr(ba, "fetch_holidays", lambda e="NSE": set(holidays))
    monkeypatch.setattr(ba, "fetch_special_sessions", specials)
    monkeypatch.setattr(ba, "fetch_special_sessions_async", AsyncMock(side_effect=specials))
    monkeypatch.setattr(ba, "_read_special_sessions_async", AsyncMock(side_effect=lambda e, d: specials(e)))
    monkeypatch.setattr(market_probe, "probe_market_active", lambda e: False)
    monkeypatch.setattr(dtu, "timestamp_indian", lambda: now)
    monkeypatch.setattr(holidays_store, "get_or_fetch_holidays", AsyncMock(return_value=set(holidays)))
    monkeypatch.setattr(expiry_freeze, "_has_special_session", AsyncMock(return_value=False), raising=False)
    dtu.clear_close_time_cache()
    result = SimpleNamespace(first=lambda: None)
    session = SimpleNamespace(execute=AsyncMock(return_value=result))

    class _Ctx:
        async def __aenter__(self):
            return session

        async def __aexit__(self, *a):
            return False

    from backend.api import database
    monkeypatch.setattr(database, "async_session", lambda: _Ctx())
    agent = SimpleNamespace(slug="market-open-nse", fire_at_time="09:15")
    with patch.object(ec, "_now_ist", return_value=now):
        got = (
            ec.is_exchange_open("NSE"), ec.is_exchange_open("MCX"), ec.is_any_segment_open(["CDS"]),
            dtu.close_time_for_exchange("NFO", day), dtu.close_time_for_exchange("MCX", day),
            ec.get_nse_open_time(), await session_cycle._ticker_calendar_verdict(day),
            session_cycle._ticker_window_end(day), open_plan(agent, now),
            (await _market_status_for_segment("equity", now))["open"],
            simulator._markets_currently_open(),
            (await expiry_freeze.next_market_open_ist(day, "NSE")).date(),
        )
    assert got == want
