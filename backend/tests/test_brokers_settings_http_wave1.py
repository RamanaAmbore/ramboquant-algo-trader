"""Wave 1/W1 + W7, 2026-12-06 — real HTTP round-trip tests through the
actual Litestar app (guard pipeline included), closing the gap the
pure-unit tests in `test_rbac_cap_guard_enforcement_wave1.py` /
`test_brokers_route_wave1_w1.py` / `test_settings_route_wave1_w7.py`
leave open: those prove the guard and the handler separately, but
never prove the two are actually WIRED together on the real route —
i.e. that `cap_guard("view_brokers")` genuinely sits in front of
`BrokersController.list_accounts` for a real inbound request, not just
in a test that calls the guard function and the handler function by
hand.

Uses the `app` / `async_client` fixtures from `conftest.py` (DB init +
background tasks already patched out there). DB access INSIDE the
route handlers is additionally mocked here, module-by-module, same
pattern as the rest of this suite.
"""
from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.shared.helpers.utils import mask_account


# ---------------------------------------------------------------------------
# Shared DB-session mocking helpers
# ---------------------------------------------------------------------------

def _session_cm(execute_result):
    session = MagicMock()
    session.execute = AsyncMock(return_value=execute_result)
    cm = MagicMock()
    cm.__aenter__ = AsyncMock(return_value=session)
    cm.__aexit__ = AsyncMock(return_value=False)
    return cm


def _user_row(role: str):
    from types import SimpleNamespace
    return SimpleNamespace(
        token_version=1, role=role, is_active=True,
        terminated_at=None, suspended_at=None, must_change_password=False,
    )


def _authenticated_patches(role: str):
    """Patches so a `Bearer validtoken` header resolves to *role* inside
    the real `jwt_guard` as it runs through the real guard pipeline."""
    user_exec_result = MagicMock()
    user_exec_result.first.return_value = _user_row(role)
    return (
        patch(
            "backend.api.routes.auth.verify_token",
            return_value={"sub": "alice", "tv": 1, "role": role},
        ),
        patch(
            "backend.api.database.async_session",
            return_value=_session_cm(user_exec_result),
        ),
    )


_RAW_API_KEY = "kite_live_api_key_abcdef123456"
_RAW_ACCOUNT = "ZG0790"


def _make_broker_row():
    from backend.api.models import BrokerAccount
    row = BrokerAccount()
    row.id = 1
    row.account = _RAW_ACCOUNT
    row.broker_id = "zerodha_kite"
    row.api_key = _RAW_API_KEY
    row.client_id = None
    row.source_ip = "203.0.113.42"
    row.is_active = True
    row.notes = None
    row.priority = 100
    row.extra_config = {}
    row.historical_data_enabled = True
    row.created_at = None
    row.updated_at = None
    row.poll_priority = "hot"
    row.auto_downgrade_enabled = False
    row.auto_downgraded_at = None
    row.auto_downgrade_reason = None
    row.circuit_breaker_enabled = False
    row.display_order = 500
    row.api_secret_enc = None
    row.password_enc = None
    row.totp_token_enc = None
    row.access_token_enc = None
    return row


def _broker_rows_exec_result():
    row = _make_broker_row()
    exec_result = MagicMock()
    exec_result.scalars.return_value.all.return_value = [row]
    exec_result.scalar_one_or_none.return_value = row
    return exec_result


def _make_setting_row(key: str, value: str, category: str):
    from backend.api.models import Setting
    row = Setting()
    row.id = 1
    row.category = category
    row.key = key
    row.value_type = "string"
    row.value = value
    row.default_value = ""
    row.description = "test"
    row.schema = None
    row.units = None
    row.updated_at = None
    return row


def _settings_rows_exec_result():
    rows = [
        _make_setting_row("orders.default_account", _RAW_ACCOUNT, "orders"),
        _make_setting_row("algo.chase_interval_seconds", "20", "algo"),
    ]
    exec_result = MagicMock()
    exec_result.scalars.return_value.all.return_value = rows
    exec_result.scalar_one_or_none.return_value = rows[0]
    return exec_result


# ---------------------------------------------------------------------------
# W1 — GET /api/admin/brokers/* — anonymous must be rejected by the real
# guard pipeline before shared_async_session is ever touched.
# ---------------------------------------------------------------------------

class TestBrokersRouteAnonymousRejectedOverHTTP:
    @pytest.mark.asyncio
    async def test_list_accounts_anonymous_is_401(self, async_client):
        import backend.api.routes.brokers as brokers_mod
        mock_session_factory = MagicMock(side_effect=AssertionError(
            "shared_async_session must never be called for an "
            "unauthenticated request — the guard should reject first"
        ))
        with patch.object(brokers_mod, "shared_async_session", mock_session_factory):
            resp = await async_client.get("/api/admin/brokers/")
        assert resp.status_code == 401, resp.text
        assert _RAW_API_KEY not in resp.text
        assert _RAW_ACCOUNT not in resp.text

    @pytest.mark.asyncio
    async def test_get_account_anonymous_is_401(self, async_client):
        import backend.api.routes.brokers as brokers_mod
        mock_session_factory = MagicMock(side_effect=AssertionError(
            "shared_async_session must never be called for an "
            "unauthenticated request"
        ))
        with patch.object(brokers_mod, "shared_async_session", mock_session_factory):
            resp = await async_client.get(f"/api/admin/brokers/{_RAW_ACCOUNT}")
        assert resp.status_code == 401, resp.text
        assert _RAW_API_KEY not in resp.text

    @pytest.mark.asyncio
    async def test_display_order_anonymous_is_401(self, async_client):
        """Confirms the SECOND leak point under the same cap: `/order`
        returns `{raw_account: display_order}` — raw account codes as
        dict KEYS — for any caller that reaches it. Removing 'demo'
        from `view_brokers` closes this sub-route too, not just the
        main list/detail routes."""
        import backend.api.routes.brokers as brokers_mod
        mock_session_factory = MagicMock(side_effect=AssertionError(
            "shared_async_session must never be called for an "
            "unauthenticated request"
        ))
        with patch.object(brokers_mod, "shared_async_session", mock_session_factory):
            resp = await async_client.get("/api/admin/brokers/order")
        assert resp.status_code == 401, resp.text
        assert _RAW_ACCOUNT not in resp.text

    @pytest.mark.asyncio
    async def test_capabilities_anonymous_is_401(self, async_client):
        resp = await async_client.get(f"/api/admin/brokers/{_RAW_ACCOUNT}/capabilities")
        assert resp.status_code == 401, resp.text


class TestBrokersRouteAdminStillWorksOverHTTP:
    """Regression — a privileged (admin/designated) caller must be
    completely unaffected: the real guard admits them and the real
    handler still returns the raw credential fields."""

    @pytest.mark.asyncio
    async def test_list_accounts_admin_gets_raw_api_key(self, async_client):
        import backend.api.routes.brokers as brokers_mod
        p1, p2 = _authenticated_patches("admin")
        with p1, p2, \
             patch.object(brokers_mod, "shared_async_session",
                           return_value=_session_cm(_broker_rows_exec_result())), \
             patch.object(brokers_mod, "_loaded_accounts", return_value=set()):
            resp = await async_client.get(
                "/api/admin/brokers/",
                headers={"Authorization": "Bearer validtoken"},
            )
        assert resp.status_code == 200, resp.text
        assert _RAW_API_KEY in resp.text
        assert _RAW_ACCOUNT in resp.text

    @pytest.mark.asyncio
    async def test_list_accounts_designated_gets_raw_api_key(self, async_client):
        import backend.api.routes.brokers as brokers_mod
        p1, p2 = _authenticated_patches("designated")
        with p1, p2, \
             patch.object(brokers_mod, "shared_async_session",
                           return_value=_session_cm(_broker_rows_exec_result())), \
             patch.object(brokers_mod, "_loaded_accounts", return_value=set()):
            resp = await async_client.get(
                "/api/admin/brokers/",
                headers={"Authorization": "Bearer validtoken"},
            )
        assert resp.status_code == 200, resp.text
        assert _RAW_API_KEY in resp.text

    @pytest.mark.asyncio
    async def test_list_accounts_trader_gets_403(self, async_client):
        """A role that never held `view_brokers` still gets rejected —
        proves the cap check, not just the JWT check, is enforced."""
        import backend.api.routes.brokers as brokers_mod
        p1, p2 = _authenticated_patches("trader")
        mock_session_factory = MagicMock(side_effect=AssertionError(
            "shared_async_session must never be called for a role "
            "without the view_brokers capability"
        ))
        with p1, p2, patch.object(brokers_mod, "shared_async_session", mock_session_factory):
            resp = await async_client.get(
                "/api/admin/brokers/",
                headers={"Authorization": "Bearer validtoken"},
            )
        assert resp.status_code == 403, resp.text


# ---------------------------------------------------------------------------
# W7 — GET /api/admin/settings/ — anonymous is admitted (200), but the
# account-shaped values are masked; admin sees the raw values.
# ---------------------------------------------------------------------------

class TestSettingsRouteOverHTTP:
    @pytest.mark.asyncio
    async def test_anonymous_gets_200_with_masked_account_value(self, async_client):
        import backend.api.routes.settings as settings_mod
        with patch.object(settings_mod, "async_session",
                           return_value=_session_cm(_settings_rows_exec_result())):
            resp = await async_client.get("/api/admin/settings/")
        assert resp.status_code == 200, resp.text
        assert _RAW_ACCOUNT not in resp.text, (
            "raw account code leaked into the anonymous settings response body"
        )
        assert mask_account(_RAW_ACCOUNT) in resp.text

    @pytest.mark.asyncio
    async def test_admin_gets_200_with_raw_account_value(self, async_client):
        import backend.api.routes.settings as settings_mod
        p1, p2 = _authenticated_patches("admin")
        with p1, p2, \
             patch.object(settings_mod, "async_session",
                           return_value=_session_cm(_settings_rows_exec_result())):
            resp = await async_client.get(
                "/api/admin/settings/",
                headers={"Authorization": "Bearer validtoken"},
            )
        assert resp.status_code == 200, resp.text
        assert _RAW_ACCOUNT in resp.text

    @pytest.mark.asyncio
    async def test_trader_gets_403(self, async_client):
        """Trader never held `view_settings_readonly` — still rejected
        even with a valid JWT."""
        p1, p2 = _authenticated_patches("trader")
        with p1, p2:
            resp = await async_client.get(
                "/api/admin/settings/",
                headers={"Authorization": "Bearer validtoken"},
            )
        assert resp.status_code == 403, resp.text
