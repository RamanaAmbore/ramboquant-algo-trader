"""
Settings admin API — `/api/admin/settings/*`.

Reads and writes the `settings` table (DB-backed tunables). Paired with
the `/admin/settings` page. All endpoints admin-guarded.

Endpoints
  GET   /api/admin/settings                    — list all, grouped by category
  GET   /api/admin/settings/{key}              — read a single key
  GET   /api/admin/settings/countries          — country codes, the default first
  PATCH /api/admin/settings/{key}              — update `value` (validated against value_type + schema)
  POST  /api/admin/settings/{key}/reset        — reset `value` back to `default_value`

`?country=XX` (default IN, unknown rejected) picks the country of a country-scoped key.
"""

from __future__ import annotations

import msgspec
from litestar import Controller, Request, get, patch, post
from litestar.exceptions import HTTPException
from sqlalchemy import select

from backend.api.auth_guard import should_mask_accounts
from backend.api.rbac import cap_guard
from backend.api.routes.settings_key_validators import check_setting_value
from backend.api.database import async_session
from backend.api.models import Setting
from backend.shared.helpers.ramboq_logger import get_logger
from backend.api.helpers import settings_effects  # noqa: F401 - registers the effects of a save
from backend.shared.helpers.settings import apply_saved
from backend.shared.helpers.settings_country import storage_key
from backend.api.routes.settings_country_view import (
    countries, country_code, country_row, country_view, to_country_info)

logger = get_logger(__name__)

# Wave 1/W7 (2026-12-06) — settings whose VALUE is itself a raw broker
# account code, never metadata. `orders.py`'s own `/api/orders/accounts`
# route already has a deliberate mask for `orders.default_account`
# ("the raw default code would leak the unmasked ID") — this generic
# settings-read route was defeating that protection entirely by
# exposing the identical value, unmasked, via a different path. Found
# by reading every SEEDS entry; these three are the only settings
# whose value is an account code (confirmed via grep, not assumed).
_ACCOUNT_SHAPED_SETTING_KEYS: frozenset[str] = frozenset({
    "orders.default_account",
    "connections.price_account",
    "connections.sparkline_account",
})

# Sprint 14 (D3) — keys owned exclusively by `/api/admin/execution/mode`
# (and, for `execution.active_session`, by `acquire_mode_session()`/
# `release_mode_session()` directly). A direct PATCH/reset through this
# generic settings editor must never be able to bypass the session-
# ownership CAS, forge an occupied/free session state, or flip a
# master-toggle mode flag out from under the dedicated endpoint that owns
# it (`paper_trading_mode` / `shadow_mode` / `halt_live_trading` /
# `dev_active`).
_EXECUTION_OWNED_KEYS = frozenset({
    "execution.active_session",
    "execution.paper_trading_mode",
    "execution.shadow_mode",
    "execution.halt_live_trading",
    "execution.dev_active",
})


def _refuse_execution_owned_key(key: str) -> None:
    if key in _EXECUTION_OWNED_KEYS:
        raise HTTPException(
            status_code=400,
            detail=(f"{key!r} is owned by /api/admin/execution/mode and "
                     "cannot be edited directly via /api/admin/settings."),
        )


# ---------------------------------------------------------------------------
# Schemas
# ---------------------------------------------------------------------------

class SettingInfo(msgspec.Struct):
    id: int
    category: str
    key: str
    value_type: str
    value: str
    default_value: str
    description: str
    schema: dict | None
    units: str | None
    updated_at: str
    scope: str = "global"      # "country": the value belongs to `?country=`


class SettingPatch(msgspec.Struct):
    value: str   # always sent as string; server casts per value_type


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------

def _validate_bool(raw: str) -> str:
    if raw.lower() in ("1", "true", "yes", "on"):  return "true"
    if raw.lower() in ("0", "false", "no", "off"): return "false"
    raise HTTPException(status_code=400, detail=f"Expected bool; got {raw!r}")


def _validate_int(raw: str, schema: dict | None) -> str:
    try:
        n = int(float(raw))
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail=f"Expected integer; got {raw!r}")
    if schema:
        if "min" in schema and n < schema["min"]:
            raise HTTPException(status_code=400, detail=f"Minimum is {schema['min']}")
        if "max" in schema and n > schema["max"]:
            raise HTTPException(status_code=400, detail=f"Maximum is {schema['max']}")
    return str(n)


def _validate_float(raw: str, schema: dict | None) -> str:
    try:
        f = float(raw)
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail=f"Expected number; got {raw!r}")
    if schema:
        if "min" in schema and f < schema["min"]:
            raise HTTPException(status_code=400, detail=f"Minimum is {schema['min']}")
        if "max" in schema and f > schema["max"]:
            raise HTTPException(status_code=400, detail=f"Maximum is {schema['max']}")
    return str(f)


def _validate_enum(raw: str, schema: dict | None) -> str:
    allowed = (schema or {}).get("enum") or []
    if raw not in allowed:
        raise HTTPException(status_code=400,
                            detail=f"Must be one of {allowed}; got {raw!r}")
    return raw


def _validate(value_type: str, raw: str, schema: dict | None) -> str:
    """
    Validate + normalise an incoming string value against the stored
    value_type and optional schema. Returns the canonical string form;
    raises HTTPException(400) with a helpful message on any failure.
    """
    raw = (raw or "").strip()
    if value_type == "bool":  return _validate_bool(raw)
    if value_type == "int":   return _validate_int(raw, schema)
    if value_type == "float": return _validate_float(raw, schema)
    if value_type == "enum":  return _validate_enum(raw, schema)
    return raw  # string — free-form


# ---------------------------------------------------------------------------
# Controller
# ---------------------------------------------------------------------------

def _to_info(r: Setting) -> SettingInfo:
    return SettingInfo(
        id=r.id, category=r.category, key=r.key, value_type=r.value_type,
        value=r.value, default_value=r.default_value,
        description=r.description, schema=r.schema, units=r.units,
        updated_at=r.updated_at.isoformat() if r.updated_at else "",
    )


def _mask_account_shaped_setting(info: SettingInfo) -> SettingInfo:
    """Return *info* unchanged unless its key is in
    `_ACCOUNT_SHAPED_SETTING_KEYS`, in which case `value` and
    `default_value` are replaced with their masked form.

    Every other setting (polling cadence, alert thresholds, ...) is
    returned byte-identical — this is a narrow fix for the specific
    "value IS an account code" case, not a general demo-content filter.
    """
    if info.key not in _ACCOUNT_SHAPED_SETTING_KEYS:
        return info
    from backend.shared.helpers.utils import mask_account
    return msgspec.structs.replace(
        info,
        value=mask_account(info.value),
        default_value=mask_account(info.default_value),
    )


class SettingsController(Controller):
    path = "/api/admin/settings"
    # Per-route caps. Reads gated by `view_settings_readonly` (admin /
    # risk / ops / demo — demo gets read-only browse; confirmed genuine
    # need: `(algo)/+layout.svelte`'s boot sequence reads
    # `polling.idle_timeout_min` / `polling.book_live_ms` /
    # `polling.book_closed_ms` / `polling.slow_ms` from this exact
    # endpoint, unconditionally, on EVERY page load including an
    # anonymous/demo visitor). Mutations + reset gated by
    # `manage_settings` (admin only).
    #
    # Wave 1/W7 (2026-12-06): a non-privileged (non-admin-tier) caller
    # gets every setting's VALUE except the three whose value is itself
    # a raw broker account code (`_ACCOUNT_SHAPED_SETTING_KEYS`) — those
    # are masked via `mask_account()`, the same helper + the same
    # `is_admin_request()` privilege check `orders.py` already uses for
    # this exact purpose elsewhere.

    @get("/countries", guards=[cap_guard("view_settings_readonly")])
    async def list_countries(self) -> list[str]:
        return countries()

    @get("/", guards=[cap_guard("view_settings_readonly")])
    async def list_all(self, request: Request, country: str | None = None) -> list[SettingInfo]:
        code = country_code(country)
        async with async_session() as s:
            rows = (await s.execute(
                select(Setting).order_by(Setting.category, Setting.key)
            )).scalars().all()
        infos = country_view([_to_info(r) for r in rows], code)
        if should_mask_accounts(request):
            infos = [_mask_account_shaped_setting(i) for i in infos]
        return infos

    @get("/{key:str}", guards=[cap_guard("view_settings_readonly")])
    async def read_one(self, request: Request, key: str,
                       country: str | None = None) -> SettingInfo:
        code = country_code(country)
        async with async_session() as s:
            row = (await s.execute(
                select(Setting).where(Setting.key == key)
            )).scalar_one_or_none()
        if not row:
            raise HTTPException(status_code=404, detail=f"Setting {key!r} not found")
        info = await to_country_info(_to_info(row), code)
        if should_mask_accounts(request):
            info = _mask_account_shaped_setting(info)
        return info

    @patch("/{key:str}", guards=[cap_guard("manage_settings")])
    async def update(self, key: str, data: SettingPatch,
                     country: str | None = None) -> SettingInfo:
        _refuse_execution_owned_key(key)
        code = country_code(country)
        async with async_session() as s:
            row = (await s.execute(
                select(Setting).where(Setting.key == key)
            )).scalar_one_or_none()
            if not row:
                raise HTTPException(status_code=404, detail=f"Setting {key!r} not found")
            value = check_setting_value(key, _validate(row.value_type, data.value, row.schema))
            target = await country_row(s, row, code)
            target.value = value
            await s.commit()
            await s.refresh(target)
        await apply_saved(target.key, value)
        logger.info(f"Settings: {target.key} updated to {value!r}")
        return country_view([_to_info(row), _to_info(target)], code)[0]

    @post("/{key:str}/reset", guards=[cap_guard("manage_settings")])
    async def reset(self, key: str, country: str | None = None) -> SettingInfo:
        # Sprint 14 — same denylist as PATCH above. The brief's own
        # literal text names only PATCH; this additionally covers reset()
        # because resetting `execution.active_session`/`halt_live_trading`
        # etc. back to `default_value` is the identical class of bypass
        # (forging the ownership row / a master-toggle flag outside the
        # dedicated endpoint) via a different HTTP verb.
        _refuse_execution_owned_key(key)
        code = country_code(country)
        async with async_session() as s:
            row = (await s.execute(
                select(Setting).where(Setting.key == key)
            )).scalar_one_or_none()
            if not row:
                raise HTTPException(status_code=404, detail=f"Setting {key!r} not found")
            if storage_key(key, code) != key:
                raise HTTPException(status_code=400, detail=f"{key} has no default for {code}")
            row.value = row.default_value
            await s.commit()
            await s.refresh(row)
        await apply_saved(key, row.value)
        logger.info(f"Settings: {key} reset to default {row.value!r}")
        return country_view([_to_info(row)], code)[0]
