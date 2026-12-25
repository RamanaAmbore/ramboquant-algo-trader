"""GAP-25 (#25 Sprint 5): shortening a default row's close/snapshot time below
the current clock takes effect from the next session (today is pinned)."""
from __future__ import annotations

from datetime import datetime, time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.api.routes import exchange_schedule as route
from backend.api.routes.exchange_schedule import ExchangeScheduleController as Ctl, ExchangeScheduleWrite
from backend.api.routes.exchange_schedule_guards import needs_today_pin, today_pin_fields
from backend.tests.test_exchange_schedule_edit_2026_12_24 import _TxnSession, _patch, _row

NOW = datetime(2026, 12, 24, 20, 0)  # Thursday, weekday 3


def _w(**kw):
    return ExchangeScheduleWrite(gate="MCX", exchanges=["MCX"], **kw)


def _default(close=time(23, 30), weekdays=None):
    r = _row(close=close)
    r.weekdays = weekdays
    return r


def test_shortened_below_now_needs_pin():
    assert needs_today_pin(_default(), _w(close_time=time(17, 0)), NOW)


def test_no_pin_when_not_shortened_or_still_in_future_or_dated():
    assert not needs_today_pin(_default(), _w(close_time=time(23, 55)), NOW)   # extended
    assert not needs_today_pin(_default(), _w(close_time=time(22, 0)), NOW)    # shortened, still ahead
    assert not needs_today_pin(_default(), _w(close_time=time(17, 0), date=NOW.date()), NOW)
    assert not needs_today_pin(_row(d=NOW.date()), _w(close_time=time(17, 0)), NOW)
    assert not needs_today_pin(None, _w(close_time=time(17, 0)), NOW)


def test_no_pin_when_today_is_not_a_weekday_of_the_row():
    assert not needs_today_pin(_default(weekdays=[0, 1]), _w(close_time=time(17, 0)), NOW)


def test_snapshot_time_shortened_also_pins():
    old = _default()
    old.snapshot_time = time(23, 45)
    assert needs_today_pin(old, _w(snapshot_time=time(16, 0)), NOW)


def test_pin_fields_copy_old_values_for_today():
    f = today_pin_fields(_default(), NOW)
    assert f["date"] == NOW.date() and f["close_time"] == time(23, 30)
    assert f["weekdays"] is None and f["source"] == "system" and "next session" in f["reason"]


class _PinSession(_TxnSession):
    def __init__(self, row, dup):
        super().__init__(row)
        self.scalar = AsyncMock(return_value=dup)


@pytest.mark.asyncio
@pytest.mark.parametrize("dup, added", [(None, 1), (7, 0)])
async def test_put_pins_today_then_applies_edit(dup, added):
    row = _default()
    s = _PinSession(row, dup)
    a, b = _patch(s)
    with a, b, patch.object(route, "timestamp_indian", return_value=NOW):
        await Ctl.update_schedule.fn(None, 1, _w(close_time=time(17, 0)))
    assert s.add.call_count == added
    if added:
        assert s.add.call_args[0][0].close_time == time(23, 30)
        assert s.add.call_args[0][0].date == NOW.date()
    assert row.close_time == time(17, 0)  # next sessions use the shortened time
    assert s.committed == 1
