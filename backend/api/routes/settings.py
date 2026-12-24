"""
Settings admin API — `/api/admin/settings/*`.

Reads and writes the `settings` table (DB-backed tunables). Paired with
the `/admin/settings` page. All endpoints admin-guarded.

Endpoints
  GET   /api/admin/settings                    — list all, grouped by category
  GET   /api/admin/settings/{key}              — read a single key
  PATCH /api/admin/settings/{key}              — update `value` (validated against value_type + schema)
  POST  /api/admin/settings/{key}/reset        — reset `value` back to `default_value`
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
from backend.shared.helpers.settings import invalidate_cache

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
# Live-effect dispatch — settings whose runtime state must be re-applied
# on change land here. Most settings are already re-read from the cache
# on use (background tasks, agent engine), so those need nothing extra;
# the ones below are exceptions because they were captured into
# long-lived objects at import time (e.g. logging handlers).
# ---------------------------------------------------------------------------

def _apply_live_effects(key: str, value: str) -> None:
    """Re-apply the new value to any long-lived object that cached it."""
    try:
        if key.startswith("logging."):
            _apply_log_level(key, value)
    except Exception as e:
        # Never break a PATCH just because live-reapply hiccuped —
        # the cache has the new value, next process restart gets it.
        logger.warning(f"Settings: live-reapply of {key!r} failed: {e}")


def _apply_log_level(key: str, value: str) -> None:
    """
    logging.file_log_level / .console_log_level / .error_log_level take
    effect on the matching handler immediately, so no restart is needed
    to raise/lower verbosity.
    """
    import logging
    from backend.shared.helpers import ramboq_logger as rl
    level = getattr(logging, str(value).strip().upper(), None)
    if level is None:
        # Numeric level as string, e.g. "20"
        try: level = int(value)
        except Exception: return
    target = {
        "logging.file_log_level":    rl.log_file_handler,
        "logging.console_log_level": rl.console_handler,
        "logging.error_log_level":   rl.error_file_handler,
    }.get(key)
    if target is not None:
        target.setLevel(level)
        logger.info(f"Settings: log handler for {key} now {value!r}")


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

    @get("/", guards=[cap_guard("view_settings_readonly")])
    async def list_all(self, request: Request) -> list[SettingInfo]:
        async with async_session() as s:
            rows = (await s.execute(
                select(Setting).order_by(Setting.category, Setting.key)
            )).scalars().all()
        infos = [_to_info(r) for r in rows]
        if should_mask_accounts(request):
            infos = [_mask_account_shaped_setting(i) for i in infos]
        return infos

    @get("/{key:str}", guards=[cap_guard("view_settings_readonly")])
    async def read_one(self, request: Request, key: str) -> SettingInfo:
        async with async_session() as s:
            row = (await s.execute(
                select(Setting).where(Setting.key == key)
            )).scalar_one_or_none()
        if not row:
            raise HTTPException(status_code=404, detail=f"Setting {key!r} not found")
        info = _to_info(row)
        if should_mask_accounts(request):
            info = _mask_account_shaped_setting(info)
        return info

    @patch("/{key:str}", guards=[cap_guard("manage_settings")])
    async def update(self, key: str, data: SettingPatch) -> SettingInfo:
        _refuse_execution_owned_key(key)
        async with async_session() as s:
            row = (await s.execute(
                select(Setting).where(Setting.key == key)
            )).scalar_one_or_none()
            if not row:
                raise HTTPException(status_code=404, detail=f"Setting {key!r} not found")
            row.value = check_setting_value(key, _validate(row.value_type, data.value, row.schema))
            await s.commit()
            await s.refresh(row)
        invalidate_cache()
        _apply_live_effects(key, row.value)
        logger.info(f"Settings: {key} updated to {row.value!r}")
        return _to_info(row)

    @post("/{key:str}/reset", guards=[cap_guard("manage_settings")])
    async def reset(self, key: str) -> SettingInfo:
        # Sprint 14 — same denylist as PATCH above. The brief's own
        # literal text names only PATCH; this additionally covers reset()
        # because resetting `execution.active_session`/`halt_live_trading`
        # etc. back to `default_value` is the identical class of bypass
        # (forging the ownership row / a master-toggle flag outside the
        # dedicated endpoint) via a different HTTP verb.
        _refuse_execution_owned_key(key)
        async with async_session() as s:
            row = (await s.execute(
                select(Setting).where(Setting.key == key)
            )).scalar_one_or_none()
            if not row:
                raise HTTPException(status_code=404, detail=f"Setting {key!r} not found")
            row.value = row.default_value
            await s.commit()
            await s.refresh(row)
        invalidate_cache()
        _apply_live_effects(key, row.value)
        logger.info(f"Settings: {key} reset to default {row.value!r}")
        return _to_info(row)
