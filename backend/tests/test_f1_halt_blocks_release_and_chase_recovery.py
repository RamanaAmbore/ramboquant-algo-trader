"""
F1 (audit-1, 2026-12) — HALT must block a HELD order's release (both
auto-release and the manual operator route) and a service-restart's
resumption of an interrupted live chase, not just new agent staging.

Covers:
  - `order_release.release_held_order()` / `release_repeated_rejection_hold()`:
    HALT on refuses BEFORE any DB/broker work, row stays HELD, HALT off
    is an unchanged regression, and a non-prod branch never even reads
    the flag.
  - `_agent_close_auto_release_sweep_once()`: a halt-blocked row is
    retried on the next sweep pass, never marked released, and actually
    releases once HALT lifts.
  - `POST /api/orders/held/{id}/release`: surfaces the halt-blocked
    result as a clear HTTP 409, never a generic 500 or "not found".
  - `background.recover_live_chases()`: HALT defers (never relaunches)
    an interrupted live chase on a service restart, leaving its
    existing resting broker order untouched; HALT off is an unchanged
    regression.
  - `background._recover_halt_deferred_live_chases_once()`: the
    resumability mechanism — a deferred row is picked up and resumed
    once HALT lifts, and is a no-op while still halted.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from litestar.exceptions import HTTPException


# ═══════════════════════════════════════════════════════════════════════
# Shared fixtures
# ═══════════════════════════════════════════════════════════════════════

@pytest.fixture(autouse=True)
def _position_free(position_free):
    """No order table here: the #224 position gate reports free."""


def _mock_session(row):
    _result = MagicMock()
    _result.scalar_one_or_none.return_value = row
    mock_session = AsyncMock()
    mock_session.__aenter__ = AsyncMock(return_value=mock_session)
    mock_session.__aexit__ = AsyncMock(return_value=False)
    mock_session.execute = AsyncMock(return_value=_result)
    mock_session.commit = AsyncMock()
    return mock_session


def _held_expiry_row(**extra) -> SimpleNamespace:
    base = dict(
        id=501, status="HELD", hold_json="{}", detail="",
        account="ZG0790", symbol="CRUDEOIL26OCT8600CE", exchange="MCX",
        transaction_type="SELL", quantity=100, product="NRML",
    )
    base.update(extra)
    return SimpleNamespace(**base)


def _agent_order_hold_json() -> str:
    from backend.api.algo.order_hold import HoldCategory, hold_record
    return hold_record(
        HoldCategory.AGENT_ORDER, "repeated price rejection", "n/a", None,
        datetime.now(timezone.utc),
    )


def _held_rejection_row(**extra) -> SimpleNamespace:
    base = dict(
        id=902, status="HELD", hold_json=_agent_order_hold_json(), detail="",
        account="ZG0790", symbol="NIFTY24APR25000CE", exchange="NFO",
        transaction_type="BUY", quantity=50, product="NRML",
        intent=None, filled_quantity=0,
    )
    base.update(extra)
    return SimpleNamespace(**base)


# ═══════════════════════════════════════════════════════════════════════
# 1. release_held_order() — halt gate
# ═══════════════════════════════════════════════════════════════════════

class TestReleaseHeldOrderHalt:
    @pytest.mark.asyncio
    async def test_halt_on_refuses_before_any_db_or_broker_work(self):
        from backend.api.algo import order_release as m

        mock_session_ctor = MagicMock()
        mock_get_broker = MagicMock()

        with patch("backend.shared.helpers.utils.is_prod_branch", return_value=True), \
             patch("backend.shared.helpers.settings.get_bool_fresh",
                   new=AsyncMock(return_value=True)), \
             patch("backend.api.database.async_session", mock_session_ctor), \
             patch("backend.brokers.get_broker", mock_get_broker):
            result = await m.release_held_order(501, actor="operator")

        assert result == {
            "ok": False, "reason": "halt_live_trading is on", "status": "HELD",
        }
        mock_session_ctor.assert_not_called(), (
            "HALT must refuse before even fetching the row — no DB work at all"
        )
        mock_get_broker.assert_not_called()

    @pytest.mark.asyncio
    async def test_halt_off_proceeds_unchanged_regression(self):
        import pandas as pd
        from backend.brokers.broker_apis import _annotate_lot_size
        from backend.api.algo import order_release as m

        row = _held_expiry_row()
        mock_session = _mock_session(row)
        frame = pd.DataFrame([{
            "tradingsymbol": "CRUDEOIL26OCT8600CE", "exchange": "MCX",
            "quantity": 1, "multiplier": 100,
        }])
        _annotate_lot_size(frame)
        mock_broker = MagicMock()
        mock_broker.quote.return_value = {
            "MCX:CRUDEOIL26OCT8600CE": {
                "depth": {"buy": [{"price": 100.0}], "sell": [{"price": 100.2}]},
                "last_price": 100.1,
                "lower_circuit_limit": 50.0,
                "upper_circuit_limit": 200.0,
            }
        }

        with patch("backend.shared.helpers.utils.is_prod_branch", return_value=True), \
             patch("backend.shared.helpers.settings.get_bool_fresh",
                   new=AsyncMock(return_value=False)), \
             patch("backend.api.database.async_session", return_value=mock_session), \
             patch("backend.brokers.get_broker", return_value=mock_broker), \
             patch("backend.brokers.broker_apis.fetch_positions", return_value=[frame]), \
             patch("backend.api.routes.orders_helpers._ensure_tick_index",
                   new_callable=AsyncMock), \
             patch.dict("backend.api.routes.orders_helpers._TICK_INDEX",
                        {("MCX", "CRUDEOIL26OCT8600CE"): 0.1}, clear=True), \
             patch("backend.api.algo.order_events.write_event", new_callable=AsyncMock), \
             patch("backend.api.algo.chase.chase_order", new_callable=AsyncMock):
            result = await m.release_held_order(501, actor="operator")
            await asyncio.sleep(0)

        assert result["ok"] is True
        assert row.status == "OPEN"

    @pytest.mark.asyncio
    async def test_halt_flag_never_read_on_non_prod_branch(self):
        from backend.api.algo import order_release as m

        mock_get_bool_fresh = AsyncMock(return_value=True)
        mock_session = _mock_session(None)  # row not found -> quick exit

        with patch("backend.shared.helpers.utils.is_prod_branch", return_value=False), \
             patch("backend.shared.helpers.settings.get_bool_fresh", mock_get_bool_fresh), \
             patch("backend.api.database.async_session", return_value=mock_session):
            result = await m.release_held_order(999, actor="operator")

        mock_get_bool_fresh.assert_not_called()
        assert result["reason"] == "order not found"


# ═══════════════════════════════════════════════════════════════════════
# 2. release_repeated_rejection_hold() — halt gate
# ═══════════════════════════════════════════════════════════════════════

class TestReleaseRepeatedRejectionHoldHalt:
    @pytest.mark.asyncio
    async def test_halt_on_refuses_before_any_db_or_broker_work(self):
        from backend.api.algo import order_release as m

        mock_session_ctor = MagicMock()

        with patch("backend.shared.helpers.utils.is_prod_branch", return_value=True), \
             patch("backend.shared.helpers.settings.get_bool_fresh",
                   new=AsyncMock(return_value=True)), \
             patch("backend.api.database.async_session", mock_session_ctor):
            result = await m.release_repeated_rejection_hold(902, actor="operator")

        assert result == {
            "ok": False, "reason": "halt_live_trading is on", "status": "HELD",
        }
        mock_session_ctor.assert_not_called()

    @pytest.mark.asyncio
    async def test_halt_off_proceeds_unchanged_regression(self):
        from backend.api.algo import order_release as m

        row = _held_rejection_row()
        mock_session = _mock_session(row)
        mock_chase_order = AsyncMock()

        with patch("backend.shared.helpers.utils.is_prod_branch", return_value=True), \
             patch("backend.shared.helpers.settings.get_bool_fresh",
                   new=AsyncMock(return_value=False)), \
             patch("backend.api.database.async_session", return_value=mock_session), \
             patch("backend.api.algo.order_events.write_event", new_callable=AsyncMock), \
             patch("backend.api.algo.chase.chase_order", mock_chase_order), \
             patch("backend.api.algo.chase._ch_mark_chase_active"), \
             patch("backend.api.algo.chase._ch_mark_chase_inactive"):
            result = await m.release_repeated_rejection_hold(902, actor="operator")
            await asyncio.sleep(0)

        assert result["ok"] is True
        assert row.status == "OPEN"

    @pytest.mark.asyncio
    async def test_halt_flag_never_read_on_non_prod_branch(self):
        from backend.api.algo import order_release as m

        mock_get_bool_fresh = AsyncMock(return_value=True)
        mock_session = _mock_session(None)

        with patch("backend.shared.helpers.utils.is_prod_branch", return_value=False), \
             patch("backend.shared.helpers.settings.get_bool_fresh", mock_get_bool_fresh), \
             patch("backend.api.database.async_session", return_value=mock_session):
            result = await m.release_repeated_rejection_hold(999, actor="operator")

        mock_get_bool_fresh.assert_not_called()
        assert result["reason"] == "order not found"


# ═══════════════════════════════════════════════════════════════════════
# 3. Auto-release sweep — halt-blocked result is retried, never terminal
# ═══════════════════════════════════════════════════════════════════════

def _agent_close_hold_json(auto_release_at: "str | None") -> str:
    import json
    out = {"category": "agent_close", "reason": "x", "price_policy": "CHASE_MED",
          "override": None, "held_at": datetime.now(timezone.utc).isoformat()}
    if auto_release_at is not None:
        out["auto_release_at"] = auto_release_at
    return json.dumps(out)


def _held_sweep_row(**kw) -> SimpleNamespace:
    base = dict(id=1, status="HELD", agent_id=42, hold_json=None)
    base.update(kw)
    return SimpleNamespace(**base)


def _queued_session(results: list):
    session = AsyncMock()
    session.__aenter__ = AsyncMock(return_value=session)
    session.__aexit__ = AsyncMock(return_value=False)
    it = iter(results)

    async def _exec(*a, **k):
        return next(it)

    session.execute = _exec
    return session


def _held_rows_result(rows: list):
    r = MagicMock()
    r.scalars.return_value.all.return_value = rows
    return r


def _agent_result(agent):
    r = MagicMock()
    r.scalar_one_or_none.return_value = agent
    return r


class TestAutoReleaseSweepHaltRetry:
    def setup_method(self):
        from backend.api import background as bg
        bg._AUTO_RELEASE_FAILED_ALERTED.discard(9901)

    def teardown_method(self):
        from backend.api import background as bg
        bg._AUTO_RELEASE_FAILED_ALERTED.discard(9901)

    @pytest.mark.asyncio
    async def test_halt_blocked_row_retried_next_pass_and_releases_once_lifted(self):
        """First sweep pass: the real release handler itself returns the
        halt-blocked shape. The sweep must NOT count it as released and
        must NOT alert-and-forget — a second sweep pass (HALT lifted)
        must still be able to release it."""
        from backend.api import background as bg

        past = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()
        row = _held_sweep_row(id=9901, hold_json=_agent_close_hold_json(past))
        agent = SimpleNamespace(id=42, status="active")

        halt_blocked = {"ok": False, "reason": "halt_live_trading is on", "status": "HELD"}
        released = {"ok": True, "status": "OPEN"}
        mock_handler = AsyncMock(side_effect=[halt_blocked, released])
        mock_get_handler = MagicMock(return_value=mock_handler)

        # Pass 1 — HALT is on.
        session1 = _queued_session([_held_rows_result([row]), _agent_result(agent)])
        with patch("backend.api.database.async_session", return_value=session1), \
             patch("backend.api.algo.order_release.get_release_handler", mock_get_handler), \
             patch("backend.shared.helpers.alert_utils.send_order_failure_alert"):
            released_count = await bg._agent_close_auto_release_sweep_once(
                now=datetime.now(timezone.utc))

        assert released_count == 0, "a halt-blocked result must never count as released"
        assert row.status == "HELD", "row must stay HELD while halt-blocked"

        # Pass 2 — HALT has been lifted; the row is retried (never dropped).
        session2 = _queued_session([_held_rows_result([row]), _agent_result(agent)])
        with patch("backend.api.database.async_session", return_value=session2), \
             patch("backend.api.algo.order_release.get_release_handler", mock_get_handler):
            released_count_2 = await bg._agent_close_auto_release_sweep_once(
                now=datetime.now(timezone.utc))

        assert released_count_2 == 1, "the row must still be retried and released once HALT lifts"
        assert mock_handler.call_count == 2
        assert mock_handler.call_args_list[0].args == (9901,)
        assert mock_handler.call_args_list[1].args == (9901,)


# ═══════════════════════════════════════════════════════════════════════
# 4. Manual release route — surfaces the halt-blocked result as a clear 409
# ═══════════════════════════════════════════════════════════════════════

class TestManualReleaseRouteHalt:
    @pytest.mark.asyncio
    async def test_route_returns_409_with_halt_reason(self):
        from backend.api.routes.orders_held import HeldOrdersController

        row = _held_expiry_row(hold_json='{"category": "expiry_close"}')
        mock_session = _mock_session(row)
        mock_release_held = AsyncMock(return_value={
            "ok": False, "reason": "halt_live_trading is on", "status": "HELD",
        })
        ctrl = HeldOrdersController(owner=None)

        with patch("backend.api.database.async_session", return_value=mock_session), \
             patch("backend.api.algo.order_release.release_held_order", mock_release_held):
            with pytest.raises(HTTPException) as exc_info:
                await HeldOrdersController.release.fn(ctrl, order_id=501)

        assert exc_info.value.status_code == 409
        assert exc_info.value.detail == "halt_live_trading is on"

    @pytest.mark.asyncio
    async def test_route_unchanged_when_halt_off_regression(self):
        from backend.api.routes.orders_held import HeldOrdersController

        row = _held_expiry_row(hold_json='{"category": "expiry_close"}')
        mock_session = _mock_session(row)
        mock_release_held = AsyncMock(return_value={
            "ok": True, "reason": "released; chasing", "status": "OPEN",
        })
        ctrl = HeldOrdersController(owner=None)

        with patch("backend.api.database.async_session", return_value=mock_session), \
             patch("backend.api.algo.order_release.release_held_order", mock_release_held):
            result = await HeldOrdersController.release.fn(ctrl, order_id=501)

        assert result["ok"] is True
        mock_release_held.assert_called_once_with(501, actor="operator")


# ═══════════════════════════════════════════════════════════════════════
# 5. recover_live_chases() — halt defers rather than relaunches
# ═══════════════════════════════════════════════════════════════════════

def _open_live_chase_row(**extra) -> SimpleNamespace:
    base = dict(
        id=701, status="OPEN", engine="live",
        next_attempt_at=datetime.now(timezone.utc) + timedelta(seconds=5),
        created_at=datetime.now(timezone.utc) - timedelta(seconds=300),
        account="ZG0790", symbol="NIFTY24APR25000CE", exchange="NFO",
        transaction_type="BUY", quantity=50, product="NRML",
        intent=None, agent_id=None,
        # No resting broker order recorded — `_recover_chase_already_filled`
        # returns the DB's own filled_quantity/fill_price immediately with
        # no broker call, keeping these tests focused on the HALT gate.
        broker_order_id="", filled_quantity=0, fill_price=0.0,
    )
    base.update(extra)
    return SimpleNamespace(**base)


def _rows_session(rows: list):
    result = MagicMock()
    result.scalars.return_value.all.return_value = rows
    session = AsyncMock()
    session.__aenter__ = AsyncMock(return_value=session)
    session.__aexit__ = AsyncMock(return_value=False)
    session.execute = AsyncMock(return_value=result)
    return session


class TestRecoverLiveChasesHalt:
    def setup_method(self):
        from backend.api import background as bg
        bg._HALT_DEFERRED_LIVE_CHASE_ROWS.clear()

    def teardown_method(self):
        from backend.api import background as bg
        bg._HALT_DEFERRED_LIVE_CHASE_ROWS.clear()

    @pytest.mark.asyncio
    async def test_halt_on_defers_and_never_relaunches_chase_order(self):
        from backend.api import background as bg

        row = _open_live_chase_row(id=701)
        session = _rows_session([row])
        mock_chase_order = AsyncMock()

        with patch("backend.api.background.async_session", return_value=session), \
             patch("backend.shared.helpers.utils.is_prod_branch", return_value=True), \
             patch("backend.shared.helpers.settings.get_bool_fresh",
                   new=AsyncMock(return_value=True)), \
             patch("backend.api.algo.chase.chase_order", mock_chase_order):
            await bg.recover_live_chases()

        mock_chase_order.assert_not_called(), (
            "HALT must prevent recover_live_chases() from relaunching the "
            "chase's re-placement cycle"
        )
        assert 701 in bg._HALT_DEFERRED_LIVE_CHASE_ROWS

    @pytest.mark.asyncio
    async def test_halt_off_relaunches_chase_unchanged_regression(self):
        from backend.api import background as bg

        row = _open_live_chase_row(id=702)
        session = _rows_session([row])
        mock_chase_order = AsyncMock()

        with patch("backend.api.background.async_session", return_value=session), \
             patch("backend.shared.helpers.utils.is_prod_branch", return_value=True), \
             patch("backend.shared.helpers.settings.get_bool_fresh",
                   new=AsyncMock(return_value=False)), \
             patch("backend.api.algo.chase.chase_order", mock_chase_order):
            await bg.recover_live_chases()
            await asyncio.sleep(0)

        mock_chase_order.assert_called_once()
        assert mock_chase_order.call_args.kwargs["algo_order_id"] == 702
        assert 702 not in bg._HALT_DEFERRED_LIVE_CHASE_ROWS

    @pytest.mark.asyncio
    async def test_non_prod_branch_never_reads_halt_flag(self):
        from backend.api import background as bg

        row = _open_live_chase_row(id=703)
        session = _rows_session([row])
        mock_get_bool_fresh = AsyncMock(return_value=True)
        mock_chase_order = AsyncMock()

        with patch("backend.api.background.async_session", return_value=session), \
             patch("backend.shared.helpers.utils.is_prod_branch", return_value=False), \
             patch("backend.shared.helpers.settings.get_bool_fresh", mock_get_bool_fresh), \
             patch("backend.api.algo.chase.chase_order", mock_chase_order):
            await bg.recover_live_chases()
            await asyncio.sleep(0)

        mock_get_bool_fresh.assert_not_called()
        mock_chase_order.assert_called_once()


# ═══════════════════════════════════════════════════════════════════════
# 6. _recover_halt_deferred_live_chases_once() — the resumability sweep
# ═══════════════════════════════════════════════════════════════════════

class TestRecoverHaltDeferredLiveChasesOnce:
    def setup_method(self):
        from backend.api import background as bg
        bg._HALT_DEFERRED_LIVE_CHASE_ROWS.clear()

    def teardown_method(self):
        from backend.api import background as bg
        bg._HALT_DEFERRED_LIVE_CHASE_ROWS.clear()

    @pytest.mark.asyncio
    async def test_noop_when_nothing_deferred(self):
        from backend.api import background as bg

        resumed = await bg._recover_halt_deferred_live_chases_once()
        assert resumed == 0

    @pytest.mark.asyncio
    async def test_noop_while_still_halted(self):
        from backend.api import background as bg

        bg._HALT_DEFERRED_LIVE_CHASE_ROWS.add(701)
        mock_chase_order = AsyncMock()

        with patch("backend.shared.helpers.utils.is_prod_branch", return_value=True), \
             patch("backend.shared.helpers.settings.get_bool_fresh",
                   new=AsyncMock(return_value=True)), \
             patch("backend.api.algo.chase.chase_order", mock_chase_order):
            resumed = await bg._recover_halt_deferred_live_chases_once()

        assert resumed == 0
        mock_chase_order.assert_not_called()
        assert 701 in bg._HALT_DEFERRED_LIVE_CHASE_ROWS, (
            "still halted — the deferred row must remain for the next sweep"
        )

    @pytest.mark.asyncio
    async def test_resumes_deferred_row_once_halt_lifted(self):
        from backend.api import background as bg

        bg._HALT_DEFERRED_LIVE_CHASE_ROWS.add(701)
        row = _open_live_chase_row(id=701)
        session = _rows_session([row])  # scalar_one_or_none below, not .scalars()
        # `_recover_halt_deferred_live_chases_once` fetches by id with
        # `.scalar_one_or_none()`, not `.scalars().all()` — build a
        # matching mock session.
        single_result = MagicMock()
        single_result.scalar_one_or_none.return_value = row
        session2 = AsyncMock()
        session2.__aenter__ = AsyncMock(return_value=session2)
        session2.__aexit__ = AsyncMock(return_value=False)
        session2.execute = AsyncMock(return_value=single_result)
        mock_chase_order = AsyncMock()

        with patch("backend.api.background.async_session", return_value=session2), \
             patch("backend.shared.helpers.utils.is_prod_branch", return_value=True), \
             patch("backend.shared.helpers.settings.get_bool_fresh",
                   new=AsyncMock(return_value=False)), \
             patch("backend.api.algo.chase.is_chase_active", return_value=False), \
             patch("backend.api.algo.chase.chase_order", mock_chase_order):
            resumed = await bg._recover_halt_deferred_live_chases_once()
            await asyncio.sleep(0)

        assert resumed == 1
        mock_chase_order.assert_called_once()
        assert mock_chase_order.call_args.kwargs["algo_order_id"] == 701
        assert 701 not in bg._HALT_DEFERRED_LIVE_CHASE_ROWS

    @pytest.mark.asyncio
    async def test_drops_deferred_row_already_resolved_elsewhere(self):
        """The row was reconciled to a terminal status (e.g. by
        `_task_order_poll`) while HALT was still on — must drop it, never
        attempt a resume."""
        from backend.api import background as bg

        bg._HALT_DEFERRED_LIVE_CHASE_ROWS.add(701)
        resolved_row = _open_live_chase_row(id=701, status="FILLED")
        single_result = MagicMock()
        single_result.scalar_one_or_none.return_value = resolved_row
        session = AsyncMock()
        session.__aenter__ = AsyncMock(return_value=session)
        session.__aexit__ = AsyncMock(return_value=False)
        session.execute = AsyncMock(return_value=single_result)
        mock_chase_order = AsyncMock()

        with patch("backend.api.background.async_session", return_value=session), \
             patch("backend.shared.helpers.utils.is_prod_branch", return_value=True), \
             patch("backend.shared.helpers.settings.get_bool_fresh",
                   new=AsyncMock(return_value=False)), \
             patch("backend.api.algo.chase.chase_order", mock_chase_order):
            resumed = await bg._recover_halt_deferred_live_chases_once()

        assert resumed == 0
        mock_chase_order.assert_not_called()
        assert 701 not in bg._HALT_DEFERRED_LIVE_CHASE_ROWS

    @pytest.mark.asyncio
    async def test_drops_deferred_row_already_actively_chased(self):
        """Defensive branch — should never happen in practice, but a row
        already picked up by a genuinely active chase must never be
        raced by a second chase_order() launch."""
        from backend.api import background as bg

        bg._HALT_DEFERRED_LIVE_CHASE_ROWS.add(701)
        row = _open_live_chase_row(id=701)
        single_result = MagicMock()
        single_result.scalar_one_or_none.return_value = row
        session = AsyncMock()
        session.__aenter__ = AsyncMock(return_value=session)
        session.__aexit__ = AsyncMock(return_value=False)
        session.execute = AsyncMock(return_value=single_result)
        mock_chase_order = AsyncMock()

        with patch("backend.api.background.async_session", return_value=session), \
             patch("backend.shared.helpers.utils.is_prod_branch", return_value=True), \
             patch("backend.shared.helpers.settings.get_bool_fresh",
                   new=AsyncMock(return_value=False)), \
             patch("backend.api.algo.chase.is_chase_active", return_value=True), \
             patch("backend.api.algo.chase.chase_order", mock_chase_order):
            resumed = await bg._recover_halt_deferred_live_chases_once()

        assert resumed == 0
        mock_chase_order.assert_not_called()
        assert 701 not in bg._HALT_DEFERRED_LIVE_CHASE_ROWS
