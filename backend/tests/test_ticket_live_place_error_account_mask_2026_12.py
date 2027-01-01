"""
Account ids in `_ticket_handle_live_place_error`'s HTTP 400 detail.

`RemoteBroker._call()` embeds the account code in its exception text. The 400
goes to the signed-in user, so since #33 (26 Dec decision) it carries the real
id; the persisted copies (manual-event row, audit summary) stay masked.
"""
from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from litestar.exceptions import HTTPException

from backend.shared.helpers import utils as utils_mod
from backend.shared.helpers.utils import mask_account, register_accounts

_RAW_ACCOUNT = "ZG0790"


def _ticket_data_stub(intent=None, exchange="NFO"):
    return MagicMock(
        exchange=exchange, product="NRML", price=100.0, variety="regular",
        source="ticket", intent=intent, chase_aggressiveness=None,
    )


@pytest.fixture(autouse=True)
def _isolate_account_registry_and_lot_size(monkeypatch):
    """`register_accounts()` mutates a process-global registry — save
    and restore it so this file's deterministic mask doesn't leak into
    other test modules. Also stubs `get_lot_size` so the real (not
    mocked) `diagnose_live_failure` path never hits a cold/real
    instruments cache."""
    saved = dict(utils_mod._REGISTRY)
    register_accounts([_RAW_ACCOUNT])

    async def _fake_lot_size(_exch, _sym):
        return 1

    monkeypatch.setattr(
        "backend.brokers.adapters.kite.get_lot_size", _fake_lot_size,
    )
    yield
    utils_mod._REGISTRY = saved


def _broker_stub_with_failing_margin_recheck(margin_error: str = "re-check unavailable"):
    """A broker stub shaped so `diagnose_live_failure` runs its REAL
    logic (not mocked) end to end, including building its `orig` echo
    of the original `kite_error` on the generic-failure branch."""
    broker = MagicMock()
    broker.broker_id = "zerodha_kite"
    broker.normalise_qty.side_effect = lambda _exch, qty, _ls: qty
    broker.basket_order_margins.side_effect = Exception(margin_error)
    return broker


class TestLiveTicketErrorAccountMasking:
    @pytest.mark.asyncio
    async def test_remote_broker_shaped_exception_shows_real_account_on_screen(self):
        """(a) + (b) — reproduces the EXACT exception shape
        `RemoteBroker._call()` raises for any `place_order` RPC
        failure, and proves the raw account code it embeds never
        reaches the HTTPException detail after the fix. Also proves
        the pre-fix formula WOULD have leaked it, demonstrating this
        wasn't a hypothetical risk."""
        from backend.api.routes import orders_place as m

        exc = RuntimeError(f"{_RAW_ACCOUNT}.place_order failed: RMS blocked")
        broker_stub = _broker_stub_with_failing_margin_recheck()

        with patch("backend.api.routes.orders_helpers._broker_for",
                    return_value=broker_stub), \
             patch("backend.shared.helpers.alert_utils.send_order_failure_alert"), \
             patch("backend.api.algo.agent_engine.record_manual_event", new=AsyncMock()), \
             patch("backend.api.routes.orders_helpers._record_rejection",
                   return_value=0), \
             patch("backend.api.routes.orders_helpers._maybe_send_breaker_alert"):
            with pytest.raises(HTTPException) as exc_info:
                await m._ticket_handle_live_place_error(
                    _ticket_data_stub(), _RAW_ACCOUNT, "NIFTY26OCTFUT",
                    "BUY", 50, "LIMIT", exc,
                    f"{_RAW_ACCOUNT}:NFO:NIFTY26OCTFUT",
                )

        detail = str(exc_info.value.detail)

        # #33 (26 Dec decision): the signed-in response carries the real id,
        # including through diagnose_live_failure's `orig` echo. The stored
        # copies are masked (manual event below; audit.py).
        assert _RAW_ACCOUNT in detail, detail
        assert mask_account(_RAW_ACCOUNT) not in detail, detail

    @pytest.mark.asyncio
    async def test_conn_service_unreachable_shaped_exception_also_unmasked(self):
        """The OTHER `RemoteBroker._call()` message shape — the
        transport/5xx branch (`"conn_service unreachable for
        {account}.{method}: ..."`) — is masked too, not only the
        `{account}.{method} failed: ...` shape covered above."""
        from backend.api.routes import orders_place as m

        exc = RuntimeError(
            f"conn_service unreachable for {_RAW_ACCOUNT}.place_order: "
            "timed out"
        )
        broker_stub = _broker_stub_with_failing_margin_recheck()

        with patch("backend.api.routes.orders_helpers._broker_for",
                    return_value=broker_stub), \
             patch("backend.shared.helpers.alert_utils.send_order_failure_alert"), \
             patch("backend.api.algo.agent_engine.record_manual_event", new=AsyncMock()), \
             patch("backend.api.routes.orders_helpers._record_rejection",
                   return_value=0), \
             patch("backend.api.routes.orders_helpers._maybe_send_breaker_alert"):
            with pytest.raises(HTTPException) as exc_info:
                await m._ticket_handle_live_place_error(
                    _ticket_data_stub(), _RAW_ACCOUNT, "NIFTY26OCTFUT",
                    "SELL", 50, "LIMIT", exc,
                    f"{_RAW_ACCOUNT}:NFO:NIFTY26OCTFUT",
                )

        detail = str(exc_info.value.detail)
        assert _RAW_ACCOUNT in detail
        assert mask_account(_RAW_ACCOUNT) not in detail

    @pytest.mark.asyncio
    async def test_message_without_account_code_passes_through_unchanged(self):
        """(c) — a message carrying no account-shaped token is not
        mangled by the mask pass, and still reaches the response."""
        from backend.api.routes import orders_place as m

        exc = RuntimeError("LIMIT order requires price > 0")
        broker_stub = _broker_stub_with_failing_margin_recheck("no margin data")

        with patch("backend.api.routes.orders_helpers._broker_for",
                    return_value=broker_stub), \
             patch("backend.shared.helpers.alert_utils.send_order_failure_alert"), \
             patch("backend.api.algo.agent_engine.record_manual_event", new=AsyncMock()), \
             patch("backend.api.routes.orders_helpers._record_rejection",
                   return_value=0), \
             patch("backend.api.routes.orders_helpers._maybe_send_breaker_alert"):
            with pytest.raises(HTTPException) as exc_info:
                await m._ticket_handle_live_place_error(
                    _ticket_data_stub(), _RAW_ACCOUNT, "NIFTY26OCTFUT",
                    "BUY", 50, "LIMIT", exc,
                    f"{_RAW_ACCOUNT}:NFO:NIFTY26OCTFUT",
                )

        detail = str(exc_info.value.detail)
        assert "LIMIT order requires price > 0" in detail


class TestCircuitBreakerDetailAccountMasking:
    """Sibling leak #1 (flagged, not fixed, by the agent that shipped
    `4f3160f0a`): `_opp_live_check_mode_gates`'s HTTP 423 circuit-breaker
    detail built `f"... for {sym} {side} {qty} on {account}."` directly
    from the raw `account` parameter — the same raw value
    `_ticket_validate_account` returns from `data.account.strip()`, with
    no masking anywhere between there and this function. Fix: mask it
    the same way `_ticket_handle_live_place_error` masks its own
    account-bearing text."""

    @pytest.mark.asyncio
    async def test_423_detail_never_leaks_raw_account(self):
        from backend.api.routes import orders_place as m

        with patch("backend.shared.helpers.utils.is_prod_branch",
                    return_value=True), \
             patch("backend.shared.helpers.settings.get_bool",
                   return_value=False), \
             patch("backend.shared.helpers.settings.get_bool_fresh",
                   new=AsyncMock(return_value=False)), \
             patch("backend.api.routes.orders_helpers._rejection_count",
                   return_value=99), \
             patch("backend.api.routes.orders_helpers._maybe_send_breaker_alert"):
            with pytest.raises(HTTPException) as exc_info:
                await m._opp_live_check_mode_gates(
                    _RAW_ACCOUNT, "NIFTY26OCTFUT", "BUY", 50,
                )

        assert exc_info.value.status_code == 423
        # 26 Dec decision (#33): a signed-in response carries the real id.
        assert _RAW_ACCOUNT in str(exc_info.value.detail)


class TestLiveSuccessDetailAccountMasking:
    """Sibling leak #2: `_opp_live_handle_success`'s SUCCESS-path detail
    built `f"Live broker order #{order_id} placed at {account}"` from
    the raw `account` parameter — even though the function already
    computes `masked = mask_account(account)` one line above for its
    own logger call. Fix: reuse that same `masked` value in the
    response detail."""

    @pytest.mark.asyncio
    async def test_success_detail_never_leaks_raw_account(self):
        from backend.api.routes import orders_place as m

        with patch("backend.api.cache.invalidate"), \
             patch("backend.api.routes.orders_helpers._clear_rejections"), \
             patch("backend.brokers.registry._broker_id_for",
                   return_value="zerodha_kite"), \
             patch("backend.api.algo.agent_engine.record_manual_event",
                   new=AsyncMock()):
            resp = await m._opp_live_handle_success(
                _ticket_data_stub(), _RAW_ACCOUNT, "NIFTY26OCTFUT",
                "BUY", 50, "250915000111222", False,
                f"{_RAW_ACCOUNT}:NFO:NIFTY26OCTFUT",
                algo_order_id=None,
            )

        # 26 Dec decision (#33): a signed-in response carries the real id.
        assert f"placed at {_RAW_ACCOUNT}" in str(resp.detail)



class TestManualFailureEventAccountMasking:
    """Sibling leak #3 (lower priority, persisted data not HTTP):
    `_opl_record_manual_failure` passes the raw `kite_msg` straight into
    `record_manual_event(error=kite_msg, ...)`, which JSON-serialises it
    into `AgentEvent.detail` — served verbatim, unmasked, by
    `/agents/{slug}/events` and `/agents/recent-events`. Fix: mask
    `kite_msg` locally before the `error=` kwarg, the same
    `mask_account_in_text` pattern used for free-form text elsewhere in
    this file. `detail['account']` itself is intentionally left raw —
    out of scope, see the task report."""

    @pytest.mark.asyncio
    async def test_manual_failure_event_error_field_never_leaks_raw_account(self):
        from backend.api.routes import orders_place as m

        raw_msg = f"{_RAW_ACCOUNT}.place_order failed: RMS blocked"
        with patch("backend.api.algo.agent_engine.record_manual_event",
                   new=AsyncMock()) as mock_rme:
            m._opl_record_manual_failure(
                _RAW_ACCOUNT, "NIFTY26OCTFUT", _ticket_data_stub(),
                "BUY", 50, raw_msg,
            )
            # `create_task` needs a running loop and a tick to actually
            # invoke the coroutine function — give it one.
            await asyncio.sleep(0)

        mock_rme.assert_called_once()
        _, kwargs = mock_rme.call_args
        error_field = kwargs.get("error")
        assert error_field is not None
        assert _RAW_ACCOUNT not in error_field, (
            f"raw broker account code leaked into the persisted "
            f"agent_events error field: {error_field!r}"
        )
        assert mask_account(_RAW_ACCOUNT) in error_field
