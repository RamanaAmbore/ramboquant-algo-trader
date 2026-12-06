"""P1-1 (iteration-3 audit, 2026-12) — the sibling gap to G2's stuck-OPEN
pre-resume check: `background._recover_halt_deferred_live_chases_once()`
(the restart-time recovery path for a live chase deferred while HALT was
active, F1 Part B / audit-1, 2026-12) used to resume a close-intent chase
with the row's own stale, already-persisted `intent`/`quantity` and NO
fresh position re-check at all, via `_recover_one_live_chase_row()` ->
`chase_order(..., intent="close")`.

A HALT-deferred row can sit unresolved for the full duration of a HALT
episode (potentially hours), a process restart, or several sweep passes
before this retry ever fires — during which the live position can
genuinely change underneath it (operator halts live trading, then
flattens or reverses the position directly in the broker's own app, then
lifts HALT). Resuming unconditionally would then place a FRESH,
uncapped order in the wrong direction, since `intent="close"` bypasses
both the G2 fat-finger/lot-cap guard and the 50-lot adapter ceiling.

Fix: `order_release._verify_close_resume_after_fill_reconcile()` — a new
function, NOT a direct reuse of G2's own `_verify_stuck_open_resume()`
(that function's eligibility gate treats any row with a non-empty
`broker_order_id` as a benign "skip", and a HALT-deferred row almost
always HAS one, since `next_attempt_at` and `broker_order_id` are always
written together by `chase.py`'s own `_ch_apply_broker_sync_fields()`).
The new function reuses the SAME shared primitive G2's check is built on
(`_verify_close_still_valid_with_net()`) and the same alert helper
(`_stuck_open_pre_resume_alert()`, now parameterised by `source`).

Wired into `_recover_one_live_chase_row(row, verify_close_before_resume=
True)`, called only by `_recover_halt_deferred_live_chases_once()` (the
boot-time `recover_live_chases()` caller keeps the default False, byte-
for-byte unchanged), placed AFTER `_recover_chase_already_filled()` (so
`remaining` reflects the TRUE post-reconcile fill state, not a possibly
stale DB `filled_quantity`), and gated on `cfg.intent == "close"` only
(mirrors `release_repeated_rejection_hold()`'s own established
intent-gate convention — an open-intent resume has no equivalent
"is this still a valid close" question).

Covers:
  - `order_release._verify_close_resume_after_fill_reconcile()`: the
    three-way verdict ("ok" / "flat" / "fail") and its alert wiring
    (`source="halt-deferred-chase-recovery"`), with zero row mutation on
    any outcome (unlike G2's "flat" branch, which auto-resolves to
    CANCELLED — deliberately NOT mirrored here, since by the time this
    check runs any resting broker order for the row has already been
    reconciled/cancelled by `_recover_chase_already_filled()`, so there
    is nothing left to orphan by simply leaving the row OPEN).
  - `background._recover_one_live_chase_row()`: the new
    `verify_close_before_resume` kwarg — default False is an exact
    regression (chase launches unconditionally, as before this fix);
    True only gates a close-intent row, never an open-intent one; a
    non-empty `broker_order_id` on the row does NOT by itself block a
    resume (the key difference from reusing G2's eligibility gate
    directly); the new three-way string return ("launched" /
    "skipped_unverifiable" / "refused") replaces the old plain bool,
    with the old True/False meanings preserved exactly.
  - `background._recover_halt_deferred_live_chases_once()`: end-to-end
    through the real call chain — a flat or mismatched position is
    never resumed, a still-valid close resumes exactly as before this
    fix, and a "refused" verdict is discarded from
    `_HALT_DEFERRED_LIVE_CHASE_ROWS` (never retried forever), matching
    a "launched" verdict's own discard — only "skipped_unverifiable"
    stays in the set for a later pass.
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pandas as pd
import pytest

from backend.api.algo.order_release import (
    _verify_close_resume_after_fill_reconcile,
)


def _frame(symbol: str, exchange: str, quantity: int) -> "pd.DataFrame":
    return pd.DataFrame([{
        "tradingsymbol": symbol, "exchange": exchange, "quantity": quantity,
    }])


# ═══════════════════════════════════════════════════════════════════════
# 1. order_release._verify_close_resume_after_fill_reconcile()
# ═══════════════════════════════════════════════════════════════════════

class TestVerifyCloseResumeAfterFillReconcileOk:
    @pytest.mark.asyncio
    async def test_nothing_remaining_returns_ok_with_no_broker_call(self):
        mock_fetch = MagicMock()
        with patch("backend.brokers.broker_apis.fetch_positions", mock_fetch):
            verdict = await _verify_close_resume_after_fill_reconcile(
                9801, "ZG0790", "CRUDEOIL26NOV5500CE", "MCX", "SELL", 0,
                source="halt-deferred-chase-recovery",
            )
        assert verdict == "ok"
        mock_fetch.assert_not_called()

    @pytest.mark.asyncio
    async def test_position_still_supports_close_returns_ok_no_alert(self):
        valid_frame = _frame("CRUDEOIL26NOV5500CE", "MCX", 10)  # remaining=5
        mock_alert = MagicMock()
        with patch("backend.brokers.broker_apis.fetch_positions",
                   return_value=[valid_frame]), \
             patch("backend.shared.helpers.alert_utils.send_order_failure_alert", mock_alert):
            verdict = await _verify_close_resume_after_fill_reconcile(
                9802, "ZG0790", "CRUDEOIL26NOV5500CE", "MCX", "SELL", 5,
                source="halt-deferred-chase-recovery",
            )
        assert verdict == "ok"
        mock_alert.assert_not_called()


class TestVerifyCloseResumeAfterFillReconcileFlat:
    @pytest.mark.asyncio
    async def test_fresh_flat_read_refuses_but_never_mutates_the_row(self):
        """Unlike G2's own `_verify_stuck_open_resume()`, a "flat" verdict
        here must NOT touch the DB — any resting broker order for this
        row has already been reconciled/cancelled by
        `_recover_chase_already_filled()` by the time this runs."""
        flat_frame = _frame("CRUDEOIL26NOV5500CE", "MCX", 0)
        mock_alert = MagicMock()
        with patch("backend.brokers.broker_apis.fetch_positions",
                   return_value=[flat_frame]), \
             patch("backend.shared.helpers.alert_utils.send_order_failure_alert", mock_alert):
            verdict = await _verify_close_resume_after_fill_reconcile(
                9803, "ZG0790", "CRUDEOIL26NOV5500CE", "MCX", "SELL", 5,
                source="halt-deferred-chase-recovery",
            )
        assert verdict == "flat"
        mock_alert.assert_called_once()
        assert mock_alert.call_args.kwargs["source"] == "halt-deferred-chase-recovery"
        assert mock_alert.call_args.kwargs["bypass_gates"] is True


class TestVerifyCloseResumeAfterFillReconcileFail:
    @pytest.mark.asyncio
    async def test_flipped_position_refuses_and_alerts_once(self):
        flipped_frame = _frame("CRUDEOIL26NOV5500CE", "MCX", -10)
        mock_alert = MagicMock()
        with patch("backend.brokers.broker_apis.fetch_positions",
                   return_value=[flipped_frame]), \
             patch("backend.shared.helpers.alert_utils.send_order_failure_alert", mock_alert):
            verdict = await _verify_close_resume_after_fill_reconcile(
                9804, "ZG0790", "CRUDEOIL26NOV5500CE", "MCX", "SELL", 5,
                source="halt-deferred-chase-recovery",
            )
        assert verdict == "fail"
        mock_alert.assert_called_once()
        assert mock_alert.call_args.kwargs["source"] == "halt-deferred-chase-recovery"

    @pytest.mark.asyncio
    async def test_stale_data_fails_closed(self):
        stale_frame = _frame("CRUDEOIL26NOV5500CE", "MCX", 10)
        stale_frame.attrs["stale"] = True
        mock_alert = MagicMock()
        with patch("backend.brokers.broker_apis.fetch_positions",
                   return_value=[stale_frame]), \
             patch("backend.shared.helpers.alert_utils.send_order_failure_alert", mock_alert):
            verdict = await _verify_close_resume_after_fill_reconcile(
                9805, "ZG0790", "CRUDEOIL26NOV5500CE", "MCX", "SELL", 5,
                source="halt-deferred-chase-recovery",
            )
        assert verdict == "fail"
        mock_alert.assert_called_once()

    @pytest.mark.asyncio
    async def test_fetch_exception_fails_closed(self):
        mock_alert = MagicMock()
        with patch("backend.brokers.broker_apis.fetch_positions",
                   side_effect=RuntimeError("broker down")), \
             patch("backend.shared.helpers.alert_utils.send_order_failure_alert", mock_alert):
            verdict = await _verify_close_resume_after_fill_reconcile(
                9806, "ZG0790", "CRUDEOIL26NOV5500CE", "MCX", "SELL", 5,
                source="halt-deferred-chase-recovery",
            )
        assert verdict == "fail"
        mock_alert.assert_called_once()


# ═══════════════════════════════════════════════════════════════════════
# 2. background._recover_one_live_chase_row() — the verify gate wiring
# ═══════════════════════════════════════════════════════════════════════

def _live_chase_row(**kw) -> SimpleNamespace:
    base = dict(
        id=9701, status="OPEN", engine="live", intent="close",
        account="ZG0790", symbol="CRUDEOIL26NOV5500CE", exchange="MCX",
        transaction_type="SELL", quantity=5, product="NRML",
        broker_order_id="", filled_quantity=0, fill_price=0.0,
        agent_id=None,
    )
    base.update(kw)
    return SimpleNamespace(**base)


class TestRecoverOneLiveChaseRowDefaultUnchanged:
    @pytest.mark.asyncio
    async def test_default_false_launches_unconditionally_even_on_mismatch(self):
        """Regression: with the new kwarg left at its default (the
        boot-time `recover_live_chases()` caller), behaviour is
        byte-for-byte unchanged from before this fix — no position
        check at all, chase launches regardless of what the broker
        position shows."""
        from backend.api import background as bg

        row = _live_chase_row()
        mismatched_frame = _frame("CRUDEOIL26NOV5500CE", "MCX", 0)
        mock_chase_order = AsyncMock()

        with patch("backend.brokers.broker_apis.fetch_positions",
                   return_value=[mismatched_frame]), \
             patch("backend.api.algo.chase.chase_order", mock_chase_order):
            result = await bg._recover_one_live_chase_row(row)
            await asyncio.sleep(0)

        assert result == "launched"
        mock_chase_order.assert_called_once()


class TestRecoverOneLiveChaseRowVerifyGateOpenIntentUnaffected:
    @pytest.mark.asyncio
    async def test_open_intent_row_never_runs_the_position_check(self):
        """An open-intent row has no 'is this still a valid close'
        question — the gate must not run `_verify_close_still_valid_
        with_net()` for it at all, even when verify_close_before_resume
        is True."""
        from backend.api import background as bg

        row = _live_chase_row(intent=None)
        mock_fetch = MagicMock()
        mock_chase_order = AsyncMock()

        with patch("backend.brokers.broker_apis.fetch_positions", mock_fetch), \
             patch("backend.api.algo.chase.chase_order", mock_chase_order):
            result = await bg._recover_one_live_chase_row(
                row, verify_close_before_resume=True,
            )
            await asyncio.sleep(0)

        assert result == "launched"
        mock_fetch.assert_not_called()
        mock_chase_order.assert_called_once()


class TestRecoverOneLiveChaseRowVerifyGateCloseIntent:
    @pytest.mark.asyncio
    async def test_ok_position_still_launches_even_with_resting_broker_order(self):
        """Regression guard: the new gate must NOT reuse G2's own
        eligibility rule (which skips any row with a non-empty
        broker_order_id) — a resting order is the NORMAL shape for a
        HALT-deferred row, and a still-valid close must still resume."""
        from backend.api import background as bg

        row = _live_chase_row(broker_order_id="999111")
        mock_reconcile = AsyncMock(return_value=(0, 0.0))
        valid_frame = _frame("CRUDEOIL26NOV5500CE", "MCX", 10)
        mock_chase_order = AsyncMock()

        with patch("backend.api.background._recover_chase_already_filled",
                   mock_reconcile), \
             patch("backend.brokers.broker_apis.fetch_positions",
                   return_value=[valid_frame]), \
             patch("backend.api.algo.chase.chase_order", mock_chase_order):
            result = await bg._recover_one_live_chase_row(
                row, verify_close_before_resume=True,
            )
            await asyncio.sleep(0)

        assert result == "launched"
        mock_chase_order.assert_called_once()

    @pytest.mark.asyncio
    async def test_flat_position_refuses_never_launches_chase_order(self):
        from backend.api import background as bg

        row = _live_chase_row()
        mock_reconcile = AsyncMock(return_value=(0, 0.0))
        flat_frame = _frame("CRUDEOIL26NOV5500CE", "MCX", 0)
        mock_chase_order = AsyncMock()
        mock_alert = MagicMock()

        with patch("backend.api.background._recover_chase_already_filled",
                   mock_reconcile), \
             patch("backend.brokers.broker_apis.fetch_positions",
                   return_value=[flat_frame]), \
             patch("backend.api.algo.chase.chase_order", mock_chase_order), \
             patch("backend.shared.helpers.alert_utils.send_order_failure_alert", mock_alert):
            result = await bg._recover_one_live_chase_row(
                row, verify_close_before_resume=True,
            )

        assert result == "refused"
        mock_chase_order.assert_not_called()
        mock_alert.assert_called_once()

    @pytest.mark.asyncio
    async def test_mismatched_position_refuses_never_launches_chase_order(self):
        """This is the headline scenario from the finding: the operator
        halts live trading, reverses the position some other way, then
        lifts HALT — the stale close-intent row must NOT be resumed."""
        from backend.api import background as bg

        row = _live_chase_row()
        mock_reconcile = AsyncMock(return_value=(0, 0.0))
        flipped_frame = _frame("CRUDEOIL26NOV5500CE", "MCX", -10)
        mock_chase_order = AsyncMock()

        with patch("backend.api.background._recover_chase_already_filled",
                   mock_reconcile), \
             patch("backend.brokers.broker_apis.fetch_positions",
                   return_value=[flipped_frame]), \
             patch("backend.api.algo.chase.chase_order", mock_chase_order), \
             patch("backend.shared.helpers.alert_utils.send_order_failure_alert"):
            result = await bg._recover_one_live_chase_row(
                row, verify_close_before_resume=True,
            )

        assert result == "refused"
        mock_chase_order.assert_not_called()

    @pytest.mark.asyncio
    async def test_unverifiable_fill_state_never_even_reaches_the_gate(self):
        from backend.api import background as bg

        row = _live_chase_row()
        mock_reconcile = AsyncMock(return_value=None)
        mock_fetch = MagicMock()
        mock_chase_order = AsyncMock()

        with patch("backend.api.background._recover_chase_already_filled",
                   mock_reconcile), \
             patch("backend.brokers.broker_apis.fetch_positions", mock_fetch), \
             patch("backend.api.algo.chase.chase_order", mock_chase_order):
            result = await bg._recover_one_live_chase_row(
                row, verify_close_before_resume=True,
            )

        assert result == "skipped_unverifiable"
        mock_fetch.assert_not_called()
        mock_chase_order.assert_not_called()


# ═══════════════════════════════════════════════════════════════════════
# 3. background._recover_halt_deferred_live_chases_once() — end to end
# ═══════════════════════════════════════════════════════════════════════

def _deferred_row(**kw) -> SimpleNamespace:
    base = dict(
        id=9710, status="OPEN", engine="live", intent="close",
        account="ZG0790", symbol="CRUDEOIL26NOV5500CE", exchange="MCX",
        transaction_type="SELL", quantity=5, product="NRML",
        broker_order_id="", filled_quantity=0, fill_price=0.0,
        agent_id=None,
    )
    base.update(kw)
    return SimpleNamespace(**base)


def _single_row_session(row):
    result = MagicMock()
    result.scalar_one_or_none.return_value = row
    session = AsyncMock()
    session.__aenter__ = AsyncMock(return_value=session)
    session.__aexit__ = AsyncMock(return_value=False)
    session.execute = AsyncMock(return_value=result)
    return session


class TestRecoverHaltDeferredLiveChasesOnceVerifyWiring:
    def setup_method(self):
        from backend.api import background as bg
        bg._HALT_DEFERRED_LIVE_CHASE_ROWS.clear()

    def teardown_method(self):
        from backend.api import background as bg
        bg._HALT_DEFERRED_LIVE_CHASE_ROWS.clear()

    @pytest.mark.asyncio
    async def test_original_bug_closed_stale_close_intent_never_resumed_against_flat_book(self):
        """End-to-end through the REAL `_recover_halt_deferred_live_
        chases_once()` call chain (not the isolated helper): a
        HALT-deferred close-intent row whose position has genuinely gone
        flat since deferral must not be resumed — this is the exact
        confirmed failure scenario from the finding."""
        from backend.api import background as bg

        bg._HALT_DEFERRED_LIVE_CHASE_ROWS.add(9710)
        row = _deferred_row(id=9710)
        session = _single_row_session(row)
        flat_frame = _frame("CRUDEOIL26NOV5500CE", "MCX", 0)
        mock_chase_order = AsyncMock()
        mock_alert = MagicMock()

        with patch("backend.api.background.async_session", return_value=session), \
             patch("backend.shared.helpers.utils.is_prod_branch", return_value=True), \
             patch("backend.shared.helpers.settings.get_bool_fresh",
                   new=AsyncMock(return_value=False)), \
             patch("backend.api.algo.chase.is_chase_active", return_value=False), \
             patch("backend.brokers.broker_apis.fetch_positions",
                   return_value=[flat_frame]), \
             patch("backend.api.algo.chase.chase_order", mock_chase_order), \
             patch("backend.shared.helpers.alert_utils.send_order_failure_alert", mock_alert):
            resumed = await bg._recover_halt_deferred_live_chases_once()

        assert resumed == 0
        mock_chase_order.assert_not_called()
        mock_alert.assert_called_once()
        assert 9710 not in bg._HALT_DEFERRED_LIVE_CHASE_ROWS, (
            "a refused resume must be discarded, not retried forever"
        )

    @pytest.mark.asyncio
    async def test_still_valid_close_resumes_exactly_as_before_this_fix(self):
        from backend.api import background as bg

        bg._HALT_DEFERRED_LIVE_CHASE_ROWS.add(9711)
        row = _deferred_row(id=9711)
        session = _single_row_session(row)
        valid_frame = _frame("CRUDEOIL26NOV5500CE", "MCX", 10)
        mock_chase_order = AsyncMock()

        with patch("backend.api.background.async_session", return_value=session), \
             patch("backend.shared.helpers.utils.is_prod_branch", return_value=True), \
             patch("backend.shared.helpers.settings.get_bool_fresh",
                   new=AsyncMock(return_value=False)), \
             patch("backend.api.algo.chase.is_chase_active", return_value=False), \
             patch("backend.brokers.broker_apis.fetch_positions",
                   return_value=[valid_frame]), \
             patch("backend.api.algo.chase.chase_order", mock_chase_order):
            resumed = await bg._recover_halt_deferred_live_chases_once()
            await asyncio.sleep(0)

        assert resumed == 1
        mock_chase_order.assert_called_once()
        assert 9711 not in bg._HALT_DEFERRED_LIVE_CHASE_ROWS

    @pytest.mark.asyncio
    async def test_mismatched_position_refused_and_discarded_not_retried(self):
        from backend.api import background as bg

        bg._HALT_DEFERRED_LIVE_CHASE_ROWS.add(9712)
        row = _deferred_row(id=9712)
        session = _single_row_session(row)
        flipped_frame = _frame("CRUDEOIL26NOV5500CE", "MCX", -10)
        mock_chase_order = AsyncMock()

        with patch("backend.api.background.async_session", return_value=session), \
             patch("backend.shared.helpers.utils.is_prod_branch", return_value=True), \
             patch("backend.shared.helpers.settings.get_bool_fresh",
                   new=AsyncMock(return_value=False)), \
             patch("backend.api.algo.chase.is_chase_active", return_value=False), \
             patch("backend.brokers.broker_apis.fetch_positions",
                   return_value=[flipped_frame]), \
             patch("backend.api.algo.chase.chase_order", mock_chase_order), \
             patch("backend.shared.helpers.alert_utils.send_order_failure_alert"):
            resumed = await bg._recover_halt_deferred_live_chases_once()

        assert resumed == 0
        mock_chase_order.assert_not_called()
        assert 9712 not in bg._HALT_DEFERRED_LIVE_CHASE_ROWS, (
            "a 'fail' verdict must be discarded too — never retried forever"
        )

    @pytest.mark.asyncio
    async def test_unverifiable_fill_state_stays_in_the_set_for_retry(self):
        """A broker-read failure during `_recover_chase_already_filled()`
        (e.g. a resting order's status could not be confirmed) must
        leave the row in the deferred set for a later pass — unchanged
        from the pre-fix contract."""
        from backend.api import background as bg

        bg._HALT_DEFERRED_LIVE_CHASE_ROWS.add(9713)
        row = _deferred_row(id=9713, broker_order_id="555222")
        session = _single_row_session(row)
        mock_chase_order = AsyncMock()

        with patch("backend.api.background.async_session", return_value=session), \
             patch("backend.shared.helpers.utils.is_prod_branch", return_value=True), \
             patch("backend.shared.helpers.settings.get_bool_fresh",
                   new=AsyncMock(return_value=False)), \
             patch("backend.api.algo.chase.is_chase_active", return_value=False), \
             patch("backend.api.algo.chase._order_status",
                   side_effect=RuntimeError("broker down")), \
             patch("backend.api.algo.chase.chase_order", mock_chase_order):
            resumed = await bg._recover_halt_deferred_live_chases_once()

        assert resumed == 0
        mock_chase_order.assert_not_called()
        assert 9713 in bg._HALT_DEFERRED_LIVE_CHASE_ROWS, (
            "an unverifiable fill-state read must stay in the set for a retry"
        )

    @pytest.mark.asyncio
    async def test_open_intent_deferred_row_unaffected_by_the_new_gate(self):
        """Regression: an open-intent HALT-deferred row resumes exactly
        as before this fix — the new position check is close-intent
        only."""
        from backend.api import background as bg

        bg._HALT_DEFERRED_LIVE_CHASE_ROWS.add(9714)
        row = _deferred_row(id=9714, intent=None)
        session = _single_row_session(row)
        mock_fetch = MagicMock()
        mock_chase_order = AsyncMock()

        with patch("backend.api.background.async_session", return_value=session), \
             patch("backend.shared.helpers.utils.is_prod_branch", return_value=True), \
             patch("backend.shared.helpers.settings.get_bool_fresh",
                   new=AsyncMock(return_value=False)), \
             patch("backend.api.algo.chase.is_chase_active", return_value=False), \
             patch("backend.brokers.broker_apis.fetch_positions", mock_fetch), \
             patch("backend.api.algo.chase.chase_order", mock_chase_order):
            resumed = await bg._recover_halt_deferred_live_chases_once()
            await asyncio.sleep(0)

        assert resumed == 1
        mock_fetch.assert_not_called()
        mock_chase_order.assert_called_once()
        assert 9714 not in bg._HALT_DEFERRED_LIVE_CHASE_ROWS
