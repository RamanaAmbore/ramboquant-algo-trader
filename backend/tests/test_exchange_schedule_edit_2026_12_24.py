"""GAP-43 (PUT/DELETE 500), GAP-55 (keep source='system'), GAP-25 (past close_time edit)."""
from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import datetime, time, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from litestar.exceptions import HTTPException
from sqlalchemy.exc import InvalidRequestError

from backend.api.routes import exchange_schedule as route
from backend.api.routes.exchange_schedule import ExchangeScheduleController as Ctl, ExchangeScheduleWrite
from backend.api.routes.exchange_schedule_guards import check_edit_vs_clock, resolved_source
from backend.shared.helpers.date_time_utils import timestamp_indian

pytestmark = pytest.mark.asyncio


def _row(d=None, source="system", close=time(23, 30)):
    return SimpleNamespace(
        id=1, gate="MCX", exchanges=["MCX"], date=d, weekdays=None if d else [0, 1],
        session_name="regular", is_open=True, open_time=time(9, 0), close_time=close,
        snapshot_time=None, snapshot_reset_time=None, reason=None, source=source)


class _TxnSession:
    """Models SQLAlchemy 2.x: `get` autobegins, so a later `begin()` raises."""
    def __init__(self, row):
        self.row, self.in_txn, self.committed = row, False, 0
        self.delete = AsyncMock()
        self.refresh = AsyncMock()
        self.add = MagicMock()

    async def get(self, *_a):
        self.in_txn = True
        return self.row

    def begin(self):
        if self.in_txn:
            raise InvalidRequestError("A transaction is already begun on this Session.")
        raise AssertionError("handler must not open its own transaction after get()")

    async def commit(self):
        self.committed += 1


def _patch(s):
    @asynccontextmanager
    async def _ctx():
        yield s
    return patch.object(route, "async_session", _ctx), patch.object(route, "_invalidate_clock_cache", AsyncMock())


async def test_put_does_not_nest_a_transaction_and_commits():
    s = _TxnSession(_row())
    a, b = _patch(s)
    with a, b:
        await Ctl.update_schedule.fn(None, 1, ExchangeScheduleWrite(gate="mcx", exchanges=["mcx"], close_time=time(23, 55)))
    assert s.committed == 1


async def test_delete_does_not_nest_a_transaction_and_commits():
    s = _TxnSession(_row(d=timestamp_indian().date() + timedelta(days=2)))
    a, b = _patch(s)
    with a, b:
        await Ctl.delete_schedule.fn(None, 1)
    s.delete.assert_awaited_once()
    assert s.committed == 1


def test_source_kept_system_when_close_time_unchanged():
    old = _row(source="system", close=time(23, 30))
    assert resolved_source(old, ExchangeScheduleWrite(gate="MCX", exchanges=["MCX"], close_time=time(23, 30))) == "system"


def test_source_handed_to_operator_when_close_time_changes():
    old = _row(source="system", close=time(23, 30))
    assert resolved_source(old, ExchangeScheduleWrite(gate="MCX", exchanges=["MCX"], close_time=time(23, 55))) == "operator"


def test_source_of_non_system_row_follows_payload():
    old = _row(source="seed")
    assert resolved_source(old, ExchangeScheduleWrite(gate="MCX", exchanges=["MCX"], close_time=old.close_time)) == "operator"


async def test_put_keeps_system_source_end_to_end():
    row = _row(source="system", close=time(23, 30))
    s = _TxnSession(row)
    a, b = _patch(s)
    with a, b:
        await Ctl.update_schedule.fn(None, 1, ExchangeScheduleWrite(gate="mcx", exchanges=["mcx"], close_time=time(23, 30), reason="note"))
    assert row.source == "system" and row.reason == "note"


NOW = datetime(2026, 12, 24, 12, 0)


def _w(**kw):
    return ExchangeScheduleWrite(gate="MCX", exchanges=["MCX"], **kw)


def test_today_close_moved_to_the_past_is_refused():
    with pytest.raises(HTTPException) as e:
        check_edit_vs_clock(_row(d=NOW.date(), close=time(23, 30)), _w(date=NOW.date(), close_time=time(11, 55)), NOW)
    assert e.value.status_code == 409 and "close_time" in e.value.detail


def test_today_snapshot_time_in_the_past_is_refused_on_create():
    with pytest.raises(HTTPException):
        check_edit_vs_clock(None, _w(date=NOW.date(), snapshot_time=time(8, 0)), NOW)


def test_unchanged_past_value_and_future_value_are_allowed():
    old = _row(d=NOW.date(), close=time(11, 0))
    check_edit_vs_clock(old, _w(date=NOW.date(), close_time=time(11, 0)), NOW)
    check_edit_vs_clock(old, _w(date=NOW.date(), close_time=time(23, 55)), NOW)


def test_other_dates_and_default_rows_are_not_restricted():
    check_edit_vs_clock(None, _w(date=NOW.date() + timedelta(days=1), close_time=time(1, 0)), NOW)
    check_edit_vs_clock(None, _w(close_time=time(1, 0)), NOW)


async def test_put_route_refuses_past_close_for_today():
    today = timestamp_indian().date()
    s = _TxnSession(_row(d=today, close=time(23, 59)))
    a, b = _patch(s)
    with a, b, patch.object(route, "timestamp_indian", return_value=datetime.combine(today, time(12, 0))):
        with pytest.raises(HTTPException) as e:
            await Ctl.update_schedule.fn(None, 1, _w(date=today, close_time=time(5, 0)))
    assert e.value.status_code == 409 and s.committed == 0
