"""
G2 (audit-2, 2026-12) — auto take-profit arming is HALT-gated.

`_opp_arm_tp_live_place` (`backend/api/routes/orders_place.py`) places a NEW
resting live limit order via `broker.place_order()`, reached from a chase
fill (`chase.py:_ch_maybe_fire_auto_tp`) and from a postback
(`orders_postback.py:_pb_dispatch_take_profit_arm`) — both funnel through the
SAME shared entry point, `_arm_take_profit()`. Per explicit operator
decision, this is gated the same way every other new-broker-action path in
this codebase is: a fresh `get_bool_fresh("execution.halt_live_trading")`
check before `broker.place_order()`, refusing (log + skip, never raise) when
HALT is on.

Investigated whether a HALT-skipped TP needs a dedicated retry mechanism
(see `orders_place.py`'s own module comment immediately above
`_opp_retry_halt_deferred_tp_arms_once` for the full evidence trail) and
confirmed it does: nothing else in this codebase ever re-triggers a TP arm
for an already-persisted TP child row. Built a DB-marker-driven retry
(`_TP_HALT_DEFER_MARKER` in the row's own `detail`), hosted on the EXISTING
`order_poll.py:_task_order_poll` sweep — no new periodic task, no new file
in `background.py`/`order_release.py` (G1's files, untouched by this fix).

Covers:
  - `_opp_arm_tp_live_place`: HALT on defers (marks the row, never calls
    `broker.place_order`, never raises, returns "deferred"); HALT off is an
    unchanged regression ("placed"); non-prod branch never reads the flag.
  - `_opp_mark_tp_halt_deferred`: the DB-marker writer in isolation.
  - `_arm_take_profit`: logs "arm deferred (HALT)", never the misleading
    "armed", when the live path defers; logs "armed" unchanged when it
    doesn't.
  - Both real call paths — `chase.py:_ch_maybe_fire_auto_tp` and
    `orders_postback.py:_pb_dispatch_take_profit_arm` — inherit the gate
    through the shared `_arm_take_profit` entry point, and the
    fire-and-forget task itself never raises (so neither caller's own
    fill-handling flow can ever be broken by a skipped TP arm).
  - `_opp_retry_halt_deferred_tp_arms_once`: no-op while still halted or
    with no deferred rows; resumes a verified-eligible row once HALT lifts;
    skips (never cancels) a row whose close-intent re-verification fails;
    cancels (never retries again) a row whose trading session has rolled
    over.
  - `order_poll.py:_task_order_poll` calls the retry sweep once per
    iteration, gated behind the same idle/closed-hours checks the rest of
    that sweep already uses.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

pytestmark = pytest.mark.asyncio


# ═══════════════════════════════════════════════════════════════════════
# Shared fixtures
# ═══════════════════════════════════════════════════════════════════════

def _mock_session(row):
    _result = MagicMock()
    _result.scalar_one_or_none.return_value = row
    mock_session = AsyncMock()
    mock_session.__aenter__ = AsyncMock(return_value=mock_session)
    mock_session.__aexit__ = AsyncMock(return_value=False)
    mock_session.execute = AsyncMock(return_value=_result)
    mock_session.commit = AsyncMock()
    return mock_session


def _queued_session(results: list):
    session = AsyncMock()
    session.__aenter__ = AsyncMock(return_value=session)
    session.__aexit__ = AsyncMock(return_value=False)
    it = iter(results)

    async def _exec(*a, **k):
        return next(it)

    session.execute = _exec
    session.commit = AsyncMock()
    return session


def _tp_row(**extra) -> SimpleNamespace:
    base = dict(
        id=888, status="OPEN", engine="target", mode="live",
        broker_order_id=None, detail="TP +2% · parent #999",
        account="ZG0790", symbol="NIFTY24APR25000CE", exchange="NFO",
        transaction_type="SELL", quantity=50, initial_price=105.0,
        parent_order_id=999,
        created_at=datetime.now(timezone.utc),
    )
    base.update(extra)
    return SimpleNamespace(**base)


# ═══════════════════════════════════════════════════════════════════════
# 1. _opp_arm_tp_live_place — HALT gate
# ═══════════════════════════════════════════════════════════════════════

class TestOppArmTpLivePlaceHalt:
    async def test_halt_on_defers_before_any_broker_call(self):
        from backend.api.routes.orders_place import _opp_arm_tp_live_place

        mock_broker = MagicMock()
        mock_get_broker_for = MagicMock(return_value=mock_broker)
        mock_mark = AsyncMock(return_value=True)

        with patch("backend.shared.helpers.utils.is_prod_branch", return_value=True), \
             patch("backend.shared.helpers.settings.get_bool_fresh",
                   new=AsyncMock(return_value=True)), \
             patch("backend.api.routes.orders_helpers._broker_for", mock_get_broker_for), \
             patch("backend.api.routes.orders_place._opp_mark_tp_halt_deferred", mock_mark):
            outcome = await _opp_arm_tp_live_place(
                tp_id=888, parent_row_id=999, parent_account="ZG0790",
                parent_symbol="NIFTY24APR25000CE", parent_exchange="NFO",
                tp_side="SELL", qty=50, tp_price=105.0, parent_product="NRML",
            )

        assert outcome == "deferred"
        mock_broker.place_order.assert_not_called()
        mock_get_broker_for.assert_not_called(), (
            "HALT must refuse before even resolving the broker — no "
            "broker-facing work of any kind"
        )
        mock_mark.assert_awaited_once_with(888, 999)

    async def test_halt_off_places_order_unchanged_regression(self):
        from backend.api.routes.orders_place import _opp_arm_tp_live_place

        mock_broker = MagicMock()
        mock_broker.place_order.return_value = "ORDER123"
        mock_broker.translate_qty.side_effect = (
            lambda exc, qty, ls: qty // ls if ls and ls > 1 else qty
        )
        tp_upd_row = SimpleNamespace(id=888, broker_order_id=None)
        mock_session = _mock_session(tp_upd_row)

        with patch("backend.shared.helpers.utils.is_prod_branch", return_value=True), \
             patch("backend.shared.helpers.settings.get_bool_fresh",
                   new=AsyncMock(return_value=False)), \
             patch("backend.api.routes.orders_helpers._broker_for",
                   return_value=mock_broker), \
             patch("backend.brokers.adapters.kite.get_lot_size",
                   new=AsyncMock(return_value=1)), \
             patch("backend.api.database.async_session",
                   return_value=mock_session):
            outcome = await _opp_arm_tp_live_place(
                tp_id=888, parent_row_id=999, parent_account="ZG0790",
                parent_symbol="NIFTY24APR25000CE", parent_exchange="NFO",
                tp_side="SELL", qty=50, tp_price=105.0, parent_product="NRML",
            )

        assert outcome == "placed"
        mock_broker.place_order.assert_called_once()
        assert tp_upd_row.broker_order_id == "ORDER123"

    async def test_non_prod_branch_never_reads_halt_flag(self):
        from backend.api.routes.orders_place import _opp_arm_tp_live_place

        mock_broker = MagicMock()
        mock_broker.place_order.return_value = "ORDER456"
        mock_broker.translate_qty.side_effect = (
            lambda exc, qty, ls: qty // ls if ls and ls > 1 else qty
        )
        mock_get_bool_fresh = AsyncMock(return_value=True)
        tp_upd_row = SimpleNamespace(id=888, broker_order_id=None)
        mock_session = _mock_session(tp_upd_row)

        with patch("backend.shared.helpers.utils.is_prod_branch", return_value=False), \
             patch("backend.shared.helpers.settings.get_bool_fresh", mock_get_bool_fresh), \
             patch("backend.api.routes.orders_helpers._broker_for",
                   return_value=mock_broker), \
             patch("backend.brokers.adapters.kite.get_lot_size",
                   new=AsyncMock(return_value=1)), \
             patch("backend.api.database.async_session",
                   return_value=mock_session):
            outcome = await _opp_arm_tp_live_place(
                tp_id=888, parent_row_id=999, parent_account="ZG0790",
                parent_symbol="NIFTY24APR25000CE", parent_exchange="NFO",
                tp_side="SELL", qty=50, tp_price=105.0, parent_product="NRML",
            )

        mock_get_bool_fresh.assert_not_called()
        assert outcome == "placed"
        mock_broker.place_order.assert_called_once()

    async def test_halt_defer_never_raises_even_on_a_mark_failure(self):
        """The marker write itself failing must not surface as an
        exception out of this function — it already has a blanket
        `except Exception` contract; confirm the halt-defer branch
        inherits it."""
        from backend.api.routes.orders_place import _opp_arm_tp_live_place

        with patch("backend.shared.helpers.utils.is_prod_branch", return_value=True), \
             patch("backend.shared.helpers.settings.get_bool_fresh",
                   new=AsyncMock(return_value=True)), \
             patch("backend.api.routes.orders_place._opp_mark_tp_halt_deferred",
                   new=AsyncMock(side_effect=RuntimeError("db down"))):
            outcome = await _opp_arm_tp_live_place(
                tp_id=888, parent_row_id=999, parent_account="ZG0790",
                parent_symbol="NIFTY24APR25000CE", parent_exchange="NFO",
                tp_side="SELL", qty=50, tp_price=105.0, parent_product="NRML",
            )

        assert outcome == "failed"


# ═══════════════════════════════════════════════════════════════════════
# 2. _opp_mark_tp_halt_deferred — the DB-marker writer
# ═══════════════════════════════════════════════════════════════════════

class TestOppMarkTpHaltDeferred:
    async def test_appends_marker_and_commits(self):
        from backend.api.routes.orders_place import (
            _opp_mark_tp_halt_deferred, _TP_HALT_DEFER_MARKER,
        )

        row = _tp_row(detail="TP +2% · parent #999")
        mock_session = _mock_session(row)

        with patch("backend.api.database.async_session", return_value=mock_session):
            ok = await _opp_mark_tp_halt_deferred(888, 999)

        assert ok is True
        assert _TP_HALT_DEFER_MARKER in row.detail
        mock_session.commit.assert_awaited_once()

    async def test_returns_false_when_row_already_placed(self):
        """Defensive — should never happen in practice (this is the only
        writer that sets this marker), but a row that already got a real
        broker_order_id some other way must never be re-marked."""
        from backend.api.routes.orders_place import _opp_mark_tp_halt_deferred

        row = _tp_row(broker_order_id="ORDER999")
        mock_session = _mock_session(row)

        with patch("backend.api.database.async_session", return_value=mock_session):
            ok = await _opp_mark_tp_halt_deferred(888, 999)

        assert ok is False
        mock_session.commit.assert_not_awaited()

    async def test_returns_false_and_never_raises_when_row_missing(self):
        from backend.api.routes.orders_place import _opp_mark_tp_halt_deferred

        mock_session = _mock_session(None)

        with patch("backend.api.database.async_session", return_value=mock_session):
            ok = await _opp_mark_tp_halt_deferred(888, 999)

        assert ok is False

    async def test_swaps_claimed_marker_for_deferred_rather_than_appending(self):
        """A row mid-retry-attempt (carrying the CLAIMED marker) that gets
        halted again must be re-armed by swapping the claimed marker for
        the deferred one — never by appending a second deferred marker
        alongside it, which would let `detail` grow unbounded across
        repeated halt/retry cycles."""
        from backend.api.routes.orders_place import (
            _opp_mark_tp_halt_deferred, _TP_HALT_DEFER_MARKER,
            _TP_HALT_RETRY_CLAIMED_MARKER,
        )

        row = _tp_row(detail=f"TP +2% · parent #999 · {_TP_HALT_RETRY_CLAIMED_MARKER}")
        mock_session = _mock_session(row)

        with patch("backend.api.database.async_session", return_value=mock_session):
            ok = await _opp_mark_tp_halt_deferred(888, 999)

        assert ok is True
        assert _TP_HALT_DEFER_MARKER in row.detail
        assert _TP_HALT_RETRY_CLAIMED_MARKER not in row.detail


# ═══════════════════════════════════════════════════════════════════════
# 2b. _opp_claim_tp_for_retry — atomic claim before a retry attempt
# ═══════════════════════════════════════════════════════════════════════

class TestOppClaimTpForRetry:
    async def test_claims_row_and_replaces_marker(self):
        from backend.api.routes.orders_place import (
            _opp_claim_tp_for_retry, _TP_HALT_DEFER_MARKER,
            _TP_HALT_RETRY_CLAIMED_MARKER,
        )

        row = _tp_row(detail=f"TP +2% · parent #999 · {_TP_HALT_DEFER_MARKER}")
        mock_session = _mock_session(row)

        with patch("backend.api.database.async_session", return_value=mock_session):
            ok = await _opp_claim_tp_for_retry(888)

        assert ok is True
        assert _TP_HALT_RETRY_CLAIMED_MARKER in row.detail
        assert _TP_HALT_DEFER_MARKER not in row.detail
        mock_session.commit.assert_awaited_once()

    async def test_returns_false_when_marker_absent(self):
        """A row that was never deferred (or already claimed by an
        earlier pass, whose marker is now the CLAIMED one, not the
        deferred one) must never be claimed a second time."""
        from backend.api.routes.orders_place import _opp_claim_tp_for_retry

        row = _tp_row(detail="TP +2% · parent #999")
        mock_session = _mock_session(row)

        with patch("backend.api.database.async_session", return_value=mock_session):
            ok = await _opp_claim_tp_for_retry(888)

        assert ok is False
        mock_session.commit.assert_not_awaited()

    async def test_returns_false_when_already_placed(self):
        from backend.api.routes.orders_place import (
            _opp_claim_tp_for_retry, _TP_HALT_DEFER_MARKER,
        )

        row = _tp_row(
            broker_order_id="ORDER999",
            detail=f"TP +2% · {_TP_HALT_DEFER_MARKER}",
        )
        mock_session = _mock_session(row)

        with patch("backend.api.database.async_session", return_value=mock_session):
            ok = await _opp_claim_tp_for_retry(888)

        assert ok is False
        mock_session.commit.assert_not_awaited()

    async def test_never_raises_on_db_failure(self):
        from backend.api.routes.orders_place import _opp_claim_tp_for_retry

        with patch("backend.api.database.async_session",
                   side_effect=RuntimeError("db down")):
            ok = await _opp_claim_tp_for_retry(888)  # must not raise

        assert ok is False


# ═══════════════════════════════════════════════════════════════════════
# 3. _arm_take_profit — logs the real outcome, never a false "armed"
# ═══════════════════════════════════════════════════════════════════════

def _tp_arm_sessions(parent_qty: int = 50):
    """Build the execute() sequence `_opp_arm_tp_persist_row` (parent lock,
    existing-child count) + `_opl_arm_tp_dispatch` (TP row re-lookup for
    qty) + the live path's own 4th lookup (either
    `_opp_mark_tp_halt_deferred`'s row-lock, or the broker_order_id update
    on a real placement) issue, matching
    `test_arm_take_profit_sub_lot_g1_blocks`'s established pattern of a
    plain `MagicMock()` parent (a `SimpleNamespace` lacks `.exchange`/
    `.symbol`, which `_align_price_to_tick` reads)."""
    mock_parent = MagicMock()
    mock_parent.id = 999
    mock_parent.quantity = parent_qty
    mock_parent.exchange = "NFO"
    mock_parent.symbol = "NIFTY24APR25000CE"
    _parent_result = MagicMock()
    _parent_result.scalar_one_or_none.return_value = mock_parent

    _existing_result = MagicMock()
    _existing_result.scalar_one.return_value = 0

    tp_row = SimpleNamespace(
        id=888, broker_order_id=None, quantity=parent_qty, status="OPEN", detail="",
    )
    _tp_lookup_result = MagicMock()
    _tp_lookup_result.scalar_one_or_none.return_value = tp_row

    _tp_4th_result = MagicMock()
    _tp_4th_result.scalar_one_or_none.return_value = tp_row

    return (
        [_parent_result, _existing_result, _tp_lookup_result, _tp_4th_result],
        tp_row,
    )


class TestArmTakeProfitHaltLogging:
    async def test_logs_deferred_not_armed_when_halted(self):
        from backend.api.routes.orders_place import _arm_take_profit

        results, tp_row = _tp_arm_sessions()
        mock_session = _queued_session(results)
        mock_broker = MagicMock()

        with patch("backend.shared.helpers.utils.is_prod_branch", return_value=True), \
             patch("backend.shared.helpers.settings.get_bool_fresh",
                   new=AsyncMock(return_value=True)), \
             patch("backend.api.database.async_session",
                   return_value=mock_session), \
             patch("backend.api.routes.orders_helpers._broker_for",
                   return_value=mock_broker), \
             patch("backend.api.routes.orders_place.logger") as mock_log:
            await _arm_take_profit(
                parent_row_id=999, parent_account="ZG0790",
                parent_symbol="NIFTY24APR25000CE", parent_exchange="NFO",
                parent_side="BUY", fill_price=100.0, target_pct=0.02,
                target_abs=None, parent_mode="live",
            )

        mock_broker.place_order.assert_not_called()
        armed_calls = [c for c in mock_log.info.call_args_list
                       if "[TP] armed:" in c.args[0]]
        deferred_calls = [c for c in mock_log.info.call_args_list
                          if "[TP] arm deferred (HALT)" in c.args[0]]
        assert not armed_calls, "must never claim armed when HALT deferred it"
        assert deferred_calls, "must log the real deferred outcome"

    async def test_logs_armed_unchanged_when_halt_off_regression(self):
        from backend.api.routes.orders_place import _arm_take_profit

        results, tp_row = _tp_arm_sessions()
        mock_session = _queued_session(results)
        mock_broker = MagicMock()
        mock_broker.place_order.return_value = "ORDER789"
        mock_broker.translate_qty.side_effect = (
            lambda exc, qty, ls: qty // ls if ls and ls > 1 else qty
        )

        with patch("backend.shared.helpers.utils.is_prod_branch", return_value=True), \
             patch("backend.shared.helpers.settings.get_bool_fresh",
                   new=AsyncMock(return_value=False)), \
             patch("backend.api.database.async_session",
                   return_value=mock_session), \
             patch("backend.api.routes.orders_helpers._broker_for",
                   return_value=mock_broker), \
             patch("backend.brokers.adapters.kite.get_lot_size",
                   new=AsyncMock(return_value=1)), \
             patch("backend.api.routes.orders_place.logger") as mock_log:
            await _arm_take_profit(
                parent_row_id=999, parent_account="ZG0790",
                parent_symbol="NIFTY24APR25000CE", parent_exchange="NFO",
                parent_side="BUY", fill_price=100.0, target_pct=0.02,
                target_abs=None, parent_mode="live",
            )

        mock_broker.place_order.assert_called_once()
        armed_calls = [c for c in mock_log.info.call_args_list
                       if "[TP] armed:" in c.args[0]]
        assert armed_calls, "unchanged regression — a real placement still logs armed"


# ═══════════════════════════════════════════════════════════════════════
# 4. Both real call paths inherit the gate through the shared entry point,
#    and the triggering flow itself never raises on a halt-deferred TP.
# ═══════════════════════════════════════════════════════════════════════

class TestCallerFlowsSurviveHaltDeferredTpArm:
    async def test_chase_fill_handling_completes_when_tp_arm_is_halt_deferred(self):
        """`chase.py:_ch_maybe_fire_auto_tp` creates a fire-and-forget task
        wrapping `_arm_take_profit`. Prove that task runs to completion
        with no unhandled exception even while HALT defers the broker
        placement — i.e. a skipped TP arm can never crash chase's own
        terminal-fill handling."""
        from backend.api.algo.chase import _ch_maybe_fire_auto_tp

        snap = {
            "id": 999, "target_pct": 0.02, "target_abs": None,
            "parent_order_id": None, "account": "ZG0790",
            "symbol": "NIFTY24APR25000CE", "exchange": "NFO",
            "transaction_type": "BUY", "product": "NRML", "mode": "live",
            "filled_quantity": 50, "quantity": 50,
        }
        mock_persist = AsyncMock(return_value=(888, "SELL", 102.0))
        mock_mark = AsyncMock(return_value=True)
        # `_opl_arm_tp_dispatch` (NOT patched, so the real HALT-gated code
        # path in `_opp_arm_tp_live_place` genuinely runs) still does its
        # own DB read for the TP row's qty — give it a working session.
        tp_row = SimpleNamespace(id=888, quantity=50)
        qty_result = MagicMock()
        qty_result.scalar_one_or_none.return_value = tp_row
        qty_session = AsyncMock()
        qty_session.__aenter__ = AsyncMock(return_value=qty_session)
        qty_session.__aexit__ = AsyncMock(return_value=False)
        qty_session.execute = AsyncMock(return_value=qty_result)

        with patch("backend.shared.helpers.utils.is_prod_branch", return_value=True), \
             patch("backend.shared.helpers.settings.get_bool_fresh",
                   new=AsyncMock(return_value=True)), \
             patch("backend.api.routes.orders_place._opp_arm_tp_persist_row",
                   mock_persist), \
             patch("backend.api.routes.orders_place._opp_mark_tp_halt_deferred",
                   mock_mark), \
             patch("backend.api.database.async_session", return_value=qty_session):
            created = {}
            real_create_task = asyncio.create_task

            def _capture(coro, **kw):
                t = real_create_task(coro, **kw)
                created["task"] = t
                return t

            with patch("asyncio.create_task", side_effect=_capture):
                _ch_maybe_fire_auto_tp(snap, 100.0)

            # The fill-handling call itself (`_ch_maybe_fire_auto_tp`) has
            # already returned here with no exception — proving it never
            # blocks on, or is broken by, the TP arm. Now await the
            # fire-and-forget task itself to prove IT also never raises.
            await created["task"]

        mock_mark.assert_awaited_once()

    async def test_postback_handling_completes_when_tp_arm_is_halt_deferred(self):
        """Same proof, for `orders_postback.py:_pb_dispatch_take_profit_arm`."""
        from backend.api.routes.orders_postback import _pb_dispatch_take_profit_arm

        row = SimpleNamespace(
            id=999, account="ZG0790", symbol="NIFTY24APR25000CE",
            exchange="NFO", transaction_type="BUY", fill_price=100.0,
            target_pct=0.02, target_abs=None, mode="live", product="NRML",
            filled_quantity=50,
        )
        mock_persist = AsyncMock(return_value=(888, "SELL", 102.0))
        mock_mark = AsyncMock(return_value=True)
        tp_row = SimpleNamespace(id=888, quantity=50)
        qty_result = MagicMock()
        qty_result.scalar_one_or_none.return_value = tp_row
        qty_session = AsyncMock()
        qty_session.__aenter__ = AsyncMock(return_value=qty_session)
        qty_session.__aexit__ = AsyncMock(return_value=False)
        qty_session.execute = AsyncMock(return_value=qty_result)

        with patch("backend.shared.helpers.utils.is_prod_branch", return_value=True), \
             patch("backend.shared.helpers.settings.get_bool_fresh",
                   new=AsyncMock(return_value=True)), \
             patch("backend.api.routes.orders_place._opp_arm_tp_persist_row",
                   mock_persist), \
             patch("backend.api.routes.orders_place._opp_mark_tp_halt_deferred",
                   mock_mark), \
             patch("backend.api.database.async_session", return_value=qty_session):
            created = {}
            real_create_task = asyncio.create_task

            def _capture(coro, **kw):
                t = real_create_task(coro, **kw)
                created["task"] = t
                return t

            with patch("asyncio.create_task", side_effect=_capture):
                _pb_dispatch_take_profit_arm(row)

            await created["task"]

        mock_mark.assert_awaited_once()


# ═══════════════════════════════════════════════════════════════════════
# 5. _opp_retry_halt_deferred_tp_arms_once — the HALT-deferred retry sweep
# ═══════════════════════════════════════════════════════════════════════

class TestOppRetryHaltDeferredTpArmsOnce:
    async def test_noop_while_still_halted_no_db_query(self):
        from backend.api.routes.orders_place import _opp_retry_halt_deferred_tp_arms_once

        mock_session_ctor = MagicMock()
        with patch("backend.shared.helpers.utils.is_prod_branch", return_value=True), \
             patch("backend.shared.helpers.settings.get_bool_fresh",
                   new=AsyncMock(return_value=True)), \
             patch("backend.api.database.async_session", mock_session_ctor):
            resumed = await _opp_retry_halt_deferred_tp_arms_once()

        assert resumed == 0
        mock_session_ctor.assert_not_called()

    async def test_noop_when_no_deferred_rows(self):
        from backend.api.routes.orders_place import _opp_retry_halt_deferred_tp_arms_once

        result = MagicMock()
        result.scalars.return_value.all.return_value = []
        session = AsyncMock()
        session.__aenter__ = AsyncMock(return_value=session)
        session.__aexit__ = AsyncMock(return_value=False)
        session.execute = AsyncMock(return_value=result)

        with patch("backend.shared.helpers.utils.is_prod_branch", return_value=True), \
             patch("backend.shared.helpers.settings.get_bool_fresh",
                   new=AsyncMock(return_value=False)), \
             patch("backend.api.database.async_session", return_value=session):
            resumed = await _opp_retry_halt_deferred_tp_arms_once()

        assert resumed == 0

    async def test_resumes_verified_row_once_halt_lifted(self):
        from backend.api.routes.orders_place import _opp_retry_halt_deferred_tp_arms_once

        row = _tp_row()
        result = MagicMock()
        result.scalars.return_value.all.return_value = [row]
        session = AsyncMock()
        session.__aenter__ = AsyncMock(return_value=session)
        session.__aexit__ = AsyncMock(return_value=False)
        session.execute = AsyncMock(return_value=result)

        parent = SimpleNamespace(id=999, product="NRML")
        mock_place = AsyncMock(return_value="placed")
        mock_claim = AsyncMock(return_value=True)

        with patch("backend.shared.helpers.utils.is_prod_branch", return_value=True), \
             patch("backend.shared.helpers.settings.get_bool_fresh",
                   new=AsyncMock(return_value=False)), \
             patch("backend.api.database.async_session", return_value=session), \
             patch("backend.api.routes.orders_place._opp_fetch_parent_row",
                   new=AsyncMock(return_value=parent)), \
             patch("backend.api.routes.orders_place._verify_close_intent",
                   new=AsyncMock(return_value=True)), \
             patch("backend.api.routes.orders_place._opp_claim_tp_for_retry",
                   mock_claim), \
             patch("backend.api.routes.orders_place._opp_arm_tp_live_place",
                   mock_place), \
             patch("backend.api.routes.orders_place._opp_cancel_stale_tp_row",
                   new=AsyncMock()) as mock_cancel:
            resumed = await _opp_retry_halt_deferred_tp_arms_once()

        assert resumed == 1
        mock_claim.assert_awaited_once_with(row.id)
        mock_place.assert_awaited_once()
        mock_cancel.assert_not_awaited()

    async def test_skips_placement_when_claim_fails(self):
        """`_opp_claim_tp_for_retry` returning False (row already claimed
        by, or resolved by, something else since the candidate scan) must
        skip placement entirely — never place on an unclaimed row."""
        from backend.api.routes.orders_place import _opp_retry_halt_deferred_tp_arms_once

        row = _tp_row()
        result = MagicMock()
        result.scalars.return_value.all.return_value = [row]
        session = AsyncMock()
        session.__aenter__ = AsyncMock(return_value=session)
        session.__aexit__ = AsyncMock(return_value=False)
        session.execute = AsyncMock(return_value=result)

        parent = SimpleNamespace(id=999, product="NRML")
        mock_place = AsyncMock()

        with patch("backend.shared.helpers.utils.is_prod_branch", return_value=True), \
             patch("backend.shared.helpers.settings.get_bool_fresh",
                   new=AsyncMock(return_value=False)), \
             patch("backend.api.database.async_session", return_value=session), \
             patch("backend.api.routes.orders_place._opp_fetch_parent_row",
                   new=AsyncMock(return_value=parent)), \
             patch("backend.api.routes.orders_place._verify_close_intent",
                   new=AsyncMock(return_value=True)), \
             patch("backend.api.routes.orders_place._opp_claim_tp_for_retry",
                   new=AsyncMock(return_value=False)), \
             patch("backend.api.routes.orders_place._opp_arm_tp_live_place",
                   mock_place):
            resumed = await _opp_retry_halt_deferred_tp_arms_once()

        assert resumed == 0
        mock_place.assert_not_awaited()

    async def test_skips_without_cancelling_when_close_intent_fails(self):
        """A position mismatch (or an unresolvable position fetch, which
        fails the SAME check closed) must leave the row alone — skipped,
        retried again next sweep — never cancelled, since a transient
        fetch error must not permanently abandon a legitimate retry."""
        from backend.api.routes.orders_place import _opp_retry_halt_deferred_tp_arms_once

        row = _tp_row()
        result = MagicMock()
        result.scalars.return_value.all.return_value = [row]
        session = AsyncMock()
        session.__aenter__ = AsyncMock(return_value=session)
        session.__aexit__ = AsyncMock(return_value=False)
        session.execute = AsyncMock(return_value=result)

        parent = SimpleNamespace(id=999, product="NRML")
        mock_place = AsyncMock()

        with patch("backend.shared.helpers.utils.is_prod_branch", return_value=True), \
             patch("backend.shared.helpers.settings.get_bool_fresh",
                   new=AsyncMock(return_value=False)), \
             patch("backend.api.database.async_session", return_value=session), \
             patch("backend.api.routes.orders_place._opp_fetch_parent_row",
                   new=AsyncMock(return_value=parent)), \
             patch("backend.api.routes.orders_place._verify_close_intent",
                   new=AsyncMock(return_value=False)), \
             patch("backend.api.routes.orders_place._opp_arm_tp_live_place",
                   mock_place), \
             patch("backend.api.routes.orders_place._opp_cancel_stale_tp_row",
                   new=AsyncMock()) as mock_cancel:
            resumed = await _opp_retry_halt_deferred_tp_arms_once()

        assert resumed == 0
        mock_place.assert_not_awaited()
        mock_cancel.assert_not_awaited()

    async def test_cancels_row_whose_session_rolled_over(self):
        from backend.api.routes.orders_place import _opp_retry_halt_deferred_tp_arms_once

        stale_row = _tp_row(
            created_at=datetime.now(timezone.utc) - timedelta(days=2)
        )
        result = MagicMock()
        result.scalars.return_value.all.return_value = [stale_row]
        session = AsyncMock()
        session.__aenter__ = AsyncMock(return_value=session)
        session.__aexit__ = AsyncMock(return_value=False)
        session.execute = AsyncMock(return_value=result)

        mock_verify = AsyncMock()
        mock_place = AsyncMock()

        with patch("backend.shared.helpers.utils.is_prod_branch", return_value=True), \
             patch("backend.shared.helpers.settings.get_bool_fresh",
                   new=AsyncMock(return_value=False)), \
             patch("backend.api.database.async_session", return_value=session), \
             patch("backend.api.routes.orders_place._verify_close_intent", mock_verify), \
             patch("backend.api.routes.orders_place._opp_arm_tp_live_place", mock_place), \
             patch("backend.api.routes.orders_place._opp_cancel_stale_tp_row",
                   new=AsyncMock()) as mock_cancel:
            resumed = await _opp_retry_halt_deferred_tp_arms_once()

        assert resumed == 0
        mock_cancel.assert_awaited_once()
        assert "session rolled over" in mock_cancel.call_args.args[1]
        mock_verify.assert_not_awaited()
        mock_place.assert_not_awaited()

    async def test_cancels_row_with_no_parent(self):
        from backend.api.routes.orders_place import _opp_retry_halt_deferred_tp_arms_once

        row = _tp_row()
        result = MagicMock()
        result.scalars.return_value.all.return_value = [row]
        session = AsyncMock()
        session.__aenter__ = AsyncMock(return_value=session)
        session.__aexit__ = AsyncMock(return_value=False)
        session.execute = AsyncMock(return_value=result)

        with patch("backend.shared.helpers.utils.is_prod_branch", return_value=True), \
             patch("backend.shared.helpers.settings.get_bool_fresh",
                   new=AsyncMock(return_value=False)), \
             patch("backend.api.database.async_session", return_value=session), \
             patch("backend.api.routes.orders_place._opp_fetch_parent_row",
                   new=AsyncMock(return_value=None)), \
             patch("backend.api.routes.orders_place._opp_cancel_stale_tp_row",
                   new=AsyncMock()) as mock_cancel:
            resumed = await _opp_retry_halt_deferred_tp_arms_once()

        assert resumed == 0
        mock_cancel.assert_awaited_once()
        assert "parent order no longer exists" in mock_cancel.call_args.args[1]


# ═══════════════════════════════════════════════════════════════════════
# 6. _opp_cancel_stale_tp_row / _opp_fetch_parent_row — small DB helpers
# ═══════════════════════════════════════════════════════════════════════

class TestOppCancelStaleTpRow:
    async def test_marks_cancelled_with_reason_in_detail(self):
        from backend.api.routes.orders_place import _opp_cancel_stale_tp_row

        row = _tp_row(detail="TP +2% · parent #999")
        mock_session = _mock_session(row)

        with patch("backend.api.database.async_session", return_value=mock_session):
            await _opp_cancel_stale_tp_row(888, "test reason")

        assert row.status == "CANCELLED"
        assert "test reason" in row.detail
        mock_session.commit.assert_awaited_once()

    async def test_noop_when_row_not_open(self):
        from backend.api.routes.orders_place import _opp_cancel_stale_tp_row

        row = _tp_row(status="CANCELLED")
        mock_session = _mock_session(row)

        with patch("backend.api.database.async_session", return_value=mock_session):
            await _opp_cancel_stale_tp_row(888, "test reason")

        mock_session.commit.assert_not_awaited()

    async def test_never_raises_on_db_failure(self):
        from backend.api.routes.orders_place import _opp_cancel_stale_tp_row

        with patch("backend.api.database.async_session",
                   side_effect=RuntimeError("db down")):
            await _opp_cancel_stale_tp_row(888, "test reason")  # must not raise


class TestOppFetchParentRow:
    async def test_returns_none_for_none_id(self):
        from backend.api.routes.orders_place import _opp_fetch_parent_row

        assert await _opp_fetch_parent_row(None) is None

    async def test_fetches_row_by_id(self):
        from backend.api.routes.orders_place import _opp_fetch_parent_row

        parent = SimpleNamespace(id=999, product="MIS")
        mock_session = _mock_session(parent)

        with patch("backend.api.database.async_session", return_value=mock_session):
            result = await _opp_fetch_parent_row(999)

        assert result is parent


# ═══════════════════════════════════════════════════════════════════════
# 7. order_poll.py:_task_order_poll — hooks the retry sweep into the
#    existing cadence/gates, no new periodic task
# ═══════════════════════════════════════════════════════════════════════

class TestTaskOrderPollTpRetryHook:
    async def test_calls_retry_sweep_once_per_iteration_when_market_open(self):
        from backend.api.algo import order_poll as op_mod

        sleep_calls = {"n": 0}

        async def _fake_sleep(_secs):
            sleep_calls["n"] += 1
            if sleep_calls["n"] > 1:
                raise asyncio.CancelledError()

        mock_retry = AsyncMock(return_value=0)

        with patch("asyncio.sleep", new=_fake_sleep), \
             patch("backend.shared.helpers.utils.is_engine_idle", return_value=False), \
             patch("backend.api.background._resolve_market_status_today",
                   new=AsyncMock()), \
             patch("backend.api.background.is_any_segment_open_cached",
                   return_value=True), \
             patch.object(op_mod, "_order_poll_candidate_rows",
                   new=AsyncMock(return_value=[])), \
             patch("backend.api.routes.orders_place._opp_retry_halt_deferred_tp_arms_once",
                   mock_retry):
            with pytest.raises(asyncio.CancelledError):
                await op_mod._task_order_poll()

        mock_retry.assert_awaited_once()

    async def test_skips_retry_sweep_while_engine_idle(self):
        from backend.api.algo import order_poll as op_mod

        sleep_calls = {"n": 0}

        async def _fake_sleep(_secs):
            sleep_calls["n"] += 1
            if sleep_calls["n"] > 1:
                raise asyncio.CancelledError()

        mock_retry = AsyncMock(return_value=0)

        with patch("asyncio.sleep", new=_fake_sleep), \
             patch("backend.shared.helpers.utils.is_engine_idle", return_value=True), \
             patch("backend.api.routes.orders_place._opp_retry_halt_deferred_tp_arms_once",
                   mock_retry):
            with pytest.raises(asyncio.CancelledError):
                await op_mod._task_order_poll()

        mock_retry.assert_not_awaited()

    async def test_skips_retry_sweep_while_market_closed(self):
        from backend.api.algo import order_poll as op_mod

        sleep_calls = {"n": 0}

        async def _fake_sleep(_secs):
            sleep_calls["n"] += 1
            if sleep_calls["n"] > 1:
                raise asyncio.CancelledError()

        mock_retry = AsyncMock(return_value=0)

        with patch("asyncio.sleep", new=_fake_sleep), \
             patch("backend.shared.helpers.utils.is_engine_idle", return_value=False), \
             patch("backend.api.background._resolve_market_status_today",
                   new=AsyncMock()), \
             patch("backend.api.background.is_any_segment_open_cached",
                   return_value=False), \
             patch("backend.api.routes.orders_place._opp_retry_halt_deferred_tp_arms_once",
                   mock_retry):
            with pytest.raises(asyncio.CancelledError):
                await op_mod._task_order_poll()

        mock_retry.assert_not_awaited()
