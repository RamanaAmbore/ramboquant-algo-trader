"""#144 — the settings page's JSON bodies through real Litestar routing and decoding.

The bodies are the ones frontend/e2e/exchange_schedule_form.spec.js asserts the
page sends. Only the database, the clock refresh and the capability check are faked.
"""
from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import date, datetime, time
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from zoneinfo import ZoneInfo

import pytest
from litestar.testing import create_test_client

from backend.api import rbac
from backend.api.helpers import exchange_clock
from backend.api.routes import exchange_schedule as route

URL = "/api/admin/exchange-schedule"

ADD_OVERRIDE = {
    "gate": "NON-MCX", "exchanges": ["NSE", "BSE", "NFO", "BFO"], "date": "2099-03-10",
    "weekdays": None, "session_name": "closed", "is_open": False, "open_time": None,
    "close_time": None, "snapshot_time": None, "snapshot_reset_time": None, "reason": None,
}
EDIT_DEFAULT = {
    "gate": "NON-MCX", "exchanges": ["NSE", "BSE", "NFO", "BFO", "CDS"], "date": None,
    "weekdays": [0, 1, 2, 3, 4], "session_name": "regular", "is_open": True,
    "open_time": "08:00:00", "close_time": "15:45:00", "snapshot_time": None,
    "snapshot_reset_time": "08:00:00", "reason": None,
}


def _default_row():
    return SimpleNamespace(
        id=1, gate="NON-MCX", exchanges=["NSE", "BSE", "NFO", "BFO", "CDS"], date=None,
        weekdays=[0, 1, 2, 3, 4], session_name="regular", is_open=True, open_time=time(8, 0),
        close_time=time(15, 30), snapshot_time=None, snapshot_reset_time=time(8, 0),
        reason=None, source="system")


class _Session:
    def __init__(self):
        self.row, self.added = _default_row(), []

    async def get(self, *_a):
        return self.row

    async def execute(self, *_a):  # the precedence read: no other row that day
        result = SimpleNamespace(all=lambda: [])
        return SimpleNamespace(scalars=lambda: result)

    @asynccontextmanager
    async def begin(self):
        yield

    def add(self, row):
        self.added.append(row)

    async def refresh(self, row):
        row.id = row.id or 9

    async def commit(self):
        pass


@pytest.fixture
def api():
    session = _Session()

    @asynccontextmanager
    async def _ctx():
        yield session

    with patch.object(route, "async_session", _ctx), \
         patch.object(route, "_invalidate_clock_cache", AsyncMock()), \
         patch.object(rbac, "require_capability", AsyncMock()), \
         create_test_client([route.ExchangeScheduleController]) as client:
        yield client, session


def test_add_override_body_creates_a_row(api):
    client, session = api
    res = client.post(URL, json=ADD_OVERRIDE)
    assert res.status_code == 201, res.text
    (row,) = session.added
    assert (row.gate, row.date, row.weekdays, row.is_open) == (
        "NON-MCX", date(2099, 3, 10), None, False)


def test_edit_body_replaces_by_id_and_keeps_weekdays(api):
    client, session = api
    res = client.put(f"{URL}/1", json=EDIT_DEFAULT)
    assert res.status_code == 200, res.text
    assert session.row.close_time == time(15, 45)
    assert session.row.weekdays == [0, 1, 2, 3, 4]


def test_put_without_an_id_is_not_a_route(api):
    client, session = api
    res = client.put(URL, json=ADD_OVERRIDE)
    assert res.status_code == 405
    assert session.added == []


def test_times_need_seconds(api):
    client, session = api
    res = client.put(f"{URL}/1", json={**EDIT_DEFAULT, "close_time": "15:45"})
    assert res.status_code == 400
    assert session.row.close_time == time(15, 30)


def test_add_override_body_closes_nse_that_day():
    noon = datetime(2099, 3, 10, 12, 0, tzinfo=ZoneInfo("Asia/Kolkata"))  # a Tuesday
    override = SimpleNamespace(**{**ADD_OVERRIDE, "date": noon.date()})
    with patch.object(exchange_clock, "_now_ist", return_value=noon):
        with patch.object(exchange_clock, "_CACHE", [_default_row()]):
            assert exchange_clock.is_exchange_open("NSE") is True
        with patch.object(exchange_clock, "_CACHE", [_default_row(), override]):
            assert exchange_clock.is_exchange_open("NSE") is False
