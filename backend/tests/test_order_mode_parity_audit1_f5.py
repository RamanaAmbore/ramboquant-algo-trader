"""audit-1/F5 — ticket and basket must resolve the identical dev-session
mode (`.claude/PLAN.md`, audit iteration 1, finding F5/P2-6).

Confirmed bug, two directions:

  1. Under an active dev shadow session, a manual TICKET silently
     normalised to `mode='paper'` (`ticket_order_handler` only ever
     branched on `data.mode == "live"` vs "everything else goes to
     `_ticket_place_paper`" — there was no shadow destination for a
     ticket at all), while a BASKET in the identical state correctly
     resolved to real `shadow` (`orders_basket.py:_bk_resolve_effective_
     mode`'s unconditional `if shadow_on: resolved = "shadow"`).

  2. A BASKET sent with `mode='live'` on dev silently degraded to paper
     (`_bk_resolve_effective_mode`'s `elif (not is_prod) or paper_
     trading_mode: resolved = "paper"` fires unconditionally on dev,
     even when the client explicitly asked for "live"), while a TICKET
     with the identical request correctly 403s
     (`_opp_live_check_mode_gates`'s unconditional `if not is_prod_
     branch(): raise` — checked before the function ever looks at
     shadow/paper_trading_mode at all).

Fix: ticket now independently resolves SHADOW on dev (matching
basket's existing correct behaviour for case 1 — basket's own shadow
resolution is NOT changed), and basket now refuses an explicit
`mode='live'` request on dev with the SAME 403 ticket already gave
(matching ticket's existing correct behaviour for case 2 — ticket's own
live-on-dev refusal is NOT changed).

This file is self-contained coverage of the F5 fix only. It does not
duplicate the pre-existing broader halt/shadow/paper_trading_mode
precedence coverage already in `test_prod_ticket_gates_halt_shadow.py`,
`test_basket_mode_sim_replay_safety_2026_11_05.py` and
`test_prod_live_only.py` (those files were updated in the same commit
to correct the handful of pre-existing assertions that encoded the OLD,
buggy dev-live-degrades-to-paper behaviour as "correct" — see their own
updated docstrings for the supersession notes).
"""
from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from litestar.exceptions import HTTPException


def _ticket_data_stub(mode: str):
    return MagicMock(
        mode=mode, draft_id=None, chase=False, chase_aggressiveness="low",
        exchange="NFO", product="NRML", price=100.0, trigger_price=None,
        variety="regular", strategy_id=None, source="ticket",
    )


# ─────────────────────────────────────────────────────────────────────────
# Direction 1 — ticket must resolve SHADOW on dev, matching basket
# ─────────────────────────────────────────────────────────────────────────

class TestTicketResolvesShadowOnDev:
    @pytest.mark.asyncio
    async def test_ticket_resolves_to_shadow_under_active_dev_shadow_session(self):
        """THE confirmed bug, direction 1: a ticket submitted (mode=
        'paper', the frontend's own normalised value while the navbar
        shows SHADOW — see `OrderTicket.svelte`'s `_resolveInitialMode`)
        while a dev shadow session is active (`execution.shadow_mode`
        on, non-prod branch) must now dispatch to `_ticket_place_shadow`
        — never silently to `_ticket_place_paper`."""
        from backend.api.routes import orders_place as m

        data = _ticket_data_stub("paper")
        request = MagicMock()

        fake_shadow_response = MagicMock(order_id="99", mode="shadow",
                                          status="OPEN", detail="shadow logged")

        def _must_not_be_called(*a, **kw):
            raise AssertionError(
                "_ticket_place_paper must never be called while a dev "
                "shadow session is active — this is the exact confirmed "
                "bug (audit-1/F5)"
            )

        with patch.object(m, "_ticket_validate_input",
                           new=AsyncMock(return_value=("BUY", "NIFTY25JUL24000CE", 50, 50))), \
             patch.object(m, "_ticket_validate_account", return_value="ZG0790"), \
             patch.object(m, "_ticket_enforce_lot_and_fat_finger", new=AsyncMock()), \
             patch.object(m, "_ticket_gate_market_hours_and_align_price", new=AsyncMock()), \
             patch.object(m, "_ticket_place_shadow",
                           new=AsyncMock(return_value=fake_shadow_response)) as mock_shadow, \
             patch.object(m, "_ticket_place_paper",
                           new=AsyncMock(side_effect=_must_not_be_called)), \
             patch("backend.shared.helpers.utils.is_prod_branch", return_value=False), \
             patch("backend.shared.helpers.settings.get_bool",
                   side_effect=lambda key, default=False: key == "execution.shadow_mode"):
            resp = await m.ticket_order_handler(data, request)

        mock_shadow.assert_awaited_once()
        assert resp is fake_shadow_response

    @pytest.mark.asyncio
    async def test_ticket_still_resolves_to_paper_when_no_shadow_session(self):
        """Regression — the pre-existing, correct behaviour for a
        ticket submitted with NO active shadow session on dev
        (`execution.shadow_mode` off) is completely unchanged: it still
        routes to `_ticket_place_paper`."""
        from backend.api.routes import orders_place as m

        data = _ticket_data_stub("paper")
        request = MagicMock()

        fake_paper_response = MagicMock(order_id="42", mode="paper",
                                         status="OPEN", detail="paper placed")

        def _must_not_be_called(*a, **kw):
            raise AssertionError(
                "_ticket_place_shadow must never be called when no dev "
                "shadow session is active"
            )

        with patch.object(m, "_ticket_validate_input",
                           new=AsyncMock(return_value=("BUY", "NIFTY25JUL24000CE", 50, 50))), \
             patch.object(m, "_ticket_validate_account", return_value="ZG0790"), \
             patch.object(m, "_ticket_enforce_lot_and_fat_finger", new=AsyncMock()), \
             patch.object(m, "_ticket_gate_market_hours_and_align_price", new=AsyncMock()), \
             patch.object(m, "_ticket_place_paper",
                           new=AsyncMock(return_value=fake_paper_response)) as mock_paper, \
             patch.object(m, "_ticket_place_shadow",
                           new=AsyncMock(side_effect=_must_not_be_called)), \
             patch("backend.shared.helpers.utils.is_prod_branch", return_value=False), \
             patch("backend.shared.helpers.settings.get_bool", return_value=False):
            resp = await m.ticket_order_handler(data, request)

        mock_paper.assert_awaited_once()
        assert resp is fake_paper_response

    @pytest.mark.asyncio
    async def test_ticket_live_mode_still_refuses_on_dev_regardless_of_shadow(self):
        """Regression — a ticket submitted with `mode='live'` on dev
        must still 403 via `_opp_live_check_mode_gates`'s unconditional
        `if not is_prod_branch(): raise`, EVEN while a dev shadow
        session is active. This proves the new shadow-dispatch branch
        never overrides an explicit live request — `data.mode == "live"`
        is checked first in `ticket_order_handler`, exactly as before
        this fix."""
        from backend.api.routes import orders_place as m

        data = _ticket_data_stub("live")
        request = MagicMock()

        with patch.object(m, "_ticket_validate_input",
                           new=AsyncMock(return_value=("BUY", "NIFTY25JUL24000CE", 50, 50))), \
             patch.object(m, "_ticket_validate_account", return_value="ZG0790"), \
             patch.object(m, "_ticket_enforce_lot_and_fat_finger", new=AsyncMock()), \
             patch.object(m, "_ticket_gate_market_hours_and_align_price", new=AsyncMock()), \
             patch("backend.shared.helpers.utils.is_prod_branch", return_value=False), \
             patch("backend.shared.helpers.settings.get_bool_fresh",
                   new=AsyncMock(return_value=False)), \
             patch("backend.shared.helpers.settings.get_bool",
                   side_effect=lambda key, default=False: key == "execution.shadow_mode"):
            with pytest.raises(HTTPException) as exc_info:
                await m.ticket_order_handler(data, request)

        assert exc_info.value.status_code == 403
        assert "non-prod" in str(exc_info.value.detail)

    @pytest.mark.asyncio
    async def test_ticket_prod_paper_mode_rejected_outright_before_shadow_dispatch_is_ever_reached(self):
        """Regression — prod behaviour for ticket is completely
        unchanged by this fix. A stale `execution.shadow_mode=true` row
        left over on prod must never route a paper-mode ticket to the
        new shadow branch. This test proves `_ticket_reject_non_live_
        on_prod` (the PRE-EXISTING OD-1 prod gate, unmodified by this
        fix) refuses a non-"live" ticket on prod OUTRIGHT, before the
        new shadow-dispatch branch is ever reached at all — so the
        `_shadow_active` computation inside `ticket_order_handler`
        (gated on `not is_prod_branch()`) is defense-in-depth that can
        never actually fire on prod, not the thing this test exercises
        directly."""
        from backend.api.routes import orders_place as m

        data = _ticket_data_stub("paper")
        request = MagicMock()

        def _must_not_be_called(*a, **kw):
            raise AssertionError(
                "_ticket_place_shadow must never be called on prod, even "
                "with a stale shadow_mode=true row"
            )

        with patch.object(m, "_ticket_validate_input",
                           new=AsyncMock(return_value=("BUY", "NIFTY25JUL24000CE", 50, 50))), \
             patch.object(m, "_ticket_validate_account", return_value="ZG0790"), \
             patch.object(m, "_ticket_enforce_lot_and_fat_finger", new=AsyncMock()), \
             patch.object(m, "_ticket_gate_market_hours_and_align_price", new=AsyncMock()), \
             patch.object(m, "_ticket_place_shadow",
                           new=AsyncMock(side_effect=_must_not_be_called)):
            with patch("backend.shared.helpers.utils.is_prod_branch", return_value=True), \
                 patch("backend.shared.helpers.settings.get_bool",
                       side_effect=lambda key, default=False: key == "execution.shadow_mode"):
                with pytest.raises(HTTPException) as exc_info:
                    await m.ticket_order_handler(data, request)

        assert exc_info.value.status_code == 403
        assert "Non-live tickets" in str(exc_info.value.detail)


# ─────────────────────────────────────────────────────────────────────────
# Direction 2 — basket must refuse explicit mode='live' on dev, matching
# ticket
# ─────────────────────────────────────────────────────────────────────────

class TestBasketRefusesLiveOnDev:
    def test_bk_resolve_effective_mode_refuses_explicit_live_on_dev(self):
        """THE confirmed bug, direction 2, pure-function proof: before
        this fix, `_bk_resolve_effective_mode("live", ..., is_prod=
        False)` returned "paper" (a silent degrade). It must now raise
        the same 403 `_opp_live_check_mode_gates` already gives for
        this exact scenario."""
        from backend.api.routes.orders_basket import _bk_resolve_effective_mode

        with pytest.raises(HTTPException) as exc_info:
            _bk_resolve_effective_mode(
                "live", halt=False, paper_trading_mode=False,
                shadow_on=False, is_prod=False,
            )
        assert exc_info.value.status_code == 403
        assert "non-prod" in str(exc_info.value.detail)

    def test_bk_resolve_effective_mode_live_on_dev_refuses_even_under_active_shadow(self):
        """The dev-live-refusal check wins ahead of `shadow_on` —
        mirroring `/ticket`'s own `is_prod_branch()` check, which runs
        before that function ever looks at shadow at all. An explicit
        live request must never silently resolve to shadow either."""
        from backend.api.routes.orders_basket import _bk_resolve_effective_mode

        with pytest.raises(HTTPException) as exc_info:
            _bk_resolve_effective_mode(
                "live", halt=False, paper_trading_mode=False,
                shadow_on=True, is_prod=False,
            )
        assert exc_info.value.status_code == 403

    def test_bk_resolve_effective_mode_non_live_client_mode_on_dev_unaffected(self):
        """Regression — a basket that does NOT explicitly request
        "live" (the ordinary case) is completely unaffected by this
        fix: `None`/empty mode still resolves to "paper" on dev with no
        active shadow session, exactly as before."""
        from backend.api.routes.orders_basket import _bk_resolve_effective_mode

        assert _bk_resolve_effective_mode(
            None, halt=False, paper_trading_mode=False,
            shadow_on=False, is_prod=False,
        ) == "paper"

    def test_bk_resolve_effective_mode_prod_live_unaffected(self):
        """Regression — prod behaviour for basket is completely
        unchanged by this fix: the new check is gated on `not is_prod`,
        so a genuine LIVE basket on prod (paper_trading_mode off) still
        resolves to "live", exactly as before."""
        from backend.api.routes.orders_basket import _bk_resolve_effective_mode

        assert _bk_resolve_effective_mode(
            "live", halt=False, paper_trading_mode=False,
            shadow_on=False, is_prod=True,
        ) == "live"

    @pytest.mark.asyncio
    async def test_basket_order_handler_end_to_end_refuses_live_on_dev(self):
        """End-to-end — `basket_order_handler` on a non-prod branch
        with an explicit `mode='live'` leg request must 403 before any
        account/broker resolution is ever attempted (same shape as
        `test_whole_basket_rejected_under_halt_on_prod` in
        `test_prod_ticket_gates_halt_shadow.py`, but for the dev-live
        case instead of halt)."""
        from backend.api.routes.orders_basket import basket_order_handler
        from backend.api.schemas import BasketOrderRequest, BasketGroup, BasketLeg
        from types import SimpleNamespace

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

        with patch("backend.shared.helpers.utils.is_prod_branch", return_value=False), \
             patch("backend.shared.helpers.settings.get_bool", return_value=False), \
             patch("backend.shared.helpers.settings.get_bool_fresh",
                   new=AsyncMock(return_value=False)):
            with pytest.raises(HTTPException) as exc_info:
                await basket_order_handler(data, request)

        assert exc_info.value.status_code == 403
        assert "non-prod" in str(exc_info.value.detail)


# ─────────────────────────────────────────────────────────────────────────
# Regression — basket's existing correct dev-shadow resolution is
# untouched (basket side of direction 1 was already correct; must stay
# that way)
# ─────────────────────────────────────────────────────────────────────────

class TestBasketShadowStillResolvesCorrectly:
    def test_basket_still_resolves_shadow_under_active_dev_shadow_session(self):
        """Regression — basket's own `shadow_on` resolution (the ALREADY
        correct half of F5) must stay byte-identical: no explicit
        client mode, shadow_on=True, is_prod=False still resolves to
        'shadow'."""
        from backend.api.routes.orders_basket import _bk_resolve_effective_mode

        assert _bk_resolve_effective_mode(
            None, halt=False, paper_trading_mode=False,
            shadow_on=True, is_prod=False,
        ) == "shadow"
