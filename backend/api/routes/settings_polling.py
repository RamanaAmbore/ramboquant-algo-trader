"""Polling-cadence read for every books-visible role (#91).

`/api/admin/settings` is gated by `view_settings_readonly` (designated / risk /
admin / demo), so a trader or partner session got a 403 for the `polling.*`
rows and silently ran on in-code defaults. This narrow read returns only the
`polling.*` rows (cadence is not sensitive) under `view_aggregate`, which every
role that can see the books holds. Writes stay on the admin controller.
"""
from __future__ import annotations

from litestar import Controller, get
from sqlalchemy import select

from backend.api.database import async_session
from backend.api.models import Setting
from backend.api.rbac import cap_guard
from backend.api.routes.settings import SettingInfo, _to_info


class PollingSettingsController(Controller):
    path = "/api/settings/polling"

    @get("/", guards=[cap_guard("view_aggregate")])
    async def list_polling(self) -> list[SettingInfo]:
        async with async_session() as s:
            rows = (await s.execute(
                select(Setting).where(Setting.key.like("polling.%")).order_by(Setting.key)
            )).scalars().all()
        return [_to_info(r) for r in rows]
