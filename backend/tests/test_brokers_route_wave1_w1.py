"""Wave 1/W1, 2026-12-06 — regression tests proving the fix for
`/api/admin/brokers/*` leaking raw broker credentials to anonymous
callers is enforced at the RIGHT layer (`rbac.CAPS['view_brokers']`,
see `test_rbac.py::TestRBACViewBrokersDemoRemoval` and
`test_rbac_cap_guard_enforcement_wave1.py`), and that it did NOT
quietly break the data a genuinely privileged caller (designated /
admin / risk) receives once the guard admits them.

`BrokersController._to_info()` is intentionally unchanged by this fix
— the decision (see rbac.py's own comment on `view_brokers`) was to
remove 'demo' from the capability entirely rather than add a masking
branch inside the handler, because no real UI surface needs
demo-level broker visibility at all. These tests pin that: once the
guard admits a caller, `list_accounts()` / `get_account()` still
return the exact raw `api_key` / `client_id` / `source_ip` / `notes`
/ `extra_config` values — proving the fix didn't silently also start
withholding data from a legitimately privileged caller.
"""
from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.api.models import BrokerAccount
from backend.api.routes.brokers import BrokersController, _to_info


_RAW_API_KEY = "kite_live_api_key_abcdef123456"
_RAW_CLIENT_ID = "1101234567"  # Dhan-style numeric client id
_RAW_SOURCE_IP = "203.0.113.42"
_RAW_NOTES = "primary trading account — do not disable"
_RAW_EXTRA_CONFIG = {"max_lots": 50, "note": "internal tuning knob"}


def _make_row(account: str = "ZG0790") -> BrokerAccount:
    row = BrokerAccount()
    row.id = 1
    row.account = account
    row.broker_id = "zerodha_kite"
    row.api_key = _RAW_API_KEY
    row.client_id = _RAW_CLIENT_ID
    row.source_ip = _RAW_SOURCE_IP
    row.is_active = True
    row.notes = _RAW_NOTES
    row.priority = 100
    row.extra_config = dict(_RAW_EXTRA_CONFIG)
    row.historical_data_enabled = True
    row.created_at = None
    row.updated_at = None
    row.poll_priority = "hot"
    row.auto_downgrade_enabled = False
    row.auto_downgraded_at = None
    row.auto_downgrade_reason = None
    row.circuit_breaker_enabled = False
    row.display_order = 500
    row.api_secret_enc = b"enc"
    row.password_enc = None
    row.totp_token_enc = None
    row.access_token_enc = None
    return row


def _mock_session_for_rows(rows: list[BrokerAccount]):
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
# 1. _to_info() itself — the one function the guard protects access to.
# ---------------------------------------------------------------------------

class TestToInfoStillReturnsRawCredentials:
    """`_to_info()` is the handler-level data shape the fix deliberately
    left untouched. If a future change accidentally adds masking INSIDE
    this function (duplicating the guard's job, or worse, half-masking
    for some callers), these assertions catch the regression."""

    def test_api_key_is_raw(self):
        info = _to_info(_make_row(), loaded=False)
        assert info.api_key == _RAW_API_KEY

    def test_client_id_is_raw(self):
        info = _to_info(_make_row(), loaded=False)
        assert info.client_id == _RAW_CLIENT_ID

    def test_source_ip_is_raw(self):
        info = _to_info(_make_row(), loaded=False)
        assert info.source_ip == _RAW_SOURCE_IP

    def test_notes_is_raw(self):
        info = _to_info(_make_row(), loaded=False)
        assert info.notes == _RAW_NOTES

    def test_extra_config_is_raw(self):
        info = _to_info(_make_row(), loaded=False)
        assert info.extra_config == _RAW_EXTRA_CONFIG

    def test_account_is_raw_unmasked(self):
        """`_to_info()` never masks the account code either — masking
        of ANY field for an insufficiently-privileged caller is the
        guard's job (reject before the handler runs), not this
        function's job."""
        info = _to_info(_make_row(account="ZG0790"), loaded=False)
        assert info.account == "ZG0790"

    def test_to_info_takes_no_request_or_role_parameter(self):
        """Sanity guard: `_to_info()` must stay role-blind — a future
        change that threads a `request`/`role` param into it would be
        a sign the masking logic migrated into the handler, which
        this fix deliberately did NOT do (see module docstring)."""
        import inspect
        sig = inspect.signature(_to_info)
        assert "request" not in sig.parameters
        assert "role" not in sig.parameters


# ---------------------------------------------------------------------------
# 2. Route handlers — full response body, once the guard has admitted
#    the caller, still carries the raw values (no accidental new leak
#    AND no accidental new over-masking).
# ---------------------------------------------------------------------------

class TestListAccountsHandlerBodyUnaffected:
    @pytest.mark.asyncio
    async def test_list_accounts_returns_raw_credentials(self):
        import backend.api.routes.brokers as brokers_mod

        row = _make_row()
        factory = _mock_session_for_rows([row])
        controller = BrokersController.__new__(BrokersController)
        list_accounts_fn = BrokersController.list_accounts.fn

        with patch.object(brokers_mod, "shared_async_session", factory), \
             patch.object(brokers_mod, "_loaded_accounts", return_value=set()):
            result = await list_accounts_fn(controller)

        assert len(result) == 1
        info = result[0]
        assert info.api_key == _RAW_API_KEY
        assert info.client_id == _RAW_CLIENT_ID
        assert info.source_ip == _RAW_SOURCE_IP
        assert info.notes == _RAW_NOTES
        assert info.extra_config == _RAW_EXTRA_CONFIG

    @pytest.mark.asyncio
    async def test_get_account_returns_raw_credentials(self):
        import backend.api.routes.brokers as brokers_mod

        row = _make_row()
        factory = _mock_session_for_rows([row])
        controller = BrokersController.__new__(BrokersController)
        get_account_fn = BrokersController.get_account.fn

        with patch.object(brokers_mod, "shared_async_session", factory), \
             patch.object(brokers_mod, "_loaded_accounts", return_value=set()):
            info = await get_account_fn(controller, "ZG0790")

        assert info.api_key == _RAW_API_KEY
        assert info.client_id == _RAW_CLIENT_ID
        assert info.source_ip == _RAW_SOURCE_IP
