"""The settings API seen for one country (#147): a country-scoped key shows and writes
that country's row under the seeded key's name; global keys are the same for all."""
from __future__ import annotations

import msgspec
from litestar.exceptions import HTTPException
from sqlalchemy import select

from backend.api.database import async_session
from backend.api.models import Setting
from backend.shared.helpers.settings_country import (
    DEFAULT_COUNTRY, base_key, scope_of, storage_key)


def countries() -> "list[str]":
    """The countries with a market cycle, the default first."""
    from backend.api.algo.market_cycle_stages import CYCLES
    return sorted(CYCLES, key=lambda c: (c != DEFAULT_COUNTRY, c))


def country_code(raw: "str | None") -> str:
    code = (raw or DEFAULT_COUNTRY).strip().upper()
    if code not in countries():
        raise HTTPException(status_code=400, detail=f"Unknown country {raw!r}")
    return code


def country_view(infos: list, code: str) -> list:
    """`infos` (stored rows as SettingInfo) as `code` sees them. A scoped key the country
    has no row for has an empty value, never another country's."""
    by_key = {i.key: i for i in infos}
    out = []
    for info in infos:
        if base_key(info.key):
            continue                                  # another country's row
        scope = scope_of(info.key)
        own = by_key.get(storage_key(info.key, code))
        if storage_key(info.key, code) == info.key:
            out.append(msgspec.structs.replace(info, scope=scope))
        else:
            out.append(_of_country(info, own.value if own else ""))
    return out


def _of_country(info, value: str):
    """Only the default country has a seeded default; no other one borrows it."""
    return msgspec.structs.replace(info, scope="country", value=value, default_value="")


async def to_country_info(info, code: str):
    stored = storage_key(info.key, code)
    if stored == info.key:
        return msgspec.structs.replace(info, scope=scope_of(info.key))
    async with async_session() as s:
        row = (await s.execute(select(Setting).where(Setting.key == stored))).scalar_one_or_none()
    return _of_country(info, row.value if row else "")


async def country_row(session, row, code: str):
    """The row a save for `code` writes: the seeded one, or the country's own (created)."""
    stored = storage_key(row.key, code)
    if stored == row.key:
        return row
    own = (await session.execute(
        select(Setting).where(Setting.key == stored))).scalar_one_or_none()
    if own is None:
        own = Setting(category=row.category, key=stored, value_type=row.value_type, value="",
                      default_value="", description=row.description,
                      schema=row.schema, units=row.units)
        session.add(own)
    return own
