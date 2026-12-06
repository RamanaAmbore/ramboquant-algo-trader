"""G2 (audit-2, 2026-12) — the stuck-OPEN deferred retry path resumes a
close-intent chase with no fresh position check at all, a PRE-EXISTING
gap G1's own HALT fix (audit-2, 2026-12) widened the exposure window
for: a stuck-OPEN row can now sit unresolved for the full duration of a
HALT episode (potentially hours), a process restart, or several sweep
passes, before this retry ever fires — during which the live position
can genuinely change underneath it (operator halts live trading, then
flattens or reverses the position some other way, then lifts HALT).

Fix: `background._stuck_open_retry_chase()` now calls
`order_release._verify_stuck_open_resume()` first, which re-verifies the
claimed close against a FRESH broker position read (reusing
`_verify_close_still_valid_with_net()`, the same sign + magnitude +
fail-closed-on-stale-data rule `release_repeated_rejection_hold()`'s own
`_verify_close_still_valid` already applies) before `_chase_released()`
is ever reached.

Covers:
  - `order_release._verify_close_still_valid_with_net()`: the new
    (ok, reason, net) helper `_verify_close_still_valid()` now wraps —
    its own (bool, str) contract and exact reason strings are unchanged
    (regression, pinned here in addition to the pre-existing
    `test_order_release_close_intent_reverify.py` suite).
  - `order_release._verify_stuck_open_resume()`: the four-way verdict
    ("ok" / "flat" / "fail" / "skip") — a fresh flat (net==0) read
    auto-resolves the row and alerts once; a fresh non-flat mismatch (or
    a failed/stale read) refuses and alerts once, leaving the row OPEN;
    a benign race (row no longer OPEN / already has a broker order /
    already chase-active) skips silently; a position that still
    supports the close returns "ok" with zero mutation and zero alert.
  - `background._stuck_open_retry_chase()`: wires the new check in front
    of `_chase_released()` — only "ok" proceeds to it; "fail" also marks
    the row in `_STUCK_OPEN_ALERTED` so the sweep's own generic
    "still stuck after retry" CRITICAL alert does not fire a second,
    redundant alert for the same row; "flat"/"skip" do nothing further.
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pandas as pd
import pytest

from backend.api.algo.order_release import (
    _verify_close_still_valid,
    _verify_close_still_valid_with_net,
    _verify_stuck_open_resume,
)


def _frame(symbol: str, exchange: str, quantity: int) -> "pd.DataFrame":
    return pd.DataFrame([{
        "tradingsymbol": symbol, "exchange": exchange, "quantity": quantity,
    }])


# ═══════════════════════════════════════════════════════════════════════
# 1. _verify_close_still_valid_with_net() — new helper, plus the
#    unchanged-wrapper regression for _verify_close_still_valid()
# ═══════════════════════════════════════════════════════════════════════

class TestVerifyCloseStillValidWithNet:
    @pytest.mark.asyncio
    async def test_nothing_remaining_returns_net_none(self):
        ok, why, net = await _verify_close_still_valid_with_net(
            "ZG0790", "X", "NFO", "SELL", 0,
        )
        assert ok is True
        assert "nothing remaining" in why
        assert net is None

    @pytest.mark.asyncio
    async def test_ok_case_returns_the_observed_net(self):
        frame = _frame("NIFTY24APR25000CE", "NFO", 40)
        with patch("backend.brokers.broker_apis.fetch_positions", return_value=[frame]):
            ok, why, net = await _verify_close_still_valid_with_net(
                "ZG0790", "NIFTY24APR25000CE", "NFO", "SELL", 30,
            )
        assert ok is True
        assert net == 40

    @pytest.mark.asyncio
    async def test_flat_position_returns_net_zero_not_ok(self):
        frame = _frame("NIFTY24APR25000CE", "NFO", 0)
        with patch("backend.brokers.broker_apis.fetch_positions", return_value=[frame]):
            ok, why, net = await _verify_close_still_valid_with_net(
                "ZG0790", "NIFTY24APR25000CE", "NFO", "SELL", 30,
            )
        assert ok is False
        assert net == 0
        assert "position no longer supports close" in why

    @pytest.mark.asyncio
    async def test_flipped_position_returns_the_nonzero_net(self):
        frame = _frame("NIFTY24APR25000CE", "NFO", -15)
        with patch("backend.brokers.broker_apis.fetch_positions", return_value=[frame]):
            ok, why, net = await _verify_close_still_valid_with_net(
                "ZG0790", "NIFTY24APR25000CE", "NFO", "SELL", 30,
            )
        assert ok is False
        assert net == -15

    @pytest.mark.asyncio
    async def test_stale_data_returns_net_none_never_zero(self):
        """A fail-closed stale/unreliable read must never report net=0 —
        that would let a caller mistake "we could not tell" for "the
        position is genuinely flat"."""
        frame = _frame("NIFTY24APR25000CE", "NFO", 40)
        frame.attrs["stale"] = True
        with patch("backend.brokers.broker_apis.fetch_positions", return_value=[frame]):
            ok, why, net = await _verify_close_still_valid_with_net(
                "ZG0790", "NIFTY24APR25000CE", "NFO", "SELL", 30,
            )
        assert ok is False
        assert net is None

    @pytest.mark.asyncio
    async def test_fetch_exception_returns_net_none(self):
        with patch("backend.brokers.broker_apis.fetch_positions",
                   side_effect=RuntimeError("broker down")):
            ok, why, net = await _verify_close_still_valid_with_net(
                "ZG0790", "NIFTY24APR25000CE", "NFO", "SELL", 30,
            )
        assert ok is False
        assert net is None


class TestVerifyCloseStillValidWrapperUnchanged:
    """`_verify_close_still_valid()` must stay a byte-for-byte-identical
    (bool, str) view onto the new helper — regression guard on top of the
    pre-existing `test_order_release_close_intent_reverify.py` suite,
    which is unmodified and still green."""

    @pytest.mark.asyncio
    async def test_signature_and_reason_text_unchanged_for_flat(self):
        frame = _frame("NIFTY24APR25000CE", "NFO", 0)
        with patch("backend.brokers.broker_apis.fetch_positions", return_value=[frame]):
            ok, why = await _verify_close_still_valid(
                "ZG0790", "NIFTY24APR25000CE", "NFO", "SELL", 30,
            )
        assert ok is False
        assert why == "position no longer supports close: net=0, remaining=30, side=SELL"


# ═══════════════════════════════════════════════════════════════════════
# 2. _verify_stuck_open_resume() — the four-way verdict
# ═══════════════════════════════════════════════════════════════════════

def _stuck_row(**kw) -> SimpleNamespace:
    base = dict(
        id=9601, status="OPEN", broker_order_id="", mode="live", agent_id=42,
        account="ZG0790", symbol="CRUDEOIL26NOV5500CE", exchange="MCX",
        transaction_type="SELL", quantity=5, filled_quantity=0, product="NRML",
        hold_json=None,
        detail="Pending: expiry close · released by auto-release at 2026-12-05T10:00:00+00:00",
    )
    base.update(kw)
    return SimpleNamespace(**base)


def _mock_session(row):
    _result = MagicMock()
    _result.scalar_one_or_none.return_value = row
    mock_session = AsyncMock()
    mock_session.__aenter__ = AsyncMock(return_value=mock_session)
    mock_session.__aexit__ = AsyncMock(return_value=False)
    mock_session.execute = AsyncMock(return_value=_result)
    mock_session.commit = AsyncMock()
    return mock_session


class TestVerifyStuckOpenResumeOk:
    @pytest.mark.asyncio
    async def test_position_still_supports_close_returns_ok_no_mutation_no_alert(self):
        row = _stuck_row()
        mock_session = _mock_session(row)
        valid_frame = _frame("CRUDEOIL26NOV5500CE", "MCX", 10)  # remaining=5, net=10
        mock_alert = MagicMock()

        with patch("backend.api.database.async_session", return_value=mock_session), \
             patch("backend.api.algo.chase.is_chase_active", return_value=False), \
             patch("backend.brokers.broker_apis.fetch_positions", return_value=[valid_frame]), \
             patch("backend.shared.helpers.alert_utils.send_order_failure_alert", mock_alert):
            verdict = await _verify_stuck_open_resume(row.id, actor="auto-release")

        assert verdict == "ok"
        assert row.status == "OPEN"
        mock_alert.assert_not_called()


class TestVerifyStuckOpenResumeFlat:
    @pytest.mark.asyncio
    async def test_fresh_flat_read_auto_resolves_and_alerts_once(self):
        row = _stuck_row()
        mock_session = _mock_session(row)
        flat_frame = _frame("CRUDEOIL26NOV5500CE", "MCX", 0)
        mock_alert = MagicMock()

        with patch("backend.api.database.async_session", return_value=mock_session), \
             patch("backend.api.algo.chase.is_chase_active", return_value=False), \
             patch("backend.brokers.broker_apis.fetch_positions", return_value=[flat_frame]), \
             patch("backend.api.algo.order_events.write_event", new_callable=AsyncMock), \
             patch("backend.shared.helpers.alert_utils.send_order_failure_alert", mock_alert):
            verdict = await _verify_stuck_open_resume(row.id, actor="auto-release")

        assert verdict == "flat"
        assert row.status == "CANCELLED"
        assert row.hold_json is None
        mock_session.commit.assert_awaited()
        mock_alert.assert_called_once()
        assert mock_alert.call_args.kwargs["bypass_gates"] is True


class TestVerifyStuckOpenResumeFail:
    @pytest.mark.asyncio
    async def test_wrong_direction_refuses_leaves_row_open_alerts_once(self):
        row = _stuck_row()
        mock_session = _mock_session(row)
        flipped_frame = _frame("CRUDEOIL26NOV5500CE", "MCX", -10)
        mock_alert = MagicMock()

        with patch("backend.api.database.async_session", return_value=mock_session), \
             patch("backend.api.algo.chase.is_chase_active", return_value=False), \
             patch("backend.brokers.broker_apis.fetch_positions", return_value=[flipped_frame]), \
             patch("backend.shared.helpers.alert_utils.send_order_failure_alert", mock_alert):
            verdict = await _verify_stuck_open_resume(row.id, actor="auto-release")

        assert verdict == "fail"
        assert row.status == "OPEN", "a non-flat mismatch must never be auto-resolved"
        mock_session.commit.assert_not_awaited()
        mock_alert.assert_called_once()

    @pytest.mark.asyncio
    async def test_stale_data_fails_closed_never_resumes_blindly(self):
        row = _stuck_row()
        mock_session = _mock_session(row)
        stale_frame = _frame("CRUDEOIL26NOV5500CE", "MCX", 10)
        stale_frame.attrs["stale"] = True
        mock_alert = MagicMock()

        with patch("backend.api.database.async_session", return_value=mock_session), \
             patch("backend.api.algo.chase.is_chase_active", return_value=False), \
             patch("backend.brokers.broker_apis.fetch_positions", return_value=[stale_frame]), \
             patch("backend.shared.helpers.alert_utils.send_order_failure_alert", mock_alert):
            verdict = await _verify_stuck_open_resume(row.id, actor="auto-release")

        assert verdict == "fail"
        assert row.status == "OPEN"
        mock_alert.assert_called_once()

    @pytest.mark.asyncio
    async def test_fetch_exception_fails_closed_never_resumes_blindly(self):
        row = _stuck_row()
        mock_session = _mock_session(row)
        mock_alert = MagicMock()

        with patch("backend.api.database.async_session", return_value=mock_session), \
             patch("backend.api.algo.chase.is_chase_active", return_value=False), \
             patch("backend.brokers.broker_apis.fetch_positions",
                   side_effect=RuntimeError("broker down")), \
             patch("backend.shared.helpers.alert_utils.send_order_failure_alert", mock_alert):
            verdict = await _verify_stuck_open_resume(row.id, actor="auto-release")

        assert verdict == "fail"
        assert row.status == "OPEN"
        mock_alert.assert_called_once()


class TestVerifyStuckOpenResumeSkip:
    @pytest.mark.asyncio
    async def test_row_not_found_skips_silently(self):
        mock_session = _mock_session(None)
        mock_alert = MagicMock()
        mock_fetch = MagicMock()

        with patch("backend.api.database.async_session", return_value=mock_session), \
             patch("backend.api.algo.chase.is_chase_active", return_value=False), \
             patch("backend.brokers.broker_apis.fetch_positions", mock_fetch), \
             patch("backend.shared.helpers.alert_utils.send_order_failure_alert", mock_alert):
            verdict = await _verify_stuck_open_resume(9999, actor="auto-release")

        assert verdict == "skip"
        mock_fetch.assert_not_called()
        mock_alert.assert_not_called()

    @pytest.mark.asyncio
    async def test_row_no_longer_open_skips_silently(self):
        row = _stuck_row(status="CANCELLED")
        mock_session = _mock_session(row)
        mock_fetch = MagicMock()
        mock_alert = MagicMock()

        with patch("backend.api.database.async_session", return_value=mock_session), \
             patch("backend.api.algo.chase.is_chase_active", return_value=False), \
             patch("backend.brokers.broker_apis.fetch_positions", mock_fetch), \
             patch("backend.shared.helpers.alert_utils.send_order_failure_alert", mock_alert):
            verdict = await _verify_stuck_open_resume(row.id, actor="auto-release")

        assert verdict == "skip"
        mock_fetch.assert_not_called()
        mock_alert.assert_not_called()

    @pytest.mark.asyncio
    async def test_row_now_has_a_broker_order_id_skips_silently(self):
        """A chase genuinely placed something between the sweep's own
        SELECT and this re-check — no longer a "nothing was ever placed"
        row, benign race, nothing to verify here."""
        row = _stuck_row(broker_order_id="123456")
        mock_session = _mock_session(row)
        mock_fetch = MagicMock()
        mock_alert = MagicMock()

        with patch("backend.api.database.async_session", return_value=mock_session), \
             patch("backend.api.algo.chase.is_chase_active", return_value=False), \
             patch("backend.brokers.broker_apis.fetch_positions", mock_fetch), \
             patch("backend.shared.helpers.alert_utils.send_order_failure_alert", mock_alert):
            verdict = await _verify_stuck_open_resume(row.id, actor="auto-release")

        assert verdict == "skip"
        mock_fetch.assert_not_called()
        mock_alert.assert_not_called()

    @pytest.mark.asyncio
    async def test_chase_already_active_skips_silently(self):
        row = _stuck_row()
        mock_session = _mock_session(row)
        mock_fetch = MagicMock()
        mock_alert = MagicMock()

        with patch("backend.api.database.async_session", return_value=mock_session), \
             patch("backend.api.algo.chase.is_chase_active", return_value=True), \
             patch("backend.brokers.broker_apis.fetch_positions", mock_fetch), \
             patch("backend.shared.helpers.alert_utils.send_order_failure_alert", mock_alert):
            verdict = await _verify_stuck_open_resume(row.id, actor="auto-release")

        assert verdict == "skip"
        mock_fetch.assert_not_called()
        mock_alert.assert_not_called()


# ═══════════════════════════════════════════════════════════════════════
# 3. background._stuck_open_retry_chase() — wiring the verdict in front
#    of _chase_released()
# ═══════════════════════════════════════════════════════════════════════

class TestStuckOpenRetryChaseWiring:
    def setup_method(self):
        from backend.api import background as bg
        bg._STUCK_OPEN_RETRIED.clear()
        bg._STUCK_OPEN_ALERTED.clear()

    def teardown_method(self):
        from backend.api import background as bg
        bg._STUCK_OPEN_RETRIED.clear()
        bg._STUCK_OPEN_ALERTED.clear()

    @pytest.mark.asyncio
    async def test_ok_verdict_proceeds_to_chase_released(self):
        from backend.api import background as bg

        mock_chase_released = AsyncMock(return_value=None)
        with patch("backend.api.algo.order_release._verify_stuck_open_resume",
                   new=AsyncMock(return_value="ok")), \
             patch("backend.api.algo.order_release._chase_released", mock_chase_released):
            await bg._stuck_open_retry_chase(
                9701, "ZG0790", "CRUDEOIL26NOV5500CE", "MCX", "SELL", 1, "NRML", 42,
            )

        mock_chase_released.assert_called_once()

    @pytest.mark.asyncio
    async def test_flat_verdict_never_calls_chase_released(self):
        from backend.api import background as bg

        mock_chase_released = AsyncMock(return_value=None)
        with patch("backend.api.algo.order_release._verify_stuck_open_resume",
                   new=AsyncMock(return_value="flat")), \
             patch("backend.api.algo.order_release._chase_released", mock_chase_released):
            await bg._stuck_open_retry_chase(
                9702, "ZG0790", "CRUDEOIL26NOV5500CE", "MCX", "SELL", 1, "NRML", 42,
            )

        mock_chase_released.assert_not_called()
        assert 9702 not in bg._STUCK_OPEN_ALERTED

    @pytest.mark.asyncio
    async def test_fail_verdict_never_calls_chase_released_and_marks_alerted(self):
        from backend.api import background as bg

        mock_chase_released = AsyncMock(return_value=None)
        with patch("backend.api.algo.order_release._verify_stuck_open_resume",
                   new=AsyncMock(return_value="fail")), \
             patch("backend.api.algo.order_release._chase_released", mock_chase_released):
            await bg._stuck_open_retry_chase(
                9703, "ZG0790", "CRUDEOIL26NOV5500CE", "MCX", "SELL", 1, "NRML", 42,
            )

        mock_chase_released.assert_not_called()
        assert 9703 in bg._STUCK_OPEN_ALERTED, (
            "must pre-empt the sweep's own generic 'still stuck' CRITICAL "
            "alert from firing a second, redundant alert for this row"
        )

    @pytest.mark.asyncio
    async def test_skip_verdict_never_calls_chase_released_no_state_change(self):
        from backend.api import background as bg

        mock_chase_released = AsyncMock(return_value=None)
        with patch("backend.api.algo.order_release._verify_stuck_open_resume",
                   new=AsyncMock(return_value="skip")), \
             patch("backend.api.algo.order_release._chase_released", mock_chase_released):
            await bg._stuck_open_retry_chase(
                9704, "ZG0790", "CRUDEOIL26NOV5500CE", "MCX", "SELL", 1, "NRML", 42,
            )

        mock_chase_released.assert_not_called()
        assert 9704 not in bg._STUCK_OPEN_ALERTED

    @pytest.mark.asyncio
    async def test_pre_resume_check_crash_is_swallowed_never_calls_chase_released(self):
        from backend.api import background as bg

        mock_chase_released = AsyncMock(return_value=None)
        with patch("backend.api.algo.order_release._verify_stuck_open_resume",
                   new=AsyncMock(side_effect=RuntimeError("db blip"))), \
             patch("backend.api.algo.order_release._chase_released", mock_chase_released):
            await bg._stuck_open_retry_chase(
                9705, "ZG0790", "CRUDEOIL26NOV5500CE", "MCX", "SELL", 1, "NRML", 42,
            )

        mock_chase_released.assert_not_called()
