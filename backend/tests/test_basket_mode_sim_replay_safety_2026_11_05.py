"""test_basket_mode_sim_replay_safety_2026_11_05.py

CRITICAL money-safety audit finding (2026-11-05): a Chain basket
submitted while the navbar showed SIM or REPLAY placed real LIVE broker
orders on prod. `basket_order_handler`'s `eff_mode` was computed ENTIRELY
from server-side settings (execution.paper_trading_mode /
execution.shadow_mode / branch) — it never looked at the client's own
resolved mode, because `BasketOrderRequest` had no field to carry it at
all (msgspec silently dropped whatever `mode` the frontend sent).

Fix: `BasketOrderRequest.mode` (new field) + `_bk_resolve_effective_mode()`
(extracted pure function) — a client-supplied mode other than the
literal string "live" can only ADD a reason to go paper, never override
the server's own force-to-paper conditions, and never escalate to live.

Covers:
  1. `_bk_resolve_effective_mode` — every precedence branch, pure unit
     tests, no mocking.
  2. `basket_order_handler` end-to-end — `data.mode="sim"` on a
     prod-branch request with paper_trading_mode OFF must never reach
     `broker.place_order` (the exact live-money-risk scenario).

Frontend wiring (`_resolveBasketMode` normalising sim/replay/shadow to
'paper' in SymbolPanel.svelte, `placeBasket()` threading `mode` onto the
top-level request body in api.js, consoleDispatch.js's basket branch,
and the derivatives page's own separate basket path reading
`$executionMode` before ever attempting live) is covered by
frontend/e2e/basket_mode_sim_replay_safety.spec.js — source-grep
regression guards, same precedent as
order_ticket_draft_submit_label_and_chase_hidden.spec.js.
"""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from litestar.exceptions import HTTPException

from backend.api.routes.orders_basket import _bk_resolve_effective_mode


# ─────────────────────────────────────────────────────────────────────────
# 1. _bk_resolve_effective_mode — pure function, no mocking needed
# ─────────────────────────────────────────────────────────────────────────

class TestBkResolveEffectiveMode:
    def test_shadow_on_prod_now_rejected_outright(self):
        """Sprint 6 (D1/OD-1) — superseded: this case used to return
        'shadow' on prod (see `test_halt_false_leaves_every_existing_
        precedence_byte_identical`'s old second assertion, below). Prod
        no longer has a shadow destination at all, so the WHOLE basket
        is now rejected outright (403) instead. The dev case (is_prod=
        False) is completely unaffected — shadow still wins there."""
        with pytest.raises(HTTPException) as exc_info:
            _bk_resolve_effective_mode(
                "live", halt=False, paper_trading_mode=False, shadow_on=True, is_prod=True,
            )
        assert exc_info.value.status_code == 403

        assert _bk_resolve_effective_mode(
            None, halt=False, paper_trading_mode=True, shadow_on=True, is_prod=False,
        ) == "shadow"

    def test_paper_trading_mode_on_prod_now_rejected_outright(self):
        """Sprint 6 (D1/OD-1) — superseded: this used to force 'paper'
        on prod. Prod no longer has a paper destination, so a stale
        `execution.paper_trading_mode=true` row now rejects the WHOLE
        basket (403) rather than silently degrading it."""
        with pytest.raises(HTTPException) as exc_info:
            _bk_resolve_effective_mode(
                "live", halt=False, paper_trading_mode=True, shadow_on=False, is_prod=True,
            )
        assert exc_info.value.status_code == 403

    def test_non_prod_branch_forces_paper_even_when_client_says_live(self):
        """SUPERSEDED by audit-1/F5 (2026-12): this test's original title
        claim no longer holds. An EXPLICIT client-requested `mode="live"`
        on dev is no longer silently degraded to "paper" — it now refuses
        outright (403), the exact same outcome `/ticket`'s own
        `_opp_live_check_mode_gates()` already gave for this scenario
        (see `test_order_mode_parity_audit1_f5.py` for the full
        before/after coverage of this specific fix). Dev still forces
        paper for every OTHER non-live `client_mode` value — see
        `test_any_non_live_client_mode_on_prod_now_rejected_outright`'s
        own dev assertion, which is unaffected by this fix."""
        with pytest.raises(HTTPException) as exc_info:
            _bk_resolve_effective_mode(
                "live", halt=False, paper_trading_mode=False, shadow_on=False, is_prod=False,
            )
        assert exc_info.value.status_code == 403

    def test_default_no_client_mode_goes_live_on_prod_with_ptm_off(self):
        """Baseline — unchanged legacy behaviour for a caller that never
        sends `mode` at all (an older client, or a direct API caller)."""
        assert _bk_resolve_effective_mode(
            None, halt=False, paper_trading_mode=False, shadow_on=False, is_prod=True,
        ) == "live"
        assert _bk_resolve_effective_mode(
            "", halt=False, paper_trading_mode=False, shadow_on=False, is_prod=True,
        ) == "live"

    def test_client_mode_live_goes_live_on_prod_with_ptm_off(self):
        assert _bk_resolve_effective_mode(
            "live", halt=False, paper_trading_mode=False, shadow_on=False, is_prod=True,
        ) == "live"

    @pytest.mark.parametrize("client_mode", ["sim", "replay", "shadow", "paper", "SIM", " Sim "])
    def test_any_non_live_client_mode_on_prod_now_rejected_outright(self, client_mode):
        """THE core fix (2026-11-05): this is the exact scenario a Chain
        basket hits while the navbar shows SIM/REPLAY on prod with
        paper_trading_mode off. Before THAT fix there was no
        `client_mode` parameter at all, and this would have gone 'live'
        — a real broker order placed while the operator believed they
        were in SIM. Sprint 6 (D1/OD-1) tightens the outcome further:
        prod no longer has a paper destination to degrade to at all, so
        this now rejects the WHOLE basket outright (403) instead of the
        old 'paper'."""
        with pytest.raises(HTTPException) as exc_info:
            _bk_resolve_effective_mode(
                client_mode, halt=False, paper_trading_mode=False, shadow_on=False, is_prod=True,
            )
        assert exc_info.value.status_code == 403

        # Dev is unaffected — the same non-live client_mode still
        # degrades to 'paper' there, never rejected.
        assert _bk_resolve_effective_mode(
            client_mode, halt=False, paper_trading_mode=False, shadow_on=False, is_prod=False,
        ) == "paper"

    def test_garbage_client_mode_on_prod_also_rejected_outright(self):
        """Defense in depth — any value that isn't the literal 'live'
        string is treated as 'please don't go live', including a value
        that doesn't correspond to any known mode at all (a future
        client bug, or a malformed request). On prod (Sprint 6) that
        now means outright rejection, never a silent paper degrade."""
        with pytest.raises(HTTPException) as exc_info:
            _bk_resolve_effective_mode(
                "totally-unknown-xyz", halt=False, paper_trading_mode=False,
                shadow_on=False, is_prod=True,
            )
        assert exc_info.value.status_code == 403

    def test_halt_default_is_false_for_a_caller_that_omits_it(self):
        """`halt` has a default so any pre-Sprint-5 caller this grep
        sweep missed keeps its exact prior behaviour."""
        assert _bk_resolve_effective_mode(
            "live", paper_trading_mode=False, shadow_on=False, is_prod=True,
        ) == "live"


# ─────────────────────────────────────────────────────────────────────────
# 1b. _bk_resolve_effective_mode — Sprint 5 HALT kill switch
# ─────────────────────────────────────────────────────────────────────────

class TestBkResolveEffectiveModeHalt:
    """Sprint 5 (execution-mode rework) — HALT refuses the WHOLE basket
    outright (raises HTTPException 403) rather than degrading any leg
    to paper. Every branch combination is exercised directly, per the
    operator's standing branch-coverage instruction — not just one
    happy path and one blocked path."""

    def test_halt_true_and_prod_raises_403_before_any_other_precedence_check(self):
        with pytest.raises(HTTPException) as exc_info:
            _bk_resolve_effective_mode(
                "live", halt=True, paper_trading_mode=False, shadow_on=False, is_prod=True,
            )
        assert exc_info.value.status_code == 403
        assert "HALT" in str(exc_info.value.detail)

    def test_halt_true_wins_even_when_shadow_also_on(self):
        """HALT is checked FIRST — a basket must never resolve to
        'shadow' (or any other non-live mode) while halted; it must be
        refused outright."""
        with pytest.raises(HTTPException) as exc_info:
            _bk_resolve_effective_mode(
                "live", halt=True, paper_trading_mode=False, shadow_on=True, is_prod=True,
            )
        assert exc_info.value.status_code == 403

    def test_halt_true_wins_even_when_paper_trading_mode_also_on(self):
        with pytest.raises(HTTPException):
            _bk_resolve_effective_mode(
                "live", halt=True, paper_trading_mode=True, shadow_on=False, is_prod=True,
            )

    def test_halt_true_wins_regardless_of_client_mode(self):
        for client_mode in ("live", "paper", "sim", None, "garbage"):
            with pytest.raises(HTTPException):
                _bk_resolve_effective_mode(
                    client_mode, halt=True, paper_trading_mode=False,
                    shadow_on=False, is_prod=True,
                )

    def test_halt_true_but_not_prod_does_not_raise_FROM_HALT(self):
        """HALT has no meaning on dev (it's a prod-only kill switch) —
        `is_prod=False` must fall through past the halt check without
        raising FROM HALT. Updated for audit-1/F5 (2026-12): `client_
        mode="live"` on dev now raises from the NEW dev-live-refusal
        check instead (same 403 outcome, different reason) — proven
        with a non-"live" client_mode here so the halt-specific
        assertion stays isolated from the F5 fix; the exact "live"-on-
        dev-after-halt interaction is covered by
        `test_order_mode_parity_audit1_f5.py`."""
        assert _bk_resolve_effective_mode(
            "paper", halt=True, paper_trading_mode=False, shadow_on=False, is_prod=False,
        ) == "paper"

    def test_halt_false_leaves_dev_precedence_byte_identical_prod_now_two_outcome(self):
        """Sprint 6 (D1/OD-1) superseded this test's original title claim
        ("the whole pre-Sprint-5 precedence table ... completely
        unaffected") for the PROD cases — those are the exact two this
        sprint retires (shadow_on=True and paper_trading_mode=True on
        prod both used to degrade to a non-live mode; they now reject
        the whole basket outright). The genuinely LIVE prod case is
        unaffected, proven here.

        audit-1/F5 (2026-12) supersedes this test's DEV assertion a
        second time: `client_mode="live"` on dev used to degrade to
        "paper" (the exact confirmed bug — see
        `test_order_mode_parity_audit1_f5.py`); it now refuses outright
        (403), the same outcome `/ticket` already had for this case.
        Dev still degrades every OTHER non-live `client_mode` value to
        "paper" unchanged — see
        `test_any_non_live_client_mode_on_prod_now_rejected_outright`'s
        own dev assertion."""
        assert _bk_resolve_effective_mode(
            "live", halt=False, paper_trading_mode=False, shadow_on=False, is_prod=True,
        ) == "live"
        with pytest.raises(HTTPException) as exc_info:
            _bk_resolve_effective_mode(
                "live", halt=False, paper_trading_mode=False, shadow_on=True, is_prod=True,
            )
        assert exc_info.value.status_code == 403
        with pytest.raises(HTTPException) as exc_info:
            _bk_resolve_effective_mode(
                "live", halt=False, paper_trading_mode=True, shadow_on=False, is_prod=True,
            )
        assert exc_info.value.status_code == 403
        with pytest.raises(HTTPException) as exc_info:
            _bk_resolve_effective_mode(
                "live", halt=False, paper_trading_mode=False, shadow_on=False, is_prod=False,
            )
        assert exc_info.value.status_code == 403


# ─────────────────────────────────────────────────────────────────────────
# 2. basket_order_handler end-to-end — the exact live-money-risk scenario
# ─────────────────────────────────────────────────────────────────────────

@pytest.fixture
def mock_request():
    req = MagicMock()
    req.state = SimpleNamespace(is_demo=False)
    return req


@pytest.fixture
def mock_broker():
    broker = MagicMock()
    broker.place_order = AsyncMock(return_value="OID1")
    broker.translate_qty = MagicMock(side_effect=lambda exch, qty, ls: qty)
    broker.basket_order_margins = MagicMock(return_value=[])
    return broker


class _FakeAlgoOrderSession:
    """Minimal async-context-manager session stand-in for the real DB.

    `basket_order_handler`'s pre-persist step (2026-11-05 fix) relies on
    the real SQLAlchemy session assigning a real autoincrement `id` to
    a freshly-added `AlgoOrder` row on `commit()` — a bare, unconfigured
    `MagicMock()` session leaves `.id` at its model-default `None`
    forever, so the handler's own `if _pre_aid is None: ... continue`
    fail-closed guard refuses the leg before it ever reaches
    `broker.place_order`. This fake mimics just that one DB behaviour.
    """

    _next_id = 1000

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    def add(self, obj):
        if getattr(obj, "id", None) is None:
            obj.id = _FakeAlgoOrderSession._next_id
            _FakeAlgoOrderSession._next_id += 1

    async def commit(self):
        pass

    async def execute(self, stmt):
        return MagicMock()


class TestBasketHandlerHonoursClientSimReplayMode:
    @pytest.mark.asyncio
    async def test_client_mode_sim_never_reaches_broker_place_order(
        self, mock_request, mock_broker,
    ):
        """THE regression guard for the live incident: a Chain basket
        submitted with mode='sim' (the navbar showing SIM) on a prod
        request with paper_trading_mode OFF must NEVER place a real
        broker order. Sprint 6 (D1/OD-1) tightens this further: prod no
        longer has a paper destination to silently degrade to either,
        so the whole basket is now rejected outright (403)."""
        from backend.api.routes.orders_basket import basket_order_handler
        from backend.api.schemas import BasketOrderRequest, BasketGroup, BasketLeg

        leg = BasketLeg(
            tradingsymbol="RELIANCE", exchange="NSE",
            transaction_type="BUY", quantity=1, order_type="MARKET",
        )
        data = BasketOrderRequest(
            groups=[BasketGroup(account="TEST001", legs=[leg])],
            mode="sim",
        )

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
             patch("backend.shared.helpers.settings.get_bool_fresh", new=AsyncMock(return_value=False)), \
             patch("backend.api.database.async_session"):
            with pytest.raises(HTTPException) as exc_info:
                await basket_order_handler(data, mock_request)

        assert exc_info.value.status_code == 403
        mock_broker.place_order.assert_not_called()

    @pytest.mark.asyncio
    async def test_client_mode_live_still_reaches_broker_place_order_when_server_allows_it(
        self, mock_request, mock_broker,
    ):
        """Baseline — confirms the fix didn't break the genuine LIVE
        path: mode='live' on a prod request with paper_trading_mode off
        must still place the real order, same as before this fix."""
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
             patch("backend.shared.helpers.settings.get_bool_fresh", new=AsyncMock(return_value=False)), \
             patch("backend.api.database.async_session", side_effect=lambda: _FakeAlgoOrderSession()):
            await basket_order_handler(data, mock_request)

        mock_broker.place_order.assert_called_once()

    @pytest.mark.asyncio
    async def test_no_mode_field_at_all_preserves_legacy_live_behaviour(
        self, mock_request, mock_broker,
    ):
        """Baseline — an older client (or a direct API caller) that
        never sends `mode` at all must behave exactly as before this
        fix: live on prod with paper_trading_mode off."""
        from backend.api.routes.orders_basket import basket_order_handler
        from backend.api.schemas import BasketOrderRequest, BasketGroup, BasketLeg

        leg = BasketLeg(
            tradingsymbol="RELIANCE", exchange="NSE",
            transaction_type="BUY", quantity=1, order_type="MARKET",
        )
        data = BasketOrderRequest(groups=[BasketGroup(account="TEST001", legs=[leg])])
        assert data.mode is None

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
             patch("backend.shared.helpers.settings.get_bool_fresh", new=AsyncMock(return_value=False)), \
             patch("backend.api.database.async_session", side_effect=lambda: _FakeAlgoOrderSession()):
            await basket_order_handler(data, mock_request)

        mock_broker.place_order.assert_called_once()
