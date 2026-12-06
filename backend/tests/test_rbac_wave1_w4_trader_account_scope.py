"""Wave 1 / W4 — a `trader` could place a live order on ANY firm account,
not just their own `assigned_accounts`.

Confirmed gap: `orders_place.py:_ticket_validate_account` only checked that
the requested account was "loaded" (exists in the system registry). The
only trader-scoping check anywhere in the ticket/basket path was on
`strategy_id` (`_validate_ticket_strategy_scope` / `_bk_validate_strategy_scope`)
— a completely different dimension than account ownership.

Fix: a new horizontal check, `_validate_trader_account_scope` (ticket) /
`_bk_validate_account_scope` (basket), both in `orders_place.py`/
`orders_basket.py`, run ALONGSIDE the existing "account is loaded" check.
Both share one pure comparison helper, `_accounts_disallowed_for_trader`,
and one 403 builder, `_trader_account_scope_error` — both defined once in
`orders_place.py` and imported into `orders_basket.py`, so the
comparison rule itself is never duplicated.

MCP's `place_order` tool forwards into the exact same `ticket_order_handler`
(`lab.py:McpController.place_order` → `OrdersController.ticket_order.fn` →
`orders_place.ticket_order_handler`, passing the SAME `request` object
through unchanged), so it inherits the fix automatically with no MCP-side
code change — proven here with one real end-to-end test through that
chain, matching the precedent in
`test_prod_ticket_gates_halt_shadow.py::TestMcpPlaceOrderSharesTheTicketGate`.

Every role other than `trader` (`_FIRM_WIDE_ROLES` in `rbac.py`:
designated, risk, admin, partner, demo) is UNAFFECTED — this check is
trader-specific, never universal.
"""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from litestar.exceptions import HTTPException


# ──────────────────────────────────────────────────────────────────────────
# 1. `_accounts_disallowed_for_trader` — pure diff, every branch.
# ──────────────────────────────────────────────────────────────────────────

class TestAccountsDisallowedForTrader:
    def test_allowed_none_means_unrestricted(self):
        """`allowed=None` is the firm-wide-role sentinel — no account is
        ever disallowed, regardless of what's requested."""
        from backend.api.routes.orders_place import _accounts_disallowed_for_trader
        result = _accounts_disallowed_for_trader({"ZG0790", "ZJ6294"}, None)
        assert result == set()

    def test_allowed_empty_list_disallows_everything(self):
        """`allowed=[]` (a trader with NO assigned_accounts) is the
        documented fail-safe default in rbac.py — "empty = NONE". Every
        requested account is disallowed, never treated the same as
        `None`."""
        from backend.api.routes.orders_place import _accounts_disallowed_for_trader
        result = _accounts_disallowed_for_trader({"ZG0790"}, [])
        assert result == {"ZG0790"}

    def test_exact_match_allows(self):
        from backend.api.routes.orders_place import _accounts_disallowed_for_trader
        result = _accounts_disallowed_for_trader({"ZG0790"}, ["ZG0790"])
        assert result == set()

    def test_case_and_whitespace_insensitive_match(self):
        """Mirrors `admin.py:_coerce_assigned_accounts`'s own
        `.strip().upper()` normalisation of a stored assigned_accounts
        list — a DB value saved in a different case still matches."""
        from backend.api.routes.orders_place import _accounts_disallowed_for_trader
        result = _accounts_disallowed_for_trader(
            {" zg0790 "}, ["ZG0790"],
        )
        assert result == set()

    def test_partial_match_flags_only_the_disallowed_one(self):
        from backend.api.routes.orders_place import _accounts_disallowed_for_trader
        result = _accounts_disallowed_for_trader(
            {"ZG0790", "ZJ6294"}, ["ZG0790"],
        )
        assert result == {"ZJ6294"}

    def test_falsy_entries_in_allowed_are_ignored_not_wildcard(self):
        from backend.api.routes.orders_place import _accounts_disallowed_for_trader
        result = _accounts_disallowed_for_trader(
            {"ZG0790"}, [None, "", "ZJ6294"],
        )
        assert result == {"ZG0790"}


# ──────────────────────────────────────────────────────────────────────────
# 2. `_trader_account_scope_error` — the shared 403 builder.
# ──────────────────────────────────────────────────────────────────────────

class TestTraderAccountScopeError:
    def test_builds_403_naming_the_account_masked(self):
        """Unlike `_ticket_validate_account`'s "Unknown account" message
        (left correctly unmasked, per
        `TestUnknownAccountMessageLeftUnmasked` in
        `test_preflight_audit_db_account_mask_2026_12.py`, since that
        account is the caller's own UNREGISTERED raw input), the
        account reaching this function has already passed
        `_loaded_accounts()` — it's a genuine registered account code,
        and this `detail` is persisted into `audit_log.summary` /
        `mcp_audit.result_summary` — so it must be masked, same leak
        class `_ticket_record_preflight_block` was fixed for."""
        from backend.api.routes.orders_place import _trader_account_scope_error
        from backend.shared.helpers.utils import mask_account
        err = _trader_account_scope_error("ZG0790")
        assert isinstance(err, HTTPException)
        assert err.status_code == 403
        assert mask_account("ZG0790") in str(err.detail)
        assert "ZG0790" not in str(err.detail)
        assert "assigned_accounts" in str(err.detail)


# ──────────────────────────────────────────────────────────────────────────
# 3. `_validate_trader_account_scope` — the /ticket guard, direct unit
#    coverage of every branch.
# ──────────────────────────────────────────────────────────────────────────

def _request_for_role(role: str, sub: str = "trader-user") -> MagicMock:
    req = MagicMock()
    req.state = SimpleNamespace(token_payload={"role": role, "sub": sub})
    return req


@pytest.mark.asyncio
class TestValidateTraderAccountScope:
    async def test_trader_unassigned_account_raises_403(self):
        from backend.api.routes.orders_place import _validate_trader_account_scope
        from backend.shared.helpers.utils import mask_account
        request = _request_for_role("trader")
        with patch("backend.api.rbac.user_scope_for_connection",
                    new=AsyncMock(return_value=(["ZJ6294"], []))):
            with pytest.raises(HTTPException) as exc_info:
                await _validate_trader_account_scope("ZG0790", request)
        assert exc_info.value.status_code == 403
        assert mask_account("ZG0790") in str(exc_info.value.detail)
        assert "ZG0790" not in str(exc_info.value.detail)

    async def test_trader_assigned_account_proceeds(self):
        from backend.api.routes.orders_place import _validate_trader_account_scope
        request = _request_for_role("trader")
        with patch("backend.api.rbac.user_scope_for_connection",
                    new=AsyncMock(return_value=(["ZG0790"], []))):
            await _validate_trader_account_scope("ZG0790", request)  # must not raise

    async def test_trader_with_empty_assigned_accounts_is_refused_fail_safe(self):
        from backend.api.routes.orders_place import _validate_trader_account_scope
        request = _request_for_role("trader")
        with patch("backend.api.rbac.user_scope_for_connection",
                    new=AsyncMock(return_value=([], []))):
            with pytest.raises(HTTPException) as exc_info:
                await _validate_trader_account_scope("ZG0790", request)
        assert exc_info.value.status_code == 403

    @pytest.mark.parametrize("role", ["designated", "admin", "risk", "partner", "demo"])
    async def test_firm_wide_role_is_never_scoped(self, role):
        """Regression — this check is trader-specific, never universal.
        A firm-wide role may act on ANY account regardless of
        assigned_accounts contents; the scope lookup itself is skipped
        (never awaited) for these roles."""
        from backend.api.routes.orders_place import _validate_trader_account_scope
        request = _request_for_role(role)
        scope_mock = AsyncMock(return_value=([], []))
        with patch("backend.api.rbac.user_scope_for_connection", new=scope_mock):
            await _validate_trader_account_scope("ZG0790", request)  # must not raise
        scope_mock.assert_not_awaited()


# ──────────────────────────────────────────────────────────────────────────
# 4. `_bk_validate_account_scope` — the /basket guard, direct unit
#    coverage of every branch.
# ──────────────────────────────────────────────────────────────────────────

def _leg(**overrides) -> "object":
    from backend.api.schemas import BasketLeg
    base = dict(tradingsymbol="RELIANCE", exchange="NSE",
                transaction_type="BUY", quantity=1)
    base.update(overrides)
    return BasketLeg(**base)


def _basket_request(groups: list) -> "object":
    from backend.api.schemas import BasketOrderRequest
    return BasketOrderRequest(groups=groups)


@pytest.mark.asyncio
class TestBkValidateAccountScope:
    async def test_trader_unassigned_account_raises_403(self):
        from backend.api.routes.orders_basket import _bk_validate_account_scope
        from backend.api.schemas import BasketGroup
        from backend.shared.helpers.utils import mask_account
        request = _request_for_role("trader")
        data = _basket_request([BasketGroup(account="ZG0790", legs=[_leg()])])
        with patch("backend.api.routes.orders_basket.user_scope_for_connection",
                    new=AsyncMock(return_value=([], []))):
            with pytest.raises(HTTPException) as exc_info:
                await _bk_validate_account_scope(data, request)
        assert exc_info.value.status_code == 403
        assert mask_account("ZG0790") in str(exc_info.value.detail)
        assert "ZG0790" not in str(exc_info.value.detail)

    async def test_trader_assigned_account_proceeds(self):
        from backend.api.routes.orders_basket import _bk_validate_account_scope
        from backend.api.schemas import BasketGroup
        request = _request_for_role("trader")
        data = _basket_request([BasketGroup(account="ZG0790", legs=[_leg()])])
        with patch("backend.api.routes.orders_basket.user_scope_for_connection",
                    new=AsyncMock(return_value=(["ZG0790"], []))):
            await _bk_validate_account_scope(data, request)  # must not raise

    async def test_mixed_groups_one_disallowed_still_raises_whole_request(self):
        """Even when one of several groups' accounts IS assigned, any
        disallowed account in the batch rejects the WHOLE request before
        any group dispatches — same reasoning as the strategy-scope
        sibling check."""
        from backend.api.routes.orders_basket import _bk_validate_account_scope
        from backend.api.schemas import BasketGroup
        from backend.shared.helpers.utils import mask_account
        request = _request_for_role("trader")
        data = _basket_request([
            BasketGroup(account="ZG0790", legs=[_leg()]),
            BasketGroup(account="ZJ6294", legs=[_leg()]),
        ])
        with patch("backend.api.routes.orders_basket.user_scope_for_connection",
                    new=AsyncMock(return_value=(["ZG0790"], []))):
            with pytest.raises(HTTPException) as exc_info:
                await _bk_validate_account_scope(data, request)
        assert exc_info.value.status_code == 403
        assert mask_account("ZJ6294") in str(exc_info.value.detail)
        assert "ZJ6294" not in str(exc_info.value.detail)

    async def test_no_accounts_in_any_group_is_a_noop(self):
        """An empty/blank account string in every group skips the scope
        lookup entirely — matches `_bk_validate_strategy_scope`'s own
        `if not strategy_ids: return` no-op shape."""
        from backend.api.routes.orders_basket import _bk_validate_account_scope
        from backend.api.schemas import BasketGroup
        request = _request_for_role("trader")
        data = _basket_request([BasketGroup(account="", legs=[_leg()])])
        scope_mock = AsyncMock(return_value=([], []))
        with patch("backend.api.routes.orders_basket.user_scope_for_connection",
                    new=scope_mock):
            await _bk_validate_account_scope(data, request)  # must not raise
        scope_mock.assert_not_awaited()

    @pytest.mark.parametrize("role", ["designated", "admin", "risk", "partner", "demo"])
    async def test_firm_wide_role_is_never_scoped(self, role):
        from backend.api.routes.orders_basket import _bk_validate_account_scope
        from backend.api.schemas import BasketGroup
        request = _request_for_role(role)
        data = _basket_request([BasketGroup(account="ZG0790", legs=[_leg()])])
        scope_mock = AsyncMock(return_value=([], []))
        with patch("backend.api.routes.orders_basket.user_scope_for_connection",
                    new=scope_mock):
            await _bk_validate_account_scope(data, request)  # must not raise
        scope_mock.assert_not_awaited()


# ──────────────────────────────────────────────────────────────────────────
# 5. `ticket_order_handler` — end-to-end: trader is refused for an
#    unassigned account, proceeds unchanged for an assigned one, and a
#    firm-wide role is never scoped. Mirrors the mocking style already
#    established in `test_prod_ticket_gates_halt_shadow.py`
#    (`TestTicketOrderHandlerHaltShadow`) for this exact handler.
# ──────────────────────────────────────────────────────────────────────────

def _ticket_data_stub(mode: str = "live", account: str = "ZG0790"):
    return MagicMock(
        mode=mode, account=account, draft_id=None, chase=False,
        chase_aggressiveness="low", exchange="NSE", product="NRML",
        price=100.0, trigger_price=None, variety="regular",
        strategy_id=None, source="ticket",
    )


@pytest.mark.asyncio
class TestTicketOrderHandlerAccountScope:
    async def test_trader_unassigned_account_refused_before_any_further_gate(self):
        from backend.api.routes import orders_place as m
        from backend.shared.helpers.utils import mask_account

        data = _ticket_data_stub()
        request = _request_for_role("trader")

        def _must_not_be_called(*a, **kw):
            raise AssertionError(
                "no gate past account-scope validation may run when the "
                "trader's account scope check itself should have refused"
            )

        with patch.object(m, "_ticket_validate_input",
                           new=AsyncMock(return_value=("BUY", "RELIANCE", 1, 1))), \
             patch.object(m, "_ticket_validate_account", return_value="ZG0790"), \
             patch.object(m, "_ticket_enforce_lot_and_fat_finger",
                           new=AsyncMock(side_effect=_must_not_be_called)), \
             patch("backend.api.rbac.user_scope_for_connection",
                   new=AsyncMock(return_value=([], []))):
            with pytest.raises(HTTPException) as exc_info:
                await m.ticket_order_handler(data, request)

        assert exc_info.value.status_code == 403
        assert mask_account("ZG0790") in str(exc_info.value.detail)
        assert "ZG0790" not in str(exc_info.value.detail)
        assert "assigned_accounts" in str(exc_info.value.detail)

    async def test_trader_assigned_account_proceeds_to_the_next_gate(self):
        """Proceeded past the new account-scope guard — reaching (and
        being stopped by) the market-hours gate, a LATER and unrelated
        check, proves the scope check itself did not block this
        request. Same "proves dispatch ran, not a scope rejection"
        reasoning the basket sibling test already uses for an
        'unknown account' fallthrough."""
        from backend.api.routes import orders_place as m

        data = _ticket_data_stub()
        request = _request_for_role("trader")

        with patch.object(m, "_ticket_validate_input",
                           new=AsyncMock(return_value=("BUY", "RELIANCE", 1, 1))), \
             patch.object(m, "_ticket_validate_account", return_value="ZG0790"), \
             patch.object(m, "_ticket_enforce_lot_and_fat_finger", new=AsyncMock()), \
             patch.object(m, "_ticket_gate_market_hours_and_align_price",
                           new=AsyncMock(
                               side_effect=HTTPException(
                                   status_code=409, detail="market closed sentinel"))), \
             patch("backend.api.rbac.user_scope_for_connection",
                   new=AsyncMock(return_value=(["ZG0790"], []))):
            with pytest.raises(HTTPException) as exc_info:
                await m.ticket_order_handler(data, request)

        assert exc_info.value.status_code == 409
        assert "market closed sentinel" in str(exc_info.value.detail)

    @pytest.mark.parametrize("role", ["designated", "admin", "risk"])
    async def test_firm_wide_role_places_on_any_account_regression(self, role):
        """Regression — a designated/admin/risk caller must still be
        able to act on ANY loaded account, exactly as before this fix.
        (admin/risk are not actually entitled to `place_order` by the
        capability matrix, but that is enforced at the ROUTE guard
        layer, not inside this handler — see
        `test_order_placement_and_nav_rbac_2026_10_31.py`. This test
        only proves the account-SCOPE check inside the handler itself
        never blocks a firm-wide role.)"""
        from backend.api.routes import orders_place as m

        data = _ticket_data_stub()
        request = _request_for_role(role)
        scope_mock = AsyncMock(return_value=([], []))

        with patch.object(m, "_ticket_validate_input",
                           new=AsyncMock(return_value=("BUY", "RELIANCE", 1, 1))), \
             patch.object(m, "_ticket_validate_account", return_value="ZG0790"), \
             patch.object(m, "_ticket_enforce_lot_and_fat_finger", new=AsyncMock()), \
             patch.object(m, "_ticket_gate_market_hours_and_align_price",
                           new=AsyncMock(
                               side_effect=HTTPException(
                                   status_code=409, detail="market closed sentinel"))), \
             patch("backend.api.rbac.user_scope_for_connection", new=scope_mock):
            with pytest.raises(HTTPException) as exc_info:
                await m.ticket_order_handler(data, request)

        # Reached the LATER market-hours gate, never the 403 account-
        # scope refusal — proves the firm-wide role was never scoped.
        assert exc_info.value.status_code == 409
        scope_mock.assert_not_awaited()


# ──────────────────────────────────────────────────────────────────────────
# 6. `basket_order_handler` — end-to-end wiring (the function-level unit
#    tests in section 4 already cover every branch of the guard itself;
#    this proves it's genuinely wired into the real dispatch sequence).
# ──────────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
class TestBasketOrderHandlerAccountScope:
    async def test_trader_unassigned_account_refused_whole_basket(self):
        from backend.api.routes.orders_basket import basket_order_handler
        from backend.api.schemas import BasketGroup
        from backend.shared.helpers.utils import mask_account

        request = _request_for_role("trader")
        request.state = SimpleNamespace(
            is_demo=False, token_payload={"role": "trader", "sub": "trader-user"},
        )
        data = _basket_request([BasketGroup(account="ZG0790", legs=[_leg()])])

        with patch("backend.api.routes.orders_basket.user_scope_for_connection",
                   new=AsyncMock(return_value=([], []))):
            with pytest.raises(HTTPException) as exc_info:
                await basket_order_handler(data, request)

        assert exc_info.value.status_code == 403
        assert mask_account("ZG0790") in str(exc_info.value.detail)
        assert "ZG0790" not in str(exc_info.value.detail)

    async def test_trader_assigned_account_proceeds_to_dispatch(self):
        from backend.api.routes.orders_basket import basket_order_handler
        from backend.api.schemas import BasketGroup

        request = _request_for_role("trader")
        request.state = SimpleNamespace(
            is_demo=False, token_payload={"role": "trader", "sub": "trader-user"},
        )
        data = _basket_request([BasketGroup(account="ZG0790", legs=[_leg()])])

        with patch("backend.api.routes.orders_basket.user_scope_for_connection",
                   new=AsyncMock(return_value=(["ZG0790"], []))), \
             patch("backend.brokers.registry._loaded_accounts", return_value=set()):
            resp = await basket_order_handler(data, request)

        # Proceeded past the scope guard — the per-leg "unknown account"
        # error proves dispatch ran, not a scope rejection.
        assert resp.groups[0].results[0].status == "error"
        assert "unknown account" in resp.groups[0].results[0].error


# ──────────────────────────────────────────────────────────────────────────
# 7. MCP `place_order` — one real end-to-end test through the actual
#    forwarding chain (`McpController.place_order.fn` →
#    `OrdersController.ticket_order.fn` → `ticket_order_handler`),
#    proving a trader is refused for an account outside their own
#    `assigned_accounts` via the SAME code path as `/ticket`, with no
#    separate MCP-side account check anywhere. Mirrors
#    `test_prod_ticket_gates_halt_shadow.py::TestMcpPlaceOrderSharesTheTicketGate`.
# ──────────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
class TestMcpPlaceOrderInheritsAccountScope:
    async def test_mcp_place_order_refuses_trader_for_unassigned_account(self):
        from backend.api.routes import lab, orders_place as m
        from backend.api.routes.lab import McpController, PlaceOrderRequest
        from backend.shared.helpers.utils import mask_account

        ctrl = McpController(owner=None)
        data = PlaceOrderRequest(
            confirm_token="tok123", account="ZG0790",
            tradingsymbol="RELIANCE", side="BUY", quantity=1,
            mode="live", exchange="NSE",
        )
        request = _request_for_role("trader")

        def _must_not_be_called(*a, **kw):
            raise AssertionError(
                "no gate past account-scope validation may run when the "
                "MCP-forwarded trader request should have been refused"
            )

        with patch.object(lab, "_consume_token", return_value=None), \
             patch.object(lab, "_user_id", return_value=1), \
             patch.object(lab, "_res_mcp_audit", new=AsyncMock()), \
             patch.object(lab, "_res_place_telegram_ping"), \
             patch.object(m, "_ticket_validate_input",
                           new=AsyncMock(return_value=("BUY", "RELIANCE", 1, 1))), \
             patch.object(m, "_ticket_validate_account", return_value="ZG0790"), \
             patch.object(m, "_ticket_enforce_lot_and_fat_finger",
                           new=AsyncMock(side_effect=_must_not_be_called)), \
             patch("backend.api.rbac.user_scope_for_connection",
                   new=AsyncMock(return_value=([], []))):
            with pytest.raises(HTTPException) as exc_info:
                await McpController.place_order.fn(ctrl, data=data, request=request)

        assert exc_info.value.status_code == 403
        assert mask_account("ZG0790") in str(exc_info.value.detail)
        assert "ZG0790" not in str(exc_info.value.detail)
        assert "assigned_accounts" in str(exc_info.value.detail)


# ──────────────────────────────────────────────────────────────────────────
# 8. Real HTTP round trips through the actual Litestar app + the real
#    `cap_guard("place_order")` → `jwt_guard` layering. Every test above
#    hand-sets `request.state.token_payload` and calls the handler
#    directly — none of them proves the role a real guard stamps onto
#    `request.state` during Litestar's own request pipeline actually
#    reaches this check; that gap is exactly W6's failure mode (a route
#    guard that never runs, so `token_payload` is never populated and
#    every role resolves to the anonymous default). This section closes
#    it, mirroring the harness
#    `test_order_placement_and_nav_rbac_2026_10_31.py` already
#    established for this exact route pair (`async_client` +
#    `stub_connections` + `_stamping_jwt_guard`).
# ──────────────────────────────────────────────────────────────────────────

def _stamping_jwt_guard(role: str, sub: str = "trader-user"):
    async def _guard(connection, handler) -> None:
        connection.state.token_payload = {"role": role, "sub": sub, "tv": 1}
    return _guard


@pytest.mark.asyncio
class TestTicketAndBasketHttpRoundTripAccountScope:
    async def test_ticket_http_trader_unassigned_account_refused(
        self, async_client, stub_connections,
    ):
        from backend.shared.helpers.utils import mask_account

        payload = {
            "mode": "live", "side": "BUY", "tradingsymbol": "RELIANCE",
            "exchange": "NSE", "quantity": 1, "price": 100.0,
            "order_type": "LIMIT", "account": "ZG0790",
        }
        with patch.multiple(
            "backend.api.auth_guard",
            is_authenticated_request=lambda _conn: True,
            jwt_guard=_stamping_jwt_guard("trader"),
        ), patch(
            "backend.api.rbac.user_scope_for_connection",
            new=AsyncMock(return_value=([], [])),
        ):
            response = await async_client.post("/api/orders/ticket", json=payload)

        assert response.status_code == 403
        detail = response.json().get("detail", "")
        assert mask_account("ZG0790") in detail
        assert "ZG0790" not in detail
        assert "assigned_accounts" in detail

    async def test_ticket_http_trader_assigned_account_proceeds_past_scope(
        self, async_client, stub_connections,
    ):
        """The account-scope check passes (account IS in
        assigned_accounts) and the request proceeds to — and is
        stopped by — a LATER, unrelated gate (the market-hours check,
        patched to a deterministic 409 sentinel so this test never
        depends on the wall clock or a real broker call). A 409 here,
        not a 403 mentioning assigned_accounts, proves the scope check
        itself did not block this request."""
        payload = {
            "mode": "live", "side": "BUY", "tradingsymbol": "RELIANCE",
            "exchange": "NSE", "quantity": 1, "price": 100.0,
            "order_type": "LIMIT", "account": "ZG0790",
        }
        with patch.multiple(
            "backend.api.auth_guard",
            is_authenticated_request=lambda _conn: True,
            jwt_guard=_stamping_jwt_guard("trader"),
        ), patch(
            "backend.api.rbac.user_scope_for_connection",
            new=AsyncMock(return_value=(["ZG0790"], [])),
        ), patch(
            "backend.api.routes.orders_place._ticket_gate_market_hours_and_align_price",
            new=AsyncMock(side_effect=HTTPException(
                status_code=409, detail="market closed sentinel")),
        ):
            response = await async_client.post("/api/orders/ticket", json=payload)

        assert response.status_code == 409
        assert "market closed sentinel" in response.json().get("detail", "")

    async def test_basket_http_trader_unassigned_account_refused(
        self, async_client, stub_connections,
    ):
        from backend.shared.helpers.utils import mask_account

        payload = {
            "groups": [{
                "account": "ZG0790",
                "legs": [{
                    "tradingsymbol": "RELIANCE", "exchange": "NSE",
                    "transaction_type": "BUY", "quantity": 1,
                }],
            }],
        }
        with patch.multiple(
            "backend.api.auth_guard",
            is_authenticated_request=lambda _conn: True,
            jwt_guard=_stamping_jwt_guard("trader"),
        ), patch(
            "backend.api.routes.orders_basket.user_scope_for_connection",
            new=AsyncMock(return_value=([], [])),
        ):
            response = await async_client.post("/api/orders/basket", json=payload)

        assert response.status_code == 403
        detail = response.json().get("detail", "")
        assert mask_account("ZG0790") in detail
        assert "ZG0790" not in detail
        assert "assigned_accounts" in detail
