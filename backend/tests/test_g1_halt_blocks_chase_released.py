"""G1 (audit-2, 2026-12) — a sibling stuck-OPEN retry path bypassed F1's
HALT gate entirely.

`background._recover_stuck_open_agent_close_rows()` calls
`order_release._chase_released()` DIRECTLY — it never goes through either
of `release_held_order()`/`release_repeated_rejection_hold()`'s own HALT
checks. Fix: the HALT gate now lives inside `_chase_released()` itself
(the one function both `release_held_order()` and this sweep converge on),
plus bookkeeping in `background.py` so a halt-blocked stuck-OPEN retry is
retried again on a LATER sweep pass once HALT lifts, never silently
abandoned as "already tried once".

Covers:
  - `order_release._chase_released()`: HALT on refuses before
    `chase_order()`, returns the `"halt_blocked"` sentinel, still
    releases the pre-emptive active-chase mark via the unchanged
    `finally`. HALT off and non-prod-branch are unchanged regressions.
    A genuinely-attempted `chase_order()` exception still returns
    `None` (never mistaken for a halt refusal).
  - `background._stuck_open_halt_active()`: the once-per-pass read-through.
  - `background._stuck_open_retry_chase()`: the wrapper that discards a
    row id from `_STUCK_OPEN_RETRIED` only on a `"halt_blocked"` result.
  - `background._recover_stuck_open_agent_close_rows()`: a halted pass
    never marks-and-fires a not-yet-retried row; HALT lifting lets the
    SAME row be retried on a later pass; the narrow race where the
    sweep's own pass-level read saw HALT off but `_chase_released()`'s
    own fresher read catches a flip is also recovered; a failure reading
    the once-per-pass HALT flag fails CLOSED (treated as halted) rather
    than letting the function raise.
  - `release_held_order()`'s own end-to-end race: its OWN halt check
    (checked first) sees HALT off and proceeds all the way to firing
    `_chase_released()`, which — on ITS OWN, later, fresher read — sees
    HALT flip on before the broker call. Proves the row ends in exactly
    the shape the stuck-OPEN detector looks for (`status='OPEN'`,
    `broker_order_id=''`, `"released by"` in `detail`) and that no
    broker order was placed.

G2 amendment (audit-2, 2026-12): `background._stuck_open_retry_chase()`
now calls a NEW fresh pre-resume check,
`order_release._verify_stuck_open_resume()`, before ever reaching
`_chase_released()`. Every test below that actually executes
`_stuck_open_retry_chase()`'s body patches that new check to return
`"ok"`, so this file keeps exercising ONLY the halt-gating behaviour it
was written for. The pre-resume check's own three-way outcome ("ok" /
"flat" / "fail" / "skip") has its own dedicated coverage in
`test_g2_stuck_open_pre_resume_check.py`.
"""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pandas as pd
import pytest


# ═══════════════════════════════════════════════════════════════════════
# 1. order_release._chase_released() — halt gate
# ═══════════════════════════════════════════════════════════════════════

@pytest.fixture(autouse=True)
def _position_free(position_free):
    """No order table here: the #224 position gate reports free."""


class TestChaseReleasedHalt:
    @pytest.mark.asyncio
    async def test_halt_on_refuses_before_chase_order_and_returns_sentinel(self):
        from backend.api.algo import order_release as m

        mock_chase_order = AsyncMock()

        with patch("backend.shared.helpers.utils.is_prod_branch", return_value=True), \
             patch("backend.shared.helpers.settings.get_bool_fresh",
                   new=AsyncMock(return_value=True)), \
             patch("backend.api.algo.chase.chase_order", mock_chase_order):
            result = await m._chase_released(
                99101, "ZG0790", "CRUDEOIL26OCT8600CE", "MCX", "SELL", 100,
                "NRML", level="med",
            )

        assert result == "halt_blocked"
        mock_chase_order.assert_not_called()

    @pytest.mark.asyncio
    async def test_halt_on_still_releases_preemptive_active_mark(self):
        """release_held_order() marks chase-active BEFORE firing this
        task. The halt-blocked early return must still release that mark
        via the existing `finally` — otherwise the row would be hidden
        from the stuck-OPEN sweep (is_chase_active would never report
        False again)."""
        from backend.api.algo import order_release as m
        from backend.api.algo.chase import _ch_mark_chase_active, is_chase_active

        _ch_mark_chase_active(99102)
        assert is_chase_active(99102) is True

        with patch("backend.shared.helpers.utils.is_prod_branch", return_value=True), \
             patch("backend.shared.helpers.settings.get_bool_fresh",
                   new=AsyncMock(return_value=True)), \
             patch("backend.api.algo.chase.chase_order", new=AsyncMock()):
            result = await m._chase_released(
                99102, "ZG0790", "CRUDEOIL26OCT8600CE", "MCX", "SELL", 100,
                "NRML", level="med",
            )

        assert result == "halt_blocked"
        assert is_chase_active(99102) is False

    @pytest.mark.asyncio
    async def test_halt_off_proceeds_unchanged_regression(self):
        from backend.api.algo import order_release as m

        mock_chase_order = AsyncMock()

        with patch("backend.shared.helpers.utils.is_prod_branch", return_value=True), \
             patch("backend.shared.helpers.settings.get_bool_fresh",
                   new=AsyncMock(return_value=False)), \
             patch("backend.api.algo.chase.chase_order", mock_chase_order):
            result = await m._chase_released(
                99103, "ZG0790", "CRUDEOIL26OCT8600CE", "MCX", "SELL", 100,
                "NRML", level="med",
            )

        assert result is None
        mock_chase_order.assert_called_once()

    @pytest.mark.asyncio
    async def test_non_prod_branch_never_reads_halt_flag(self):
        from backend.api.algo import order_release as m

        mock_get_bool_fresh = AsyncMock(return_value=True)
        mock_chase_order = AsyncMock()

        with patch("backend.shared.helpers.utils.is_prod_branch", return_value=False), \
             patch("backend.shared.helpers.settings.get_bool_fresh", mock_get_bool_fresh), \
             patch("backend.api.algo.chase.chase_order", mock_chase_order):
            result = await m._chase_released(
                99104, "ZG0790", "CRUDEOIL26OCT8600CE", "MCX", "SELL", 100,
                "NRML", level="med",
            )

        mock_get_bool_fresh.assert_not_called()
        mock_chase_order.assert_called_once()
        assert result is None

    @pytest.mark.asyncio
    async def test_chase_order_exception_still_returns_none_not_halt_sentinel(self):
        """A swallowed chase_order() exception is a genuinely-attempted
        chase, not a halt refusal — the return value must distinguish
        the two, or background.py's wrapper would wrongly un-mark a row
        that was actually attempted (just failed)."""
        from backend.api.algo import order_release as m

        with patch("backend.shared.helpers.utils.is_prod_branch", return_value=False), \
             patch("backend.api.algo.chase.chase_order",
                   new=AsyncMock(side_effect=RuntimeError("boom"))):
            result = await m._chase_released(
                99105, "ZG0790", "CRUDEOIL26OCT8600CE", "MCX", "SELL", 100,
                "NRML", level="med",
            )

        assert result is None


# ═══════════════════════════════════════════════════════════════════════
# 2. background._stuck_open_halt_active() — once-per-pass read-through
# ═══════════════════════════════════════════════════════════════════════

class TestStuckOpenHaltActiveHelper:
    @pytest.mark.asyncio
    async def test_non_prod_branch_never_reads_flag(self):
        from backend.api import background as bg

        mock_get_bool_fresh = AsyncMock(return_value=True)
        with patch("backend.shared.helpers.utils.is_prod_branch", return_value=False), \
             patch("backend.shared.helpers.settings.get_bool_fresh", mock_get_bool_fresh):
            result = await bg._stuck_open_halt_active()

        assert result is False
        mock_get_bool_fresh.assert_not_called()

    @pytest.mark.asyncio
    async def test_prod_branch_reads_fresh_flag(self):
        from backend.api import background as bg

        with patch("backend.shared.helpers.utils.is_prod_branch", return_value=True), \
             patch("backend.shared.helpers.settings.get_bool_fresh",
                   new=AsyncMock(return_value=True)):
            result = await bg._stuck_open_halt_active()

        assert result is True


# ═══════════════════════════════════════════════════════════════════════
# 3. background._stuck_open_retry_chase() — the un-mark wrapper
# ═══════════════════════════════════════════════════════════════════════

class TestStuckOpenRetryChaseWrapper:
    """G2 fix (audit-2, 2026-12) wired a fresh pre-resume position check
    (`order_release._verify_stuck_open_resume()`) in front of
    `_chase_released()` inside `_stuck_open_retry_chase()`. Every test in
    this class patches that new check to return `"ok"` so it exercises
    ONLY the halt-gating behaviour these tests were written for — the
    pre-resume check itself has its own dedicated coverage in
    `test_g2_stuck_open_pre_resume_check.py`.
    """
    def setup_method(self):
        from backend.api import background as bg
        bg._STUCK_OPEN_RETRIED.clear()

    def teardown_method(self):
        from backend.api import background as bg
        bg._STUCK_OPEN_RETRIED.clear()

    @pytest.mark.asyncio
    async def test_discards_row_id_when_chase_released_reports_halt_blocked(self):
        from backend.api import background as bg

        bg._STUCK_OPEN_RETRIED.add(9501)
        with patch("backend.api.algo.order_release._verify_stuck_open_resume",
                   new=AsyncMock(return_value="ok")), \
             patch("backend.api.algo.order_release._chase_released",
                   new=AsyncMock(return_value="halt_blocked")):
            await bg._stuck_open_retry_chase(
                9501, "ZG0790", "CRUDEOIL26NOV5500CE", "MCX", "SELL", 1, "NRML", 42,
            )

        assert 9501 not in bg._STUCK_OPEN_RETRIED

    @pytest.mark.asyncio
    async def test_keeps_row_id_marked_on_a_genuine_attempt_regression(self):
        from backend.api import background as bg

        bg._STUCK_OPEN_RETRIED.add(9502)
        with patch("backend.api.algo.order_release._verify_stuck_open_resume",
                   new=AsyncMock(return_value="ok")), \
             patch("backend.api.algo.order_release._chase_released",
                   new=AsyncMock(return_value=None)):
            await bg._stuck_open_retry_chase(
                9502, "ZG0790", "CRUDEOIL26NOV5500CE", "MCX", "SELL", 1, "NRML", 42,
            )

        assert 9502 in bg._STUCK_OPEN_RETRIED

    @pytest.mark.asyncio
    async def test_crash_inside_chase_released_is_swallowed_and_keeps_mark(self):
        from backend.api import background as bg

        bg._STUCK_OPEN_RETRIED.add(9503)
        with patch("backend.api.algo.order_release._verify_stuck_open_resume",
                   new=AsyncMock(return_value="ok")), \
             patch("backend.api.algo.order_release._chase_released",
                   new=AsyncMock(side_effect=RuntimeError("boom"))):
            await bg._stuck_open_retry_chase(
                9503, "ZG0790", "CRUDEOIL26NOV5500CE", "MCX", "SELL", 1, "NRML", 42,
            )

        assert 9503 in bg._STUCK_OPEN_RETRIED, "a crash is not a halt-block — keep the mark"


# ═══════════════════════════════════════════════════════════════════════
# 4. background._recover_stuck_open_agent_close_rows() — end-to-end sweep
# ═══════════════════════════════════════════════════════════════════════

def _bg_stuck_open_row(**kw) -> SimpleNamespace:
    base = dict(
        id=9401, status="OPEN", broker_order_id="", mode="live", agent_id=42,
        account="ZG0790", symbol="CRUDEOIL26NOV5500CE", exchange="MCX",
        transaction_type="SELL", quantity=1, product="NRML",
        detail="Pending: expiry close · released by auto-release at 2026-12-01T10:00:00+00:00",
    )
    base.update(kw)
    return SimpleNamespace(**base)


def _bg_rows_session(rows: list):
    session = AsyncMock()
    session.__aenter__ = AsyncMock(return_value=session)
    session.__aexit__ = AsyncMock(return_value=False)
    result = MagicMock()
    result.scalars.return_value.all.return_value = rows
    session.execute = AsyncMock(return_value=result)
    return session


class TestRecoverStuckOpenHaltGating:
    def setup_method(self):
        from backend.api import background as bg
        bg._STUCK_OPEN_RETRIED.clear()
        bg._STUCK_OPEN_ALERTED.clear()

    def teardown_method(self):
        from backend.api import background as bg
        bg._STUCK_OPEN_RETRIED.clear()
        bg._STUCK_OPEN_ALERTED.clear()

    @pytest.mark.asyncio
    async def test_halt_on_never_marks_or_fires_a_not_yet_retried_row(self):
        from backend.api import background as bg

        row = _bg_stuck_open_row(id=9401)
        session = _bg_rows_session([row])

        with patch("backend.api.database.async_session", return_value=session), \
             patch("backend.api.algo.chase.is_chase_active", return_value=False), \
             patch("backend.shared.helpers.utils.is_prod_branch", return_value=True), \
             patch("backend.shared.helpers.settings.get_bool_fresh",
                   new=AsyncMock(return_value=True)), \
             patch("asyncio.create_task") as mock_create_task:
            retried = await bg._recover_stuck_open_agent_close_rows()

        assert retried == 0
        mock_create_task.assert_not_called()
        assert row.id not in bg._STUCK_OPEN_RETRIED, (
            "a halt-blocked pass must never burn the one-shot dedup"
        )

    @pytest.mark.asyncio
    async def test_halt_lifts_the_same_row_is_retried_on_a_later_pass(self):
        """Pass 1: halted — nothing fired, row left untouched. Pass 2:
        halt lifted — the SAME row is now genuinely retried and marked,
        proving it was never silently abandoned as "already tried"."""
        from backend.api import background as bg

        row = _bg_stuck_open_row(id=9402)

        session1 = _bg_rows_session([row])
        with patch("backend.api.database.async_session", return_value=session1), \
             patch("backend.api.algo.chase.is_chase_active", return_value=False), \
             patch("backend.shared.helpers.utils.is_prod_branch", return_value=True), \
             patch("backend.shared.helpers.settings.get_bool_fresh",
                   new=AsyncMock(return_value=True)), \
             patch("asyncio.create_task") as mock_create_task_1:
            retried_1 = await bg._recover_stuck_open_agent_close_rows()
        assert retried_1 == 0
        mock_create_task_1.assert_not_called()
        assert row.id not in bg._STUCK_OPEN_RETRIED

        session2 = _bg_rows_session([row])
        with patch("backend.api.database.async_session", return_value=session2), \
             patch("backend.api.algo.chase.is_chase_active", return_value=False), \
             patch("backend.shared.helpers.utils.is_prod_branch", return_value=True), \
             patch("backend.shared.helpers.settings.get_bool_fresh",
                   new=AsyncMock(return_value=False)), \
             patch("asyncio.create_task") as mock_create_task_2:
            retried_2 = await bg._recover_stuck_open_agent_close_rows()
        assert retried_2 == 1
        mock_create_task_2.assert_called_once()
        mock_create_task_2.call_args[0][0].close()  # avoid "never awaited" noise
        assert row.id in bg._STUCK_OPEN_RETRIED

    @pytest.mark.asyncio
    async def test_narrow_race_sweep_saw_halt_off_but_chase_released_sees_halt_on(self):
        """The sweep's own pass-level read can see HALT off while
        `_chase_released()`'s own, later, fresher read catches a flip to
        on before the broker call. The wrapper must still discard the
        row from `_STUCK_OPEN_RETRIED`, so the NEXT sweep pass retries it
        again rather than treating this race as a completed attempt."""
        from backend.api import background as bg

        row = _bg_stuck_open_row(id=9403)
        session = _bg_rows_session([row])
        captured: list = []

        with patch("backend.api.database.async_session", return_value=session), \
             patch("backend.api.algo.chase.is_chase_active", return_value=False), \
             patch("backend.shared.helpers.utils.is_prod_branch", return_value=True), \
             patch("backend.shared.helpers.settings.get_bool_fresh",
                   # 1st call = the sweep's own pass-level check (OFF);
                   # 2nd call = _chase_released()'s own fresher check (ON).
                   new=AsyncMock(side_effect=[False, True])), \
             patch("backend.api.algo.order_release._verify_stuck_open_resume",
                   new=AsyncMock(return_value="ok")), \
             patch("backend.api.algo.chase.chase_order", new=AsyncMock()), \
             patch("asyncio.create_task", side_effect=lambda coro: captured.append(coro)):
            retried = await bg._recover_stuck_open_agent_close_rows()

            assert retried == 1
            assert row.id in bg._STUCK_OPEN_RETRIED, (
                "marked synchronously before the task runs"
            )

            # Await the captured coroutine INSIDE the same patch scope —
            # the patched is_prod_branch()/get_bool_fresh()/chase_order()
            # must still be the ones `_chase_released()`'s own, later,
            # fresher halt read resolves against.
            await captured[0]

        assert row.id not in bg._STUCK_OPEN_RETRIED, (
            "the wrapper must discard the row once the task's own fresher "
            "halt read reports halt_blocked"
        )

    @pytest.mark.asyncio
    async def test_active_chase_still_never_raced_regression(self):
        """Pre-existing trap this fix must not reopen: a real chase
        genuinely still working the row must never be retried again,
        halt state notwithstanding."""
        from backend.api import background as bg

        row = _bg_stuck_open_row(id=9404)
        session = _bg_rows_session([row])

        with patch("backend.api.database.async_session", return_value=session), \
             patch("backend.api.algo.chase.is_chase_active", return_value=True), \
             patch("backend.shared.helpers.utils.is_prod_branch", return_value=False), \
             patch("asyncio.create_task") as mock_create_task:
            retried = await bg._recover_stuck_open_agent_close_rows()

        assert retried == 0
        mock_create_task.assert_not_called()

    @pytest.mark.asyncio
    async def test_halt_check_failure_fails_closed_no_new_retry_fired(self):
        """A transient failure reading the once-per-pass HALT flag must
        not crash `_recover_stuck_open_agent_close_rows()` (its own
        docstring says "never raises") and must not risk firing a real
        broker-facing retry on an undetermined read — treat it as
        halted: skip mark-and-fire for a not-yet-retried row this pass."""
        from backend.api import background as bg

        row = _bg_stuck_open_row(id=9405)
        session = _bg_rows_session([row])

        with patch("backend.api.database.async_session", return_value=session), \
             patch("backend.api.algo.chase.is_chase_active", return_value=False), \
             patch("backend.shared.helpers.utils.is_prod_branch", return_value=True), \
             patch("backend.shared.helpers.settings.get_bool_fresh",
                   new=AsyncMock(side_effect=RuntimeError("db blip"))), \
             patch("asyncio.create_task") as mock_create_task:
            retried = await bg._recover_stuck_open_agent_close_rows()

        assert retried == 0
        mock_create_task.assert_not_called()
        assert row.id not in bg._STUCK_OPEN_RETRIED, (
            "a failed halt read must not burn the one-shot dedup either"
        )


# ═══════════════════════════════════════════════════════════════════════
# 5. End-to-end: release_held_order()'s own halt check sees HALT off,
#    fires _chase_released(), whose later/fresher read sees it flip on.
# ═══════════════════════════════════════════════════════════════════════

def _g1_mock_session(row):
    _result = MagicMock()
    _result.scalar_one_or_none.return_value = row
    mock_session = AsyncMock()
    mock_session.__aenter__ = AsyncMock(return_value=mock_session)
    mock_session.__aexit__ = AsyncMock(return_value=False)
    mock_session.execute = AsyncMock(return_value=_result)
    mock_session.commit = AsyncMock()
    return mock_session


def _g1_held_expiry_row(**extra) -> SimpleNamespace:
    base = dict(
        id=99201, status="HELD", hold_json="{}", detail="",
        account="ZG0790", symbol="CRUDEOIL26OCT8600CE", exchange="MCX",
        transaction_type="SELL", quantity=100, product="NRML",
        broker_order_id="",
    )
    base.update(extra)
    return SimpleNamespace(**base)


class TestReleaseHeldOrderOwnRaceWithChaseReleased:
    @pytest.mark.asyncio
    async def test_release_sees_halt_off_but_chase_released_sees_halt_on(self):
        from backend.brokers.broker_apis import _annotate_lot_size
        from backend.api.algo import order_release as m
        from backend.api.algo.chase import is_chase_active

        row = _g1_held_expiry_row()
        mock_session = _g1_mock_session(row)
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
        mock_chase_order = AsyncMock()
        # 1st await = release_held_order()'s OWN check (OFF); 2nd await =
        # _chase_released()'s own, later, fresher check (ON) — the exact
        # race this fix must recover from, not just prevent at a single
        # call site. Pinned via await_count below so this test cannot
        # pass for the wrong reason (e.g. the side_effect list silently
        # exhausting into a swallowed StopAsyncIteration would also leave
        # chase_order uncalled and is_chase_active False, with no real
        # halt refusal ever happening).
        mock_get_bool_fresh = AsyncMock(side_effect=[False, True])

        with patch("backend.shared.helpers.utils.is_prod_branch", return_value=True), \
             patch("backend.shared.helpers.settings.get_bool_fresh", mock_get_bool_fresh), \
             patch("backend.api.database.async_session", return_value=mock_session), \
             patch("backend.brokers.get_broker", return_value=mock_broker), \
             patch("backend.brokers.broker_apis.fetch_positions", return_value=[frame]), \
             patch("backend.api.routes.orders_helpers._ensure_tick_index",
                   new_callable=AsyncMock), \
             patch.dict("backend.api.routes.orders_helpers._TICK_INDEX",
                        {("MCX", "CRUDEOIL26OCT8600CE"): 0.1}, clear=True), \
             patch("backend.api.algo.order_events.write_event", new_callable=AsyncMock), \
             patch("backend.api.algo.chase.chase_order", mock_chase_order):
            result = await m.release_held_order(row.id, actor="operator")
            import asyncio
            await asyncio.sleep(0)

        assert result["ok"] is True, "release_held_order's OWN check saw HALT off"
        assert mock_get_bool_fresh.await_count == 2, (
            "both halt reads (release_held_order's own, then "
            "_chase_released()'s own fresher one) must actually run — "
            "proves the halt refusal below is real, not a swallowed "
            "StopAsyncIteration from an exhausted side_effect list"
        )
        mock_chase_order.assert_not_called(), (
            "_chase_released()'s own later, fresher check must still "
            "block the broker call"
        )
        assert is_chase_active(row.id) is False, (
            "the pre-emptive active-chase mark must still be released"
        )
        assert row.status == "OPEN"
        assert row.broker_order_id == "", "no broker order was ever placed"
        assert "released by" in row.detail, (
            "matches the stuck-OPEN detector's own `detail` marker"
        )
