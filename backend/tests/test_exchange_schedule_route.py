"""Tests for the exchange-schedule admin controller
(`backend/api/routes/exchange_schedule.py`).

Covers the DTO derivation (editable/deletable flags) and the guard rules of
the handlers (404 on a missing row, 409 on default rows / past overrides,
cache invalidation, upper-casing on create) using a fake async session —
the DB layer is not a broker, so a fake session is fine here.
"""

from contextlib import asynccontextmanager
from datetime import date, time, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from litestar.exceptions import HTTPException

from backend.api.routes import exchange_schedule as route
from backend.api.routes.exchange_schedule import (
    ExchangeScheduleController as Ctl,
    ExchangeScheduleWrite,
)
from backend.shared.helpers.date_time_utils import timestamp_indian


def _row(id=1, d=None, gate="NSE", session_name="regular"):
    return SimpleNamespace(
        id=id, gate=gate, exchanges=["NSE", "BSE"], date=d, weekdays=[0, 1] if d is None else None,
        session_name=session_name, is_open=True, open_time=time(9, 15),
        close_time=time(15, 30), snapshot_time=None, snapshot_reset_time=None,
        reason=None, source="seed",
    )


def _today():
    return timestamp_indian().date()


class _Txn:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False


def _patch_session(session):
    @asynccontextmanager
    async def _ctx():
        yield session
    return patch.object(route, "async_session", _ctx)


def _session(row=None, rows=None):
    s = MagicMock()
    s.get = AsyncMock(return_value=row)
    s.delete = AsyncMock()
    s.refresh = AsyncMock()
    s.add = MagicMock()
    s.begin = MagicMock(return_value=_Txn())
    s.commit = AsyncMock()
    res = MagicMock()
    res.scalars.return_value.all.return_value = rows or []
    s.execute = AsyncMock(return_value=res)
    return s


def test_dto_default_row_is_editable_not_deletable():
    dto = route._to_dto(_row(d=None))
    assert dto.editable is True and dto.deletable is False, (dto.editable, dto.deletable)
    assert dto.weekdays == [0, 1]


def test_dto_future_override_is_editable_and_deletable():
    dto = route._to_dto(_row(d=_today() + timedelta(days=3)))
    assert dto.editable and dto.deletable


def test_dto_past_override_is_frozen():
    dto = route._to_dto(_row(d=_today() - timedelta(days=1)))
    assert not dto.editable and not dto.deletable


@pytest.mark.asyncio
async def test_list_schedules_returns_dtos():
    rows = [_row(1), _row(2, gate="MCX")]
    with _patch_session(_session(rows=rows)):
        out = await Ctl.list_schedules.fn(None)
    assert [o.id for o in out] == [1, 2], f"got {[o.id for o in out]}"
    assert out[1].gate == "MCX"


@pytest.mark.asyncio
async def test_get_schedule_404_when_missing():
    with _patch_session(_session(row=None)):
        with pytest.raises(HTTPException) as ei:
            await Ctl.get_schedule.fn(None, 99)
    assert ei.value.status_code == 404


@pytest.mark.asyncio
async def test_get_schedule_returns_row():
    with _patch_session(_session(row=_row(7))):
        dto = await Ctl.get_schedule.fn(None, 7)
    assert dto.id == 7


@pytest.mark.asyncio
async def test_delete_blocks_default_row():
    with _patch_session(_session(row=_row(d=None))):
        with pytest.raises(HTTPException) as ei:
            await Ctl.delete_schedule.fn(None, 1)
    assert ei.value.status_code == 409 and "default" in ei.value.detail


@pytest.mark.asyncio
async def test_delete_blocks_past_override():
    with _patch_session(_session(row=_row(d=_today() - timedelta(days=2)))):
        with pytest.raises(HTTPException) as ei:
            await Ctl.delete_schedule.fn(None, 1)
    assert ei.value.status_code == 409 and "past" in ei.value.detail


@pytest.mark.asyncio
async def test_delete_missing_row_404():
    with _patch_session(_session(row=None)):
        with pytest.raises(HTTPException) as ei:
            await Ctl.delete_schedule.fn(None, 1)
    assert ei.value.status_code == 404


@pytest.mark.asyncio
async def test_delete_future_override_deletes_and_invalidates_cache():
    row = _row(d=_today() + timedelta(days=5))
    s = _session(row=row)
    with _patch_session(s), patch.object(route, "_invalidate_clock_cache", AsyncMock()) as inv:
        await Ctl.delete_schedule.fn(None, 1)
    s.delete.assert_awaited_once_with(row)
    inv.assert_awaited_once()


@pytest.mark.asyncio
async def test_update_blocks_past_override():
    payload = ExchangeScheduleWrite(gate="NSE", exchanges=["NSE"])
    with _patch_session(_session(row=_row(d=_today() - timedelta(days=1)))):
        with pytest.raises(HTTPException) as ei:
            await Ctl.update_schedule.fn(None, 1, payload)
    assert ei.value.status_code == 409


@pytest.mark.asyncio
async def test_update_missing_row_404():
    payload = ExchangeScheduleWrite(gate="NSE", exchanges=["NSE"])
    with _patch_session(_session(row=None)):
        with pytest.raises(HTTPException) as ei:
            await Ctl.update_schedule.fn(None, 1, payload)
    assert ei.value.status_code == 404


@pytest.mark.asyncio
async def test_update_replaces_fields_uppercased():
    row = _row(d=None)
    payload = ExchangeScheduleWrite(gate="mcx", exchanges=["mcx"], close_time=time(23, 30))
    with _patch_session(_session(row=row)), \
            patch.object(route, "_invalidate_clock_cache", AsyncMock()) as inv:
        dto = await Ctl.update_schedule.fn(None, 1, payload)
    assert row.gate == "MCX" and row.exchanges == ["MCX"], (row.gate, row.exchanges)
    assert row.close_time == time(23, 30)
    assert dto.gate == "MCX"
    inv.assert_awaited_once()


@pytest.mark.asyncio
async def test_create_uppercases_adds_row_and_invalidates():
    s = _session()
    payload = ExchangeScheduleWrite(gate="nse", exchanges=["nse", "bse"],
                                    date=_today() + timedelta(days=1), is_open=False,
                                    session_name="closed", reason="holiday")
    with _patch_session(s), patch.object(route, "_invalidate_clock_cache", AsyncMock()) as inv:
        # _to_dto reads row.id; the fake refresh leaves it None, which is fine for the DTO
        # constructor only if id is an int, so assign one on add.
        s.add.side_effect = lambda r: setattr(r, "id", 11)
        dto = await Ctl.create_schedule.fn(None, payload)
    added = s.add.call_args[0][0]
    assert added.gate == "NSE" and added.exchanges == ["NSE", "BSE"]
    assert dto.id == 11 and dto.is_open is False and dto.deletable is True
    inv.assert_awaited_once()


@pytest.mark.asyncio
async def test_invalidate_clock_cache_resets_loaded_marker():
    from backend.api.helpers import exchange_clock
    exchange_clock._cache_loaded_at = 123.0
    await route._invalidate_clock_cache()
    assert exchange_clock._cache_loaded_at == 0.0
