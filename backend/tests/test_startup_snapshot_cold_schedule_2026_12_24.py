"""GAP-73 (#25 Sprint 3): the startup snapshot refuses to run on a cold schedule."""
from datetime import datetime
from unittest.mock import AsyncMock, patch
from zoneinfo import ZoneInfo

import pytest

from backend.api.background_tasks import session_cycle as sc
from backend.api.helpers import exchange_clock as ec

NOW = datetime(2026, 12, 23, 11, 0, tzinfo=ZoneInfo("Asia/Kolkata"))


@pytest.mark.asyncio
async def test_cold_schedule_skips_startup_snapshot():
    fire = AsyncMock()
    with patch.object(ec, "_CACHE", []), \
         patch.object(ec, "refresh", AsyncMock()), \
         patch.object(sc, "_snapshot_fire", fire):
        await sc._ds_startup_snapshot(NOW)
    fire.assert_not_awaited()


@pytest.mark.asyncio
async def test_warm_after_one_reload_proceeds_to_normal_checks():
    from backend.api.background_tasks import startup_snapshot_guard as g
    holder = {}

    async def _warm():
        ec._CACHE = holder["rows"]
    holder["rows"] = [object()]
    with patch.object(ec, "_CACHE", []), patch.object(ec, "refresh", _warm):
        assert await g.schedule_cold() is False
