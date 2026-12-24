"""Wave 1/W7, 2026-12-06 — `GET /api/admin/settings/*` was returning
every settings row completely unredacted to an anonymous/demo caller,
including `orders.default_account`, `connections.price_account` and
`connections.sparkline_account` — raw broker account codes stored as
setting VALUES. `orders.py`'s own `/api/orders/accounts` route already
masks `orders.default_account` specifically ("the raw default code
would leak the unmasked ID"); this settings route was defeating that
protection entirely via a different path.

Unlike W1 (`/api/admin/brokers/*`), a genuine demo-facing consumer of
this endpoint exists — `(algo)/+layout.svelte`'s boot sequence reads
`polling.idle_timeout_min` / `polling.book_live_ms` /
`polling.book_closed_ms` / `polling.slow_ms` from here on every page
load, including anonymous visitors. So the fix masks the three
account-shaped VALUES at the route layer (reusing `mask_account()` +
the same `is_admin_request()` privilege check `orders.py` already uses
elsewhere) rather than removing 'demo' from the capability — see
`test_rbac.py::TestRBACViewSettingsReadonlyUnchanged` for the
companion "demo stays" pin at the matrix level, and
`test_rbac_cap_guard_enforcement_wave1.py` for the guard-level proof
that anonymous is still admitted.

These tests exercise `settings.py`'s actual route-handler functions
(`.fn`) directly against a mocked DB session + a mocked
`is_admin_request()`, mirroring the `.fn`-direct-call pattern already
used by `test_broker_update_account_force_refresh.py` /
`test_brokers_route_wave1_w1.py` in this suite.
"""
from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.api.models import Setting
from backend.api.routes.settings import (
    SettingsController,
    _ACCOUNT_SHAPED_SETTING_KEYS,
    _mask_account_shaped_setting,
    _to_info,
)
from backend.shared.helpers.utils import mask_account


def _make_setting_row(key: str, value: str, *, category: str = "orders",
                       default_value: str = "") -> Setting:
    row = Setting()
    row.id = 1
    row.category = category
    row.key = key
    row.value_type = "string"
    row.value = value
    row.default_value = default_value
    row.description = "test setting"
    row.schema = None
    row.units = None
    row.updated_at = None
    return row


def _mock_session_for_rows(rows: list[Setting]):
    session_mock = AsyncMock()
    session_mock.__aenter__ = AsyncMock(return_value=session_mock)
    session_mock.__aexit__ = AsyncMock(return_value=False)
    result_mock = MagicMock()
    result_mock.scalars.return_value.all.return_value = rows
    result_mock.scalar_one_or_none.return_value = rows[0] if rows else None
    session_mock.execute = AsyncMock(return_value=result_mock)
    factory = MagicMock(return_value=session_mock)
    return factory


# ---------------------------------------------------------------------------
# 1. Key catalog — exactly the three confirmed account-shaped settings.
# ---------------------------------------------------------------------------

class TestAccountShapedSettingKeys:
    def test_exact_three_keys(self):
        assert _ACCOUNT_SHAPED_SETTING_KEYS == frozenset({
            "orders.default_account",
            "connections.price_account",
            "connections.sparkline_account",
        })

    def test_is_frozenset(self):
        assert isinstance(_ACCOUNT_SHAPED_SETTING_KEYS, frozenset)

    def test_every_seeds_account_key_is_covered(self):
        """Walk the real SEEDS catalog and confirm no OTHER setting
        key's description/value is account-shaped and un-covered —
        this is the generalized version of "plus any other
        account-shaped setting value you find" from the plan. A key
        qualifies if its own SEEDS description literally documents
        an account-code example value (the pattern every real
        account-shaped seed in this codebase already uses: "e.g.
        ZG0790")."""
        from backend.shared.helpers.settings import SEEDS

        suspects = {
            s[1] for s in SEEDS
            if "account code" in (s[4] or "").lower()
            and "e.g." in (s[4] or "").lower()
        }
        assert suspects == _ACCOUNT_SHAPED_SETTING_KEYS, (
            f"SEEDS contains account-code-documented keys {suspects} not "
            f"matching _ACCOUNT_SHAPED_SETTING_KEYS "
            f"{_ACCOUNT_SHAPED_SETTING_KEYS} — update the masking set."
        )


# ---------------------------------------------------------------------------
# 2. _mask_account_shaped_setting() — pure function unit tests.
# ---------------------------------------------------------------------------

class TestMaskAccountShapedSetting:
    def test_masks_default_account_value(self):
        row = _make_setting_row("orders.default_account", "ZG0790", category="orders")
        info = _to_info(row)
        masked = _mask_account_shaped_setting(info)
        assert masked.value == mask_account("ZG0790")
        assert masked.value != "ZG0790"

    def test_masks_price_account_value(self):
        row = _make_setting_row("connections.price_account", "ZJ6294", category="connections")
        info = _to_info(row)
        masked = _mask_account_shaped_setting(info)
        assert masked.value == mask_account("ZJ6294")

    def test_masks_sparkline_account_value(self):
        row = _make_setting_row("connections.sparkline_account", "DH3747", category="connections")
        info = _to_info(row)
        masked = _mask_account_shaped_setting(info)
        assert masked.value == mask_account("DH3747")

    def test_masks_default_value_field_too(self):
        row = _make_setting_row(
            "orders.default_account", "ZG0790",
            category="orders", default_value="ZG0790",
        )
        info = _to_info(row)
        masked = _mask_account_shaped_setting(info)
        assert masked.default_value == mask_account("ZG0790")

    def test_empty_value_masks_to_empty_string(self):
        """The real-world default for all three keys is '' — must not
        crash or produce a non-empty placeholder."""
        row = _make_setting_row("orders.default_account", "", category="orders")
        info = _to_info(row)
        masked = _mask_account_shaped_setting(info)
        assert masked.value == ""

    def test_non_account_shaped_setting_is_untouched(self):
        """Every other setting (polling cadence, alert thresholds, …)
        must pass through byte-identical — this is a narrow fix, not
        a general demo-content filter."""
        row = _make_setting_row(
            "algo.chase_interval_seconds", "20", category="algo",
        )
        info = _to_info(row)
        masked = _mask_account_shaped_setting(info)
        assert masked == info
        assert masked.value == "20"

    def test_polling_setting_the_frontend_actually_reads_is_untouched(self):
        """Regression guard for the confirmed genuine demo consumer:
        `(algo)/+layout.svelte` reads `polling.idle_timeout_min` on
        every page load including anonymous — this must never be
        masked or blocked."""
        row = _make_setting_row("polling.idle_timeout_min", "5", category="polling")
        info = _to_info(row)
        masked = _mask_account_shaped_setting(info)
        assert masked.value == "5"


# ---------------------------------------------------------------------------
# 3. Route handlers end-to-end — do_mask=True (demo/non-admin) vs
#    do_mask=False (designated/admin), via the real `.fn` + is_admin_request.
# ---------------------------------------------------------------------------

class TestListAllRouteMasking:
    @pytest.mark.asyncio
    async def test_non_admin_caller_gets_masked_account_settings(self):
        import backend.api.routes.settings as settings_mod

        rows = [
            _make_setting_row("orders.default_account", "ZG0790", category="orders"),
            _make_setting_row("connections.price_account", "ZJ6294", category="connections"),
            _make_setting_row("algo.chase_interval_seconds", "20", category="algo"),
        ]
        factory = _mock_session_for_rows(rows)
        controller = SettingsController.__new__(SettingsController)
        list_all_fn = SettingsController.list_all.fn
        fake_request = object()

        with patch.object(settings_mod, "async_session", factory), \
             patch.object(settings_mod, "should_mask_accounts", return_value=True):
            result = await list_all_fn(controller, fake_request)

        by_key = {r.key: r for r in result}
        assert by_key["orders.default_account"].value == mask_account("ZG0790")
        assert by_key["connections.price_account"].value == mask_account("ZJ6294")
        # Unrelated setting untouched.
        assert by_key["algo.chase_interval_seconds"].value == "20"

    @pytest.mark.asyncio
    async def test_admin_caller_gets_raw_account_settings(self):
        """Regression: designated/admin must be completely unaffected
        by this fix."""
        import backend.api.routes.settings as settings_mod

        rows = [
            _make_setting_row("orders.default_account", "ZG0790", category="orders"),
            _make_setting_row("connections.price_account", "ZJ6294", category="connections"),
        ]
        factory = _mock_session_for_rows(rows)
        controller = SettingsController.__new__(SettingsController)
        list_all_fn = SettingsController.list_all.fn
        fake_request = object()

        with patch.object(settings_mod, "async_session", factory), \
             patch.object(settings_mod, "should_mask_accounts", return_value=False):
            result = await list_all_fn(controller, fake_request)

        by_key = {r.key: r for r in result}
        assert by_key["orders.default_account"].value == "ZG0790"
        assert by_key["connections.price_account"].value == "ZJ6294"

    @pytest.mark.asyncio
    async def test_no_raw_account_substring_anywhere_for_non_admin(self):
        """Direct proof against the plan's own wording: no raw
        account-code substring anywhere in the response body for a
        non-privileged caller."""
        import backend.api.routes.settings as settings_mod
        import msgspec

        raw_accounts = ["ZG0790", "ZJ6294", "DH3747"]
        rows = [
            _make_setting_row("orders.default_account", raw_accounts[0], category="orders"),
            _make_setting_row("connections.price_account", raw_accounts[1], category="connections"),
            _make_setting_row("connections.sparkline_account", raw_accounts[2], category="connections"),
        ]
        factory = _mock_session_for_rows(rows)
        controller = SettingsController.__new__(SettingsController)
        list_all_fn = SettingsController.list_all.fn
        fake_request = object()

        with patch.object(settings_mod, "async_session", factory), \
             patch.object(settings_mod, "should_mask_accounts", return_value=True):
            result = await list_all_fn(controller, fake_request)

        body = msgspec.json.encode(result).decode()
        for raw in raw_accounts:
            assert raw not in body, f"raw account {raw!r} leaked into non-admin settings body"


class TestReadOneRouteMasking:
    @pytest.mark.asyncio
    async def test_non_admin_caller_gets_masked_single_key(self):
        import backend.api.routes.settings as settings_mod

        row = _make_setting_row("orders.default_account", "ZG0790", category="orders")
        factory = _mock_session_for_rows([row])
        controller = SettingsController.__new__(SettingsController)
        read_one_fn = SettingsController.read_one.fn
        fake_request = object()

        with patch.object(settings_mod, "async_session", factory), \
             patch.object(settings_mod, "should_mask_accounts", return_value=True):
            result = await read_one_fn(controller, fake_request, "orders.default_account")

        assert result.value == mask_account("ZG0790")

    @pytest.mark.asyncio
    async def test_admin_caller_gets_raw_single_key(self):
        import backend.api.routes.settings as settings_mod

        row = _make_setting_row("orders.default_account", "ZG0790", category="orders")
        factory = _mock_session_for_rows([row])
        controller = SettingsController.__new__(SettingsController)
        read_one_fn = SettingsController.read_one.fn
        fake_request = object()

        with patch.object(settings_mod, "async_session", factory), \
             patch.object(settings_mod, "should_mask_accounts", return_value=False):
            result = await read_one_fn(controller, fake_request, "orders.default_account")

        assert result.value == "ZG0790"

    @pytest.mark.asyncio
    async def test_non_admin_gets_unrelated_key_unmasked(self):
        import backend.api.routes.settings as settings_mod

        row = _make_setting_row("polling.idle_timeout_min", "5", category="polling")
        factory = _mock_session_for_rows([row])
        controller = SettingsController.__new__(SettingsController)
        read_one_fn = SettingsController.read_one.fn
        fake_request = object()

        with patch.object(settings_mod, "async_session", factory), \
             patch.object(settings_mod, "should_mask_accounts", return_value=True):
            result = await read_one_fn(controller, fake_request, "polling.idle_timeout_min")

        assert result.value == "5"
