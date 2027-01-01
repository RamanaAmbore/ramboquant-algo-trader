"""#145: scheduled work must not mistime currency (CDS/BCD) and late exchanges."""
from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import date, datetime, timezone
from unittest.mock import AsyncMock, patch
from zoneinfo import ZoneInfo

import pytest

from backend.api.algo import snapshot_replay_guard as guard
from backend.api.background_tasks import holiday_calendar as hc
from backend.api.background_tasks import post_market as pm
from backend.tests.test_strategy_snapshot_gap13_2026_12_24 import _run, _session

IST = ZoneInfo("Asia/Kolkata")
DAY = date(2026, 12, 23)


def test_calendar_refresh_includes_the_currency_feed():
    assert hc._exchanges_to_refresh().count("CDS") == 1


def _rows(count, last):
    class _S:
        async def execute(self, *a, **k):
            class _R:
                def one(self):
                    return count, last

                def all(self):
                    return [("NSE",), ("CDS",)]
            return _R()

    @asynccontextmanager
    async def _sess():
        yield _S()
    return _sess


@pytest.mark.asyncio
@pytest.mark.parametrize("captured, final", [
    (datetime(2026, 12, 23, 10, 15, tzinfo=timezone.utc), False),   # 15:45 IST, mid-session
    (datetime(2026, 12, 23, 11, 45, tzinfo=timezone.utc), True),    # 17:15 IST
])
async def test_cds_replay_is_redundant_only_after_the_currency_close(captured, final):
    with patch.object(guard, "async_session", _rows(2, captured)), \
            patch.object(guard, "close_time_for_exchange", return_value=(17, 0)):
        gates = await guard.settled_gates(DAY)
    assert "NON-MCX" in gates
    assert (guard.gate_of_exchange("cds") in gates) is final


@pytest.mark.asyncio
async def test_strategy_with_an_open_exchange_is_left_for_a_later_poll():
    s, inserts = _session()
    with patch.object(pm, "_strategy_snapshot_mid_session",
                      AsyncMock(side_effect=lambda _s, sid: sid == 2)):
        state, _ = await _run(s, lots=3, mtm=12.5)
    assert len(inserts) == 1
    assert "strategy_done" not in state


@pytest.mark.asyncio
@pytest.mark.parametrize("exchange, mid", [("MCX", True), ("CDS", True), ("NFO", False)])
async def test_mid_session_follows_each_lots_exchange(exchange, mid):
    class _S:
        async def execute(self, *a, **k):
            class _R:
                def all(self):
                    return [(exchange,)]
            return _R()
    # 16:00: currency and commodity still trade, F&O has closed
    with patch("backend.api.helpers.segment_cfg.snapshot_mid_session",
               lambda e, o, now=None: e in ("MCX", "CDS")):
        assert await pm._strategy_snapshot_mid_session(_S(), 7) is mid


@pytest.fixture
def schedule(monkeypatch):
    """Default rows of the exchange schedule, clock at 16:00 on a Wednesday."""
    from types import SimpleNamespace
    from datetime import time
    from backend.api.helpers import exchange_clock as ec
    rows = [SimpleNamespace(
        gate=gate, exchanges=exchanges, date=None, weekdays=[0, 1, 2, 3, 4], is_open=True,
        session_name="regular", open_time=time(8, 0), close_time=close,
        snapshot_time=None, source="system")
        for gate, exchanges, close in (("NON-MCX", ["NSE", "NFO"], time(15, 30)),
                                       ("CURRENCY", ["CDS"], time(17, 0)),
                                       ("MCX", ["MCX", "NCO"], time(23, 30)))]
    now = datetime(2026, 12, 23, 16, 0, tzinfo=IST)
    monkeypatch.setattr(ec, "_CACHE", rows)
    monkeypatch.setattr(ec, "_now_ist", lambda: now)
    return now


@pytest.mark.parametrize("exchange", ["CDS", "BCD", "MCX", "NCO"])
def test_a_restart_after_1545_still_reads_late_exchanges_as_mid_session(schedule, exchange):
    from backend.api.helpers.segment_cfg import snapshot_mid_session
    assert snapshot_mid_session(exchange, True, schedule) is True
    assert snapshot_mid_session("NSE", True, schedule) is False
