"""GAP-70: PATCH market.extra_trading_days validates every CSV entry."""
from __future__ import annotations

from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from litestar.exceptions import HTTPException

from backend.api.routes import settings as route
from backend.api.routes.settings_key_validators import check_setting_value, validate_extra_trading_days


def test_valid_csv_is_normalised():
    assert validate_extra_trading_days(" 2026-11-08 , 2027-02-01 ") == "2026-11-08,2027-02-01"
    assert validate_extra_trading_days("") == ""


@pytest.mark.parametrize("raw", ["2026-13-01", "08/11/2026", "2026-11-08,oops", "2026-02-30"])
def test_malformed_entry_is_refused_and_named(raw):
    with pytest.raises(HTTPException) as e:
        validate_extra_trading_days(raw)
    assert e.value.status_code == 400 and "YYYY-MM-DD" in e.value.detail


def test_other_keys_pass_through():
    assert check_setting_value("market.other", "not a date") == "not a date"


def _patch_session(row):
    s = MagicMock()
    res = MagicMock()
    res.scalar_one_or_none.return_value = row
    s.execute = AsyncMock(return_value=res)
    s.commit = AsyncMock()
    s.refresh = AsyncMock()

    @asynccontextmanager
    async def _ctx():
        yield s
    return patch.object(route, "async_session", _ctx), s


@pytest.mark.asyncio
async def test_patch_route_rejects_typo_and_does_not_commit():
    row = SimpleNamespace(value="", value_type="string", schema=None)
    p, s = _patch_session(row)
    with p, pytest.raises(HTTPException) as e:
        await route.SettingsController.update.fn(None, "market.extra_trading_days", route.SettingPatch(value="2026-11-8x"))
    assert e.value.status_code == 400
    s.commit.assert_not_awaited()
    assert row.value == ""


@pytest.mark.asyncio
async def test_patch_route_saves_valid_csv():
    row = SimpleNamespace(key="market.extra_trading_days", value="", value_type="string",
                          schema=None)
    p, s = _patch_session(row)
    with p, patch.object(route, "apply_saved"), \
            patch.object(route, "_to_info", return_value="info"), \
            patch.object(route, "country_view", lambda infos, code: infos):
        out = await route.SettingsController.update.fn(None, "market.extra_trading_days", route.SettingPatch(value="2026-11-08"))
    assert out == "info" and row.value == "2026-11-08"
