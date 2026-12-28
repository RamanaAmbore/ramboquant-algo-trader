"""conn_service counts equity F&O open until 15:45 with no date row (#140)."""
import asyncio
from datetime import date, datetime

from backend.brokers import broker_apis
from backend.brokers.service import calendar_gate, schedule_gate
from backend.shared.helpers import date_time_utils as dtu

DAY = date(2027, 1, 5)


def test_conn_gate_counts_nfo_open_at_1540(monkeypatch):
    async def _none(*a):
        return []

    monkeypatch.setattr(schedule_gate, "_read_dated_rows", _none)
    monkeypatch.setattr(broker_apis, "_read_market_holidays_async", _none)
    monkeypatch.setattr(broker_apis, "_read_special_sessions_async", _none)
    monkeypatch.setattr(calendar_gate, "_conn_extra_trading_days", _none)
    monkeypatch.setattr(dtu, "is_trading_day", lambda d, h, **kw: True)
    monkeypatch.setattr(dtu, "_parse_extra_trading_days", lambda: set())
    nfo = calendar_gate._segments_config()["derivatives"]
    at = lambda h, m: datetime(2027, 1, 5, h, m, tzinfo=dtu.INDIAN_TIMEZONE)
    schedule_gate.reset()
    assert asyncio.run(calendar_gate._segment_open_now(nfo, at(15, 40))) is True
    assert asyncio.run(calendar_gate._segment_open_now(nfo, at(15, 46))) is False
    schedule_gate.reset()
