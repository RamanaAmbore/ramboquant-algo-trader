"""
F6 (audit-1, 2026-12) — HALT must block a quantity-INCREASING manual
modify of a LIVE order, the same way the ticket/basket halt gates
already block a brand-new live order.

`PUT /api/orders/{order_id}` (`OrdersController.modify_order`,
backend/api/routes/orders.py) checked the dev-lockdown guard
(`_refuse_broker_mutation_on_dev`) but never read
`execution.halt_live_trading` at all — a resize-UP of a live order
reached the broker even while HALT was engaged on prod. The MCP
`modify_order` tool (`lab.py:_mcp_modify_live`) calls
`OrdersController.modify_order.fn` directly, so it inherits the same
gap (and, after this fix, the same fix) with no separate edit.

Covers:
  - A quantity-INCREASING modify of a LIVE order with HALT on is
    refused (403), and the broker is never called.
  - The identical increase with HALT off is an unchanged regression —
    broker IS called.
  - A quantity-DECREASING modify with HALT on still succeeds (NOT
    gated) — the critical scoping proof.
  - A price-only modify (quantity unchanged/absent) with HALT on still
    succeeds — the new helper is never even invoked.
  - The pre-existing dev-lockdown guard still refuses a dev caller's
    modify of a live order, unaffected by this change (regression),
    and never reaches the new halt helper at all on dev.
  - A modify of a non-live-mode row (`mode='paper'`) is never gated by
    HALT regardless of quantity direction — confirms correct scoping.
  - MCP's `modify_order` route (`_mcp_modify_live`) inherits the same
    gate through the real call chain, not just by inspection.
  - Dedicated branch coverage for `_mo_refuse_halt_on_qty_increase`
    itself: equal-quantity, missing row, DB-lookup failure,
    malformed/None `quantity` on the row, and case-insensitive `mode`
    matching.
"""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from litestar.exceptions import HTTPException

pytestmark = pytest.mark.asyncio


def _mock_request(is_demo: bool = False):
    return SimpleNamespace(state=SimpleNamespace(is_demo=is_demo))


def _make_ctrl():
    from backend.api.routes.orders import OrdersController
    return OrdersController(owner=None)


def _mock_session_yielding(row):
    """Async context-manager factory yielding a session whose
    `.execute(...).scalar_one_or_none()` returns `row`."""
    from contextlib import asynccontextmanager

    mock_result = MagicMock()
    mock_result.scalar_one_or_none = MagicMock(return_value=row)
    mock_session = AsyncMock()
    mock_session.execute = AsyncMock(return_value=mock_result)

    @asynccontextmanager
    async def _ctx():
        yield mock_session

    return _ctx


def _live_row(quantity=50, mode="live"):
    return SimpleNamespace(
        id=701, mode=mode, quantity=quantity,
        account="ZG0790", symbol="NIFTY24APR25000CE", exchange="NFO",
        broker_order_id="BRK-701",
    )


# ═══════════════════════════════════════════════════════════════════════
# Route-level integration tests — OrdersController.modify_order
# ═══════════════════════════════════════════════════════════════════════

class TestModifyOrderHaltGateIntegration:

    async def test_quantity_increase_live_halt_on_refused_broker_never_called(self):
        from backend.api.routes.orders import OrdersController
        from backend.api.schemas import ModifyOrderRequest

        mock_broker_for = MagicMock()
        data = ModifyOrderRequest(account="ZG0790", quantity=100)
        ctrl = _make_ctrl()

        with patch("backend.api.routes.orders.is_admin_request", return_value=True), \
             patch("backend.api.routes.orders.is_prod_branch", return_value=True), \
             patch("backend.api.routes.orders._broker_for", mock_broker_for), \
             patch("backend.api.database.async_session",
                   _mock_session_yielding(_live_row(quantity=50, mode="live"))), \
             patch("backend.shared.helpers.settings.get_bool_fresh",
                   new=AsyncMock(return_value=True)):
            with pytest.raises(HTTPException) as exc_info:
                await OrdersController.modify_order.fn(
                    ctrl, order_id="BRK-701", data=data, request=_mock_request(),
                )

        assert exc_info.value.status_code == 403
        assert "halt" in str(exc_info.value.detail).lower()
        mock_broker_for.assert_not_called()

    async def test_quantity_increase_live_halt_off_unchanged_regression(self):
        from backend.api.routes.orders import OrdersController
        from backend.api.schemas import ModifyOrderRequest

        broker = MagicMock()
        broker.modify_order = MagicMock()
        data = ModifyOrderRequest(account="ZG0790", quantity=100)
        ctrl = _make_ctrl()

        with patch("backend.api.routes.orders.is_admin_request", return_value=True), \
             patch("backend.api.routes.orders.is_prod_branch", return_value=True), \
             patch("backend.api.routes.orders._broker_for", return_value=broker), \
             patch("backend.api.routes.orders.invalidate"), \
             patch("backend.api.database.async_session",
                   _mock_session_yielding(_live_row(quantity=50, mode="live"))), \
             patch("backend.shared.helpers.settings.get_bool_fresh",
                   new=AsyncMock(return_value=False)), \
             patch("backend.api.algo.actions_live._al_modify_fetch_order_meta",
                   new=AsyncMock(return_value=("NFO", "NIFTY24APR25000CE"))), \
             patch("backend.api.algo.actions_live._al_modify_resolve_qty",
                   new=AsyncMock(return_value=100)):
            result = await OrdersController.modify_order.fn(
                ctrl, order_id="BRK-701", data=data, request=_mock_request(),
            )

        assert result.order_id == "BRK-701"
        broker.modify_order.assert_called_once()

    async def test_quantity_decrease_live_halt_on_still_succeeds(self):
        """Critical scoping proof: a resize-DOWN is risk-reducing and
        must NOT be gated even while HALT is on."""
        from backend.api.routes.orders import OrdersController
        from backend.api.schemas import ModifyOrderRequest

        broker = MagicMock()
        broker.modify_order = MagicMock()
        data = ModifyOrderRequest(account="ZG0790", quantity=25)
        ctrl = _make_ctrl()

        mock_halt = AsyncMock(return_value=True)
        with patch("backend.api.routes.orders.is_admin_request", return_value=True), \
             patch("backend.api.routes.orders.is_prod_branch", return_value=True), \
             patch("backend.api.routes.orders._broker_for", return_value=broker), \
             patch("backend.api.routes.orders.invalidate"), \
             patch("backend.api.database.async_session",
                   _mock_session_yielding(_live_row(quantity=50, mode="live"))), \
             patch("backend.shared.helpers.settings.get_bool_fresh", mock_halt), \
             patch("backend.api.algo.actions_live._al_modify_fetch_order_meta",
                   new=AsyncMock(return_value=("NFO", "NIFTY24APR25000CE"))), \
             patch("backend.api.algo.actions_live._al_modify_resolve_qty",
                   new=AsyncMock(return_value=25)):
            result = await OrdersController.modify_order.fn(
                ctrl, order_id="BRK-701", data=data, request=_mock_request(),
            )

        assert result.order_id == "BRK-701"
        broker.modify_order.assert_called_once()
        # Never even consulted the HALT flag for a decrease.
        mock_halt.assert_not_awaited()

    async def test_price_only_modify_halt_on_not_gated(self):
        """A price-only modify (no `quantity` key at all) must never
        invoke the new halt helper — the gate is quantity-scoped."""
        from backend.api.routes.orders import OrdersController
        from backend.api.schemas import ModifyOrderRequest

        broker = MagicMock()
        broker.modify_order = MagicMock()
        data = ModifyOrderRequest(account="ZG0790", quantity=None, price=123.45)
        ctrl = _make_ctrl()

        mock_gate = AsyncMock()
        with patch("backend.api.routes.orders.is_admin_request", return_value=True), \
             patch("backend.api.routes.orders.is_prod_branch", return_value=True), \
             patch("backend.api.routes.orders._broker_for", return_value=broker), \
             patch("backend.api.routes.orders.invalidate"), \
             patch("backend.api.routes.orders._mo_refuse_halt_on_qty_increase", mock_gate), \
             patch("backend.api.algo.actions_live._al_modify_fetch_order_meta",
                   new=AsyncMock()), \
             patch("backend.api.algo.actions_live._al_modify_resolve_qty",
                   new=AsyncMock()):
            result = await OrdersController.modify_order.fn(
                ctrl, order_id="BRK-701", data=data, request=_mock_request(),
            )

        assert result.order_id == "BRK-701"
        mock_gate.assert_not_awaited()
        broker.modify_order.assert_called_once_with(
            "BRK-701", variety="regular", price=123.45,
        )

    async def test_dev_lockdown_still_refuses_live_modify_before_halt_check(self):
        """Pre-existing dev-lockdown guard is unaffected by this change,
        and the new halt helper is never reached on dev at all."""
        from backend.api.routes.orders import OrdersController
        from backend.api.schemas import ModifyOrderRequest

        mock_gate = AsyncMock()
        data = ModifyOrderRequest(account="ZG0790", quantity=100)
        ctrl = _make_ctrl()

        with patch("backend.api.routes.orders.is_admin_request", return_value=True), \
             patch("backend.api.routes.orders.is_prod_branch", return_value=False), \
             patch("backend.api.routes.orders._mo_refuse_halt_on_qty_increase", mock_gate), \
             patch("backend.api.routes.orders._broker_for") as mock_broker_for:
            with pytest.raises(HTTPException) as exc_info:
                await OrdersController.modify_order.fn(
                    ctrl, order_id="BRK-701", data=data, request=_mock_request(),
                )

        assert exc_info.value.status_code == 403
        assert "dev" in str(exc_info.value.detail).lower()
        mock_gate.assert_not_awaited()
        mock_broker_for.assert_not_called()

    async def test_unresolvable_row_still_blocked_overall_via_downstream_qty_resolution(self):
        """`_mo_refuse_halt_on_qty_increase` fails OPEN on a missing/
        unresolvable row (see its own docstring), but the route as a
        WHOLE must still refuse the request — `_al_modify_fetch_order_meta`
        / `_al_modify_resolve_qty` (deliberately left unpatched here) fail
        CLOSED on the identical unresolvable row, so a down/empty DB
        never lets a quantity-bearing modify silently reach the broker.
        This is the fail-open-coupling proof: nothing is patched below
        the dev-lockdown guard except the DB session itself."""
        from backend.api.routes.orders import OrdersController
        from backend.api.schemas import ModifyOrderRequest

        broker = MagicMock()
        broker.modify_order = MagicMock()
        data = ModifyOrderRequest(account="ZG0790", quantity=100)
        ctrl = _make_ctrl()

        with patch("backend.api.routes.orders.is_admin_request", return_value=True), \
             patch("backend.api.routes.orders.is_prod_branch", return_value=True), \
             patch("backend.api.routes.orders._broker_for", return_value=broker), \
             patch("backend.api.database.async_session",
                   _mock_session_yielding(None)), \
             patch("backend.shared.helpers.settings.get_bool_fresh",
                   new=AsyncMock(return_value=True)):
            with pytest.raises(HTTPException) as exc_info:
                await OrdersController.modify_order.fn(
                    ctrl, order_id="BRK-701", data=data, request=_mock_request(),
                )

        # The dedicated halt helper fails OPEN on a missing row (proven
        # in TestMoRefuseHaltOnQtyIncrease::test_missing_row_returns_without_raising),
        # but the route as a whole still refuses — `_al_modify_fetch_order_meta`
        # / `_al_modify_resolve_qty` (deliberately left unpatched here)
        # fail CLOSED on the same unresolvable row, so `broker.modify_order`
        # is never reached either way.
        assert exc_info.value.status_code == 400
        broker.modify_order.assert_not_called()

    async def test_non_live_mode_row_never_gated_by_halt(self):
        """A `mode='paper'` AlgoOrder row is never subject to HALT,
        regardless of quantity direction — confirms correct scoping."""
        from backend.api.routes.orders import OrdersController
        from backend.api.schemas import ModifyOrderRequest

        broker = MagicMock()
        broker.modify_order = MagicMock()
        data = ModifyOrderRequest(account="ZG0790", quantity=100)
        ctrl = _make_ctrl()

        mock_halt = AsyncMock(return_value=True)  # HALT is ON
        with patch("backend.api.routes.orders.is_admin_request", return_value=True), \
             patch("backend.api.routes.orders.is_prod_branch", return_value=True), \
             patch("backend.api.routes.orders._broker_for", return_value=broker), \
             patch("backend.api.routes.orders.invalidate"), \
             patch("backend.api.database.async_session",
                   _mock_session_yielding(_live_row(quantity=50, mode="paper"))), \
             patch("backend.shared.helpers.settings.get_bool_fresh", mock_halt), \
             patch("backend.api.algo.actions_live._al_modify_fetch_order_meta",
                   new=AsyncMock(return_value=("NFO", "NIFTY24APR25000CE"))), \
             patch("backend.api.algo.actions_live._al_modify_resolve_qty",
                   new=AsyncMock(return_value=100)):
            result = await OrdersController.modify_order.fn(
                ctrl, order_id="BRK-701", data=data, request=_mock_request(),
            )

        assert result.order_id == "BRK-701"
        broker.modify_order.assert_called_once()
        mock_halt.assert_not_awaited()


# ═══════════════════════════════════════════════════════════════════════
# MCP mirror — lab.py:_mcp_modify_live inherits the same gate
# ═══════════════════════════════════════════════════════════════════════

class TestMcpModifyOrderHaltGate:

    async def test_mcp_modify_live_halt_on_refused(self):
        """`_mcp_modify_live` calls `OrdersController.modify_order.fn`
        directly — confirms the MCP path is refused the same way, not
        just asserted-by-inspection."""
        from backend.api.routes.lab import _mcp_modify_live

        data = MagicMock()
        data.price = None
        data.order_type = None
        data.trigger_price = None
        data.validity = None
        data.variety = "regular"
        audit_calls = []

        async def _audit(status_, summary):
            audit_calls.append((status_, summary))

        with patch("backend.api.routes.orders.is_admin_request", return_value=True), \
             patch("backend.api.routes.orders.is_prod_branch", return_value=True), \
             patch("backend.api.routes.orders._broker_for") as mock_broker_for, \
             patch("backend.api.database.async_session",
                   _mock_session_yielding(_live_row(quantity=50, mode="live"))), \
             patch("backend.shared.helpers.settings.get_bool_fresh",
                   new=AsyncMock(return_value=True)):
            with pytest.raises(HTTPException) as exc_info:
                await _mcp_modify_live(
                    "BRK-701", 100, data, "ZG0790", "qty=100", "req-1", 1,
                    _audit, _mock_request(),
                )

        assert exc_info.value.status_code == 403
        assert "halt" in str(exc_info.value.detail).lower()
        mock_broker_for.assert_not_called()
        assert audit_calls and audit_calls[0][0] == "error"

    async def test_mcp_modify_live_decrease_halt_on_not_gated(self):
        """A resize-DOWN via MCP's live modify stays allowed even while
        HALT is on, mirroring the direct-route behaviour."""
        from backend.api.routes.lab import _mcp_modify_live

        broker = MagicMock()
        broker.modify_order = MagicMock()
        data = MagicMock()
        data.price = None
        data.order_type = None
        data.trigger_price = None
        data.validity = None
        data.variety = "regular"
        audit_calls = []

        async def _audit(status_, summary):
            audit_calls.append((status_, summary))

        with patch("backend.api.routes.orders.is_admin_request", return_value=True), \
             patch("backend.api.routes.orders.is_prod_branch", return_value=True), \
             patch("backend.api.routes.orders._broker_for", return_value=broker), \
             patch("backend.api.routes.orders.invalidate"), \
             patch("backend.api.database.async_session",
                   _mock_session_yielding(_live_row(quantity=50, mode="live"))), \
             patch("backend.shared.helpers.settings.get_bool_fresh",
                   new=AsyncMock(return_value=True)), \
             patch("backend.api.algo.actions_live._al_modify_fetch_order_meta",
                   new=AsyncMock(return_value=("NFO", "NIFTY24APR25000CE"))), \
             patch("backend.api.algo.actions_live._al_modify_resolve_qty",
                   new=AsyncMock(return_value=25)):
            res = await _mcp_modify_live(
                "BRK-701", 25, data, "ZG0790", "qty=25", "req-1", 1,
                _audit, _mock_request(),
            )

        assert res.order_id == "BRK-701"
        broker.modify_order.assert_called_once()
        assert audit_calls and audit_calls[0][0] == "ok"


# ═══════════════════════════════════════════════════════════════════════
# Direct unit tests for `_mo_refuse_halt_on_qty_increase` — isolated from
# the controller/route plumbing above, per the operator's explicit
# instruction that aggregate coverage is a floor, not a substitute for
# per-function branch coverage.
# ═══════════════════════════════════════════════════════════════════════

class TestMoRefuseHaltOnQtyIncrease:

    async def test_live_increase_halt_on_raises(self):
        from backend.api.routes.orders import _mo_refuse_halt_on_qty_increase

        with patch("backend.api.database.async_session",
                    _mock_session_yielding(_live_row(quantity=50, mode="live"))), \
             patch("backend.shared.helpers.settings.get_bool_fresh",
                   new=AsyncMock(return_value=True)):
            with pytest.raises(HTTPException) as exc_info:
                await _mo_refuse_halt_on_qty_increase("BRK-701", 100)
        assert exc_info.value.status_code == 403

    async def test_live_increase_halt_off_no_raise(self):
        from backend.api.routes.orders import _mo_refuse_halt_on_qty_increase

        with patch("backend.api.database.async_session",
                    _mock_session_yielding(_live_row(quantity=50, mode="live"))), \
             patch("backend.shared.helpers.settings.get_bool_fresh",
                   new=AsyncMock(return_value=False)):
            await _mo_refuse_halt_on_qty_increase("BRK-701", 100)  # must not raise

    async def test_live_decrease_never_calls_get_bool_fresh(self):
        from backend.api.routes.orders import _mo_refuse_halt_on_qty_increase

        mock_halt = AsyncMock(return_value=True)
        with patch("backend.api.database.async_session",
                    _mock_session_yielding(_live_row(quantity=50, mode="live"))), \
             patch("backend.shared.helpers.settings.get_bool_fresh", mock_halt):
            await _mo_refuse_halt_on_qty_increase("BRK-701", 25)  # must not raise
        mock_halt.assert_not_awaited()

    async def test_live_equal_quantity_never_calls_get_bool_fresh(self):
        """A `<=` boundary: an unchanged quantity is not an increase."""
        from backend.api.routes.orders import _mo_refuse_halt_on_qty_increase

        mock_halt = AsyncMock(return_value=True)
        with patch("backend.api.database.async_session",
                    _mock_session_yielding(_live_row(quantity=50, mode="live"))), \
             patch("backend.shared.helpers.settings.get_bool_fresh", mock_halt):
            await _mo_refuse_halt_on_qty_increase("BRK-701", 50)  # must not raise
        mock_halt.assert_not_awaited()

    @pytest.mark.parametrize("mode", ["paper", "shadow", "sim", "replay"])
    async def test_non_live_modes_never_call_get_bool_fresh(self, mode):
        from backend.api.routes.orders import _mo_refuse_halt_on_qty_increase

        mock_halt = AsyncMock(return_value=True)
        with patch("backend.api.database.async_session",
                    _mock_session_yielding(_live_row(quantity=50, mode=mode))), \
             patch("backend.shared.helpers.settings.get_bool_fresh", mock_halt):
            await _mo_refuse_halt_on_qty_increase("BRK-701", 999)  # must not raise
        mock_halt.assert_not_awaited()

    async def test_case_insensitive_live_mode_match(self):
        from backend.api.routes.orders import _mo_refuse_halt_on_qty_increase

        for raw in ("LIVE", "Live", "lIvE"):
            with patch("backend.api.database.async_session",
                        _mock_session_yielding(_live_row(quantity=50, mode=raw))), \
                 patch("backend.shared.helpers.settings.get_bool_fresh",
                       new=AsyncMock(return_value=True)):
                with pytest.raises(HTTPException):
                    await _mo_refuse_halt_on_qty_increase("BRK-701", 100)

    async def test_missing_row_returns_without_raising(self):
        """Fails OPEN when the order_id can't be resolved to a row at
        all — a genuinely unresolvable row defers to the downstream
        broker call / qty-translation path, same convention as
        `_al_modify_fetch_order_meta`."""
        from backend.api.routes.orders import _mo_refuse_halt_on_qty_increase

        mock_halt = AsyncMock(return_value=True)
        with patch("backend.api.database.async_session",
                    _mock_session_yielding(None)), \
             patch("backend.shared.helpers.settings.get_bool_fresh", mock_halt):
            await _mo_refuse_halt_on_qty_increase("UNKNOWN-ID", 999)  # must not raise
        mock_halt.assert_not_awaited()

    async def test_db_lookup_failure_fails_open_without_raising(self):
        from backend.api.routes.orders import _mo_refuse_halt_on_qty_increase

        def _raising_session():
            raise RuntimeError("db unavailable")

        mock_halt = AsyncMock(return_value=True)
        with patch("backend.api.database.async_session", _raising_session), \
             patch("backend.shared.helpers.settings.get_bool_fresh", mock_halt):
            await _mo_refuse_halt_on_qty_increase("BRK-701", 999)  # must not raise
        mock_halt.assert_not_awaited()

    async def test_malformed_quantity_on_row_defaults_to_zero(self):
        """`row.quantity = None` (or non-numeric) must never crash the
        comparison — it is treated as 0, so any positive new quantity
        reads as an increase."""
        from backend.api.routes.orders import _mo_refuse_halt_on_qty_increase

        with patch("backend.api.database.async_session",
                    _mock_session_yielding(_live_row(quantity=None, mode="live"))), \
             patch("backend.shared.helpers.settings.get_bool_fresh",
                   new=AsyncMock(return_value=True)):
            with pytest.raises(HTTPException):
                await _mo_refuse_halt_on_qty_increase("BRK-701", 1)
