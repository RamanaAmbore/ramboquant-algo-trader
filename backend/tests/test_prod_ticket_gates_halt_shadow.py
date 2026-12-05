"""Sprint 5 (execution-mode rework) — manual ticket/basket/MCP honour
HALT and SHADOW.

Sprint 4 added `execution.halt_live_trading` (the prod kill switch) and
wired it into `actions._resolve_mode()` — the AGENT-dispatch path. This
sprint closes the SEPARATE manual-order-placement path, which never
read that flag at all, and also fixes a pre-existing P1: switching into
SHADOW mode sets `execution.paper_trading_mode=false`, so a manual
`mode="live"` ticket submitted while shadow was "on" reached the real
broker — `_opp_live_check_mode_gates` never checked
`execution.shadow_mode` at all.

Covers:
  1. `_opp_live_check_mode_gates` — direct unit coverage of every flag
     combination (halt/shadow/paper_trading_mode × prod/non-prod), in
     the precedence order the gate itself checks them.
  2. `ticket_order_handler` — end-to-end: a `mode="live"` ticket is
     blocked under halt and under shadow; a `mode="paper"` ticket never
     even reaches the live gate, so halt cannot touch it (halt only
     gates `mode="live"` requests — a paper ticket is harmless
     regardless of the kill switch).
  3. MCP `place_order` (`McpController`) — confirms it reaches the
     IDENTICAL 403 as the `/ticket` route under halt, because it shares
     the same `ticket_order_handler` → `_ticket_place_live` →
     `_opp_live_check_mode_gates` pipeline (no separate MCP-side gate
     was written, per the background note in the sprint brief).
  4. `basket_order_handler` / `_bk_resolve_effective_mode` — the WHOLE
     basket is refused under halt (not degraded to paper per-leg); a
     clean basket (`execution.active_session` not covered here) is
     unaffected. Every `_bk_resolve_effective_mode` branch combination
     is covered directly in
     `test_basket_mode_sim_replay_safety_2026_11_05.py`
     (`TestBkResolveEffectiveModeHalt`) — not duplicated here.

Frontend (OrderTicket.svelte / SymbolPanel.svelte no-longer-silently-
remapping 'halt' to 'paper') is covered by
`frontend/e2e/order_ticket_halt_mode.spec.js` — no Vitest unit test for
the normaliser itself, since its logic lives inline in the .svelte
component and this repo has no Svelte-component-testing harness
(@testing-library/svelte is not a dependency); extracting it into a
standalone pure-JS module to unit-test in isolation would be a larger
refactor than this sprint's scope.
"""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from litestar.exceptions import HTTPException


# ─────────────────────────────────────────────────────────────────────────
# 1. _opp_live_check_mode_gates — direct unit coverage, every branch
# ─────────────────────────────────────────────────────────────────────────

class TestOppLiveCheckModeGates:
    """Precedence order, confirmed from the function's own body: branch
    check → HALT → SHADOW → paper_trading_mode → circuit breaker. Each
    test patches `get_bool_fresh`/`get_bool` directly (the Sprint-4
    precedent in `test_halt_live_trading_switch.py`) rather than
    exercising a real DB round-trip."""

    @pytest.mark.asyncio
    async def test_not_prod_branch_rejects_before_any_flag_is_even_read(self):
        from backend.api.routes import orders_place as m

        fresh_mock = AsyncMock(return_value=True)  # would also block if read
        with patch("backend.shared.helpers.utils.is_prod_branch", return_value=False), \
             patch("backend.shared.helpers.settings.get_bool_fresh", fresh_mock), \
             patch("backend.shared.helpers.settings.get_bool", return_value=True):
            with pytest.raises(HTTPException) as exc_info:
                await m._opp_live_check_mode_gates("ZG0790", "SYM", "BUY", 1)

        assert exc_info.value.status_code == 403
        assert "non-prod" in str(exc_info.value.detail)
        # The branch check is a hard 403 before the halt flag is ever
        # consulted — confirmed, not assumed.
        fresh_mock.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_halt_true_on_prod_rejects_with_halt_message(self):
        from backend.api.routes import orders_place as m

        with patch("backend.shared.helpers.utils.is_prod_branch", return_value=True), \
             patch("backend.shared.helpers.settings.get_bool_fresh",
                   new=AsyncMock(return_value=True)), \
             patch("backend.shared.helpers.settings.get_bool", return_value=False):
            with pytest.raises(HTTPException) as exc_info:
                await m._opp_live_check_mode_gates("ZG0790", "SYM", "BUY", 1)

        assert exc_info.value.status_code == 403
        assert "LIVE halted" in str(exc_info.value.detail)
        assert "HALT" in str(exc_info.value.detail)

    @pytest.mark.asyncio
    async def test_halt_true_wins_over_shadow_and_paper_trading_mode_too(self):
        """HALT is checked FIRST — even when shadow AND
        paper_trading_mode are ALSO on, the operator sees the HALT
        message, not one of the other two. `get_bool` here stands in
        for BOTH `execution.shadow_mode` and `execution.paper_trading_mode`
        (the gate reads the same cached helper for both keys with no
        way to tell them apart from the mock's perspective) — the point
        of this test is purely that execution never reaches either of
        those checks once halt has already raised."""
        from backend.api.routes import orders_place as m

        with patch("backend.shared.helpers.utils.is_prod_branch", return_value=True), \
             patch("backend.shared.helpers.settings.get_bool_fresh",
                   new=AsyncMock(return_value=True)), \
             patch("backend.shared.helpers.settings.get_bool", return_value=True):
            with pytest.raises(HTTPException) as exc_info:
                await m._opp_live_check_mode_gates("ZG0790", "SYM", "BUY", 1)

        assert "LIVE halted" in str(exc_info.value.detail)

    @pytest.mark.asyncio
    async def test_shadow_true_halt_false_on_prod_rejects_with_shadow_message(self):
        """THE shadow P1 fix — closes the pre-existing gap where
        `set_mode('shadow')` writes `paper_trading_mode=false`, so a
        manual live ticket submitted while shadow was 'on' reached the
        real broker because this gate never checked
        `execution.shadow_mode` at all."""
        from backend.api.routes import orders_place as m

        with patch("backend.shared.helpers.utils.is_prod_branch", return_value=True), \
             patch("backend.shared.helpers.settings.get_bool_fresh",
                   new=AsyncMock(return_value=False)), \
             patch("backend.shared.helpers.settings.get_bool",
                   side_effect=lambda key, default=False: key == "execution.shadow_mode"):
            with pytest.raises(HTTPException) as exc_info:
                await m._opp_live_check_mode_gates("ZG0790", "SYM", "BUY", 1)

        assert exc_info.value.status_code == 403
        assert "SHADOW" in str(exc_info.value.detail)

    @pytest.mark.asyncio
    async def test_shadow_false_paper_trading_mode_true_on_prod_rejects_with_pre_existing_message(self):
        """Regression guard — the pre-existing `paper_trading_mode`
        check (unchanged by this sprint) still fires on its own, with
        its own pre-existing message, when halt/shadow are both off."""
        from backend.api.routes import orders_place as m

        with patch("backend.shared.helpers.utils.is_prod_branch", return_value=True), \
             patch("backend.shared.helpers.settings.get_bool_fresh",
                   new=AsyncMock(return_value=False)), \
             patch("backend.shared.helpers.settings.get_bool",
                   side_effect=lambda key, default=False: key == "execution.paper_trading_mode"):
            with pytest.raises(HTTPException) as exc_info:
                await m._opp_live_check_mode_gates("ZG0790", "SYM", "BUY", 1)

        assert exc_info.value.status_code == 403
        assert "paper_trading_mode is ON" in str(exc_info.value.detail)

    @pytest.mark.asyncio
    async def test_all_flags_false_on_prod_reaches_the_real_handler(self):
        """THE regression guard: a genuinely clean live ticket (every
        gate off, on prod) must still pass straight through to the
        circuit-breaker key computation — the new checks must never
        block a clean request."""
        from backend.api.routes import orders_place as m

        with patch("backend.shared.helpers.utils.is_prod_branch", return_value=True), \
             patch("backend.shared.helpers.settings.get_bool_fresh",
                   new=AsyncMock(return_value=False)), \
             patch("backend.shared.helpers.settings.get_bool", return_value=False), \
             patch("backend.api.routes.orders_helpers._rejection_count",
                   return_value=0):
            bk_key = await m._opp_live_check_mode_gates("ZG0790", "SYM", "BUY", 1)

        assert bk_key  # a real rejection-tracker key, not an exception


# ─────────────────────────────────────────────────────────────────────────
# 2. ticket_order_handler — end-to-end: live blocked, paper unaffected
# ─────────────────────────────────────────────────────────────────────────

def _ticket_data_stub(mode: str):
    return MagicMock(
        mode=mode, draft_id=None, chase=False, chase_aggressiveness="low",
        exchange="NFO", product="NRML", price=100.0, trigger_price=None,
        variety="regular", strategy_id=None, source="ticket",
    )


class TestTicketOrderHandlerHaltShadow:
    @pytest.mark.asyncio
    async def test_live_mode_ticket_blocked_under_halt(self):
        from backend.api.routes import orders_place as m

        data = _ticket_data_stub("live")
        request = MagicMock()

        with patch.object(m, "_ticket_validate_input",
                           new=AsyncMock(return_value=("BUY", "NIFTY25JUL24000CE", 50, 50))), \
             patch.object(m, "_ticket_validate_account", return_value="ZG0790"), \
             patch.object(m, "_ticket_enforce_lot_and_fat_finger", new=AsyncMock()), \
             patch.object(m, "_ticket_gate_market_hours_and_align_price", new=AsyncMock()), \
             patch("backend.shared.helpers.utils.is_prod_branch", return_value=True), \
             patch("backend.shared.helpers.settings.get_bool_fresh",
                   new=AsyncMock(return_value=True)), \
             patch("backend.shared.helpers.settings.get_bool", return_value=False):
            with pytest.raises(HTTPException) as exc_info:
                await m.ticket_order_handler(data, request)

        assert exc_info.value.status_code == 403
        assert "LIVE halted" in str(exc_info.value.detail)

    @pytest.mark.asyncio
    async def test_live_mode_ticket_blocked_under_shadow(self):
        from backend.api.routes import orders_place as m

        data = _ticket_data_stub("live")
        request = MagicMock()

        with patch.object(m, "_ticket_validate_input",
                           new=AsyncMock(return_value=("BUY", "NIFTY25JUL24000CE", 50, 50))), \
             patch.object(m, "_ticket_validate_account", return_value="ZG0790"), \
             patch.object(m, "_ticket_enforce_lot_and_fat_finger", new=AsyncMock()), \
             patch.object(m, "_ticket_gate_market_hours_and_align_price", new=AsyncMock()), \
             patch("backend.shared.helpers.utils.is_prod_branch", return_value=True), \
             patch("backend.shared.helpers.settings.get_bool_fresh",
                   new=AsyncMock(return_value=False)), \
             patch("backend.shared.helpers.settings.get_bool",
                   side_effect=lambda key, default=False: key == "execution.shadow_mode"):
            with pytest.raises(HTTPException) as exc_info:
                await m.ticket_order_handler(data, request)

        assert exc_info.value.status_code == 403
        assert "SHADOW" in str(exc_info.value.detail)

    @pytest.mark.asyncio
    async def test_paper_mode_ticket_rejected_outright_on_prod(self):
        """Sprint 6 (D1/OD-1) superseded this test's original scenario:
        before this sprint, a `mode='paper'` ticket on prod routed
        straight to `_ticket_place_paper`, bypassing the live gate
        entirely (HALT had no effect on it, since HALT only ever gated
        `mode='live'`). Prod has no paper destination any more at all
        — `_ticket_reject_non_live_on_prod` now refuses it OUTRIGHT
        with 403, before EITHER `_opp_live_check_mode_gates` or
        `_ticket_place_paper` is ever reached. Asserted structurally
        (both are mocked to raise AssertionError if ever called)."""
        from backend.api.routes import orders_place as m

        data = _ticket_data_stub("paper")
        request = MagicMock()

        def _must_not_be_called(*a, **kw):
            raise AssertionError(
                "neither _opp_live_check_mode_gates nor _ticket_place_paper "
                "may be called for a paper-mode ticket on prod"
            )

        with patch.object(m, "_ticket_validate_input",
                           new=AsyncMock(side_effect=_must_not_be_called)), \
             patch.object(m, "_opp_live_check_mode_gates",
                           new=AsyncMock(side_effect=_must_not_be_called)), \
             patch.object(m, "_ticket_place_paper",
                           new=AsyncMock(side_effect=_must_not_be_called)) as mock_paper, \
             patch("backend.shared.helpers.utils.is_prod_branch", return_value=True):
            with pytest.raises(HTTPException) as exc_info:
                await m.ticket_order_handler(data, request)

        assert exc_info.value.status_code == 403
        mock_paper.assert_not_called()

    @pytest.mark.asyncio
    async def test_paper_mode_ticket_still_works_on_dev(self):
        """Dev regression guard — the exact pre-Sprint-6 scenario
        (`mode='paper'` reaches `_ticket_place_paper` directly, never
        the live gate) must be completely unaffected on dev."""
        from backend.api.routes import orders_place as m

        data = _ticket_data_stub("paper")
        request = MagicMock()

        def _must_not_be_called(*a, **kw):
            raise AssertionError(
                "_opp_live_check_mode_gates must never be called for a "
                "paper-mode ticket"
            )

        fake_paper_response = MagicMock(order_id="42", mode="paper",
                                         status="OPEN", detail="paper placed")

        with patch.object(m, "_ticket_validate_input",
                           new=AsyncMock(return_value=("BUY", "NIFTY25JUL24000CE", 50, 50))), \
             patch.object(m, "_ticket_validate_account", return_value="ZG0790"), \
             patch.object(m, "_ticket_enforce_lot_and_fat_finger", new=AsyncMock()), \
             patch.object(m, "_ticket_gate_market_hours_and_align_price", new=AsyncMock()), \
             patch.object(m, "_opp_live_check_mode_gates",
                           new=AsyncMock(side_effect=_must_not_be_called)), \
             patch.object(m, "_ticket_place_paper",
                           new=AsyncMock(return_value=fake_paper_response)) as mock_paper, \
             patch("backend.shared.helpers.utils.is_prod_branch", return_value=False), \
             patch("backend.shared.helpers.settings.get_bool_fresh",
                   new=AsyncMock(return_value=True)), \
             patch("backend.shared.helpers.settings.get_bool", return_value=False):
            resp = await m.ticket_order_handler(data, request)

        mock_paper.assert_awaited_once()
        assert resp is fake_paper_response


# ─────────────────────────────────────────────────────────────────────────
# 3. MCP place_order — shares the exact same pipeline, confirmed live
# ─────────────────────────────────────────────────────────────────────────

class TestMcpPlaceOrderSharesTheTicketGate:
    @pytest.mark.asyncio
    async def test_mcp_place_order_reaches_the_same_403_under_halt(self):
        """Drives the REAL (unmocked) `_opp_live_check_mode_gates` all
        the way from `McpController.place_order` down through
        `ticket_order_handler` → `_ticket_place_live` — proving the two
        surfaces genuinely share one gate rather than each having its
        own (there is no separate MCP-side halt check anywhere)."""
        from backend.api.routes import lab, orders_place as m
        from backend.api.routes.lab import McpController, PlaceOrderRequest

        ctrl = McpController(owner=None)
        data = PlaceOrderRequest(
            confirm_token="tok123", account="ZG0790",
            tradingsymbol="NIFTY25JUL24000CE", side="BUY", quantity=50,
            mode="live",
        )
        request = MagicMock()

        with patch.object(lab, "_consume_token", return_value=None), \
             patch.object(lab, "_user_id", return_value=1), \
             patch.object(lab, "_res_mcp_audit", new=AsyncMock()), \
             patch.object(lab, "_res_place_telegram_ping"), \
             patch.object(m, "_ticket_validate_input",
                           new=AsyncMock(return_value=("BUY", "NIFTY25JUL24000CE", 50, 50))), \
             patch.object(m, "_ticket_validate_account", return_value="ZG0790"), \
             patch.object(m, "_ticket_enforce_lot_and_fat_finger", new=AsyncMock()), \
             patch.object(m, "_ticket_gate_market_hours_and_align_price", new=AsyncMock()), \
             patch("backend.shared.helpers.utils.is_prod_branch", return_value=True), \
             patch("backend.shared.helpers.settings.get_bool_fresh",
                   new=AsyncMock(return_value=True)), \
             patch("backend.shared.helpers.settings.get_bool", return_value=False):
            with pytest.raises(HTTPException) as exc_info:
                await McpController.place_order.fn(ctrl, data=data, request=request)

        assert exc_info.value.status_code == 403
        assert "LIVE halted" in str(exc_info.value.detail)


# ─────────────────────────────────────────────────────────────────────────
# 4. basket_order_handler — the WHOLE basket is refused under halt
# ─────────────────────────────────────────────────────────────────────────

class TestBasketOrderHandlerHalt:
    @pytest.mark.asyncio
    async def test_whole_basket_rejected_under_halt_on_prod(self):
        """No broker/account mocking is needed — the halt check in
        `basket_order_handler` fires before any account/broker
        resolution (right after the deliberately-empty strategy-scope
        check), so a bare request is enough to exercise it."""
        from backend.api.routes.orders_basket import basket_order_handler
        from backend.api.schemas import BasketOrderRequest, BasketGroup, BasketLeg

        leg = BasketLeg(
            tradingsymbol="RELIANCE", exchange="NSE",
            transaction_type="BUY", quantity=1, order_type="MARKET",
        )
        data = BasketOrderRequest(
            groups=[BasketGroup(account="TEST001", legs=[leg])],
            mode="live",
        )
        request = MagicMock()
        request.state = SimpleNamespace(is_demo=False)

        with patch("backend.shared.helpers.utils.is_prod_branch", return_value=True), \
             patch("backend.shared.helpers.settings.get_bool", return_value=False), \
             patch("backend.shared.helpers.settings.get_bool_fresh",
                   new=AsyncMock(return_value=True)):
            with pytest.raises(HTTPException) as exc_info:
                await basket_order_handler(data, request)

        assert exc_info.value.status_code == 403
        assert "HALT" in str(exc_info.value.detail)

    @pytest.mark.asyncio
    async def test_whole_basket_rejected_under_halt_even_with_client_mode_paper(self):
        """HALT refuses the basket outright regardless of the client's
        own requested mode — it is never degraded to a per-leg paper
        dispatch, unlike shadow/paper_trading_mode."""
        from backend.api.routes.orders_basket import basket_order_handler
        from backend.api.schemas import BasketOrderRequest, BasketGroup, BasketLeg

        leg = BasketLeg(
            tradingsymbol="RELIANCE", exchange="NSE",
            transaction_type="BUY", quantity=1, order_type="MARKET",
        )
        data = BasketOrderRequest(
            groups=[BasketGroup(account="TEST001", legs=[leg])],
            mode="paper",
        )
        request = MagicMock()
        request.state = SimpleNamespace(is_demo=False)

        with patch("backend.shared.helpers.utils.is_prod_branch", return_value=True), \
             patch("backend.shared.helpers.settings.get_bool", return_value=False), \
             patch("backend.shared.helpers.settings.get_bool_fresh",
                   new=AsyncMock(return_value=True)):
            with pytest.raises(HTTPException) as exc_info:
                await basket_order_handler(data, request)

        assert exc_info.value.status_code == 403

    @pytest.mark.asyncio
    async def test_basket_not_rejected_under_halt_false(self):
        """Regression guard — with halt off, the strategy-scope-empty
        early return plus the mocked account/broker machinery lets a
        clean basket reach `placeBasket`'s real dispatch instead of
        raising. Reuses the exact fixture/mocking shape already proven
        in `test_basket_mode_sim_replay_safety_2026_11_05.py`."""
        from backend.api.routes.orders_basket import basket_order_handler
        from backend.api.schemas import BasketOrderRequest, BasketGroup, BasketLeg

        leg = BasketLeg(
            tradingsymbol="RELIANCE", exchange="NSE",
            transaction_type="BUY", quantity=1, order_type="MARKET",
        )
        data = BasketOrderRequest(
            groups=[BasketGroup(account="TEST001", legs=[leg])],
            mode="live",
        )
        request = MagicMock()
        request.state = SimpleNamespace(is_demo=False)

        mock_broker = MagicMock()
        mock_broker.place_order = AsyncMock(return_value="OID1")
        mock_broker.translate_qty = MagicMock(side_effect=lambda exch, qty, ls: qty)
        mock_broker.basket_order_margins = MagicMock(return_value=[])

        class _FakeSession:
            _next_id = 2000

            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc):
                return False

            def add(self, obj):
                if getattr(obj, "id", None) is None:
                    obj.id = _FakeSession._next_id
                    _FakeSession._next_id += 1

            async def commit(self):
                pass

            async def execute(self, stmt):
                return MagicMock()

        async def _fake_get_lot_size(exch, sym):
            return 1

        with patch("backend.api.routes.orders_basket.is_admin_request", return_value=True), \
             patch("backend.api.routes.orders_basket._broker_for", return_value=mock_broker), \
             patch("backend.brokers.registry._loaded_accounts", return_value=["TEST001"]), \
             patch("backend.api.routes.orders_basket._resolve_target_pct", return_value=0.0), \
             patch("backend.brokers.adapters.kite.get_lot_size", new=_fake_get_lot_size), \
             patch("backend.api.algo.actions.run_preflight", new=AsyncMock(return_value={"ok": True, "blocked": []})), \
             patch("backend.api.algo.agent_engine._symbol_exchange_open", return_value=True), \
             patch("backend.api.algo.agent_engine._build_now_ctx", return_value=MagicMock()), \
             patch("backend.shared.helpers.utils.is_prod_branch", return_value=True), \
             patch("backend.shared.helpers.settings.get_bool", return_value=False), \
             patch("backend.shared.helpers.settings.get_bool_fresh",
                   new=AsyncMock(return_value=False)), \
             patch("backend.api.database.async_session", side_effect=lambda: _FakeSession()):
            await basket_order_handler(data, request)

        mock_broker.place_order.assert_called_once()
