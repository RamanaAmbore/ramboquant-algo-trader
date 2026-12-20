"""Behavioural one/two-iteration tests for background loop tasks that had only
source-inspection or registry coverage: market lifecycle poller, closed-hours
cache bust, sim cleanup, post-market cron slots. Fakes for DB / clock / sleep;
no broker mocks (broker calls are patched out at the cache seam only)."""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, time as dtime
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.api.background_tasks import lifecycle, ops_tasks, post_market


def fake_sleep(limit: int, calls: list):
    async def _sleep(delay=0, *a, **k):
        calls.append(delay)
        if len(calls) >= limit:
            raise asyncio.CancelledError()
    return _sleep


def session_factory(sess):
    @asynccontextmanager
    async def _cm():
        yield sess
    return MagicMock(side_effect=lambda: _cm())


# ── _task_market_lifecycle ──────────────────────────────────────────────────

async def test_market_lifecycle_polls_and_survives_errors():
    ml = MagicMock()
    ml.poll = AsyncMock(side_effect=[
        {"events": [{"exchange": "NSE", "event_type": "open",
                     "handlers_run": 2, "handlers_failed": 0}]},
        RuntimeError("probe glitch"),
        {"events": []},
    ])
    reg = MagicMock()
    calls: list = []
    with patch("backend.api.algo.market_lifecycle.market_lifecycle", ml), \
         patch("backend.api.algo.market_lifecycle_handlers.register_default_handlers", reg), \
         patch.object(lifecycle.asyncio, "sleep", fake_sleep(4, calls)), \
         patch.object(lifecycle, "logger") as lg:
        with pytest.raises(asyncio.CancelledError):
            await lifecycle._task_market_lifecycle()
    reg.assert_called_once()
    assert ml.poll.await_count == 3          # error did not kill the loop
    assert calls[0] == 8 and calls[1:] == [30, 30, 30]
    assert any("NSE:open(2/0f)" in str(c) for c in lg.info.call_args_list)
    assert any("poll failed" in str(c) for c in lg.warning.call_args_list)


# ── _task_closed_hours_refresh ──────────────────────────────────────────────

async def _run_closed_refresh(open_flags, inv_exc=None):
    calls: list = []
    raw = MagicMock(side_effect=inv_exc)
    api_inv = MagicMock()
    seq = iter(open_flags)
    with patch("backend.shared.helpers.date_time_utils.is_any_segment_open",
               lambda now: next(seq)), \
         patch("backend.api.cache.invalidate", api_inv), \
         patch("backend.brokers.broker_apis._raw_cache_invalidate", raw), \
         patch.object(lifecycle.asyncio, "sleep",
                      fake_sleep(len(open_flags) + 1, calls)):
        with pytest.raises(asyncio.CancelledError):
            await lifecycle._task_closed_hours_refresh()
    return raw, api_inv, calls


async def test_closed_hours_refresh_busts_only_when_closed_and_keeps_funds():
    raw, api_inv, calls = await _run_closed_refresh([False, True])
    assert [c.args[0] for c in raw.call_args_list] == ["positions", "holdings", "margins"]
    assert [c.args[0] for c in api_inv.call_args_list] == ["positions", "holdings"]
    assert calls == [120, 1800, 1800]


async def test_closed_hours_refresh_raw_invalidate_failure_still_busts_api_cache():
    raw, api_inv, _ = await _run_closed_refresh([False], inv_exc=RuntimeError("x"))
    assert [c.args[0] for c in api_inv.call_args_list] == ["positions", "holdings"]


# ── _task_sim_cleanup ───────────────────────────────────────────────────────

async def _run_sim_cleanup(days, sess):
    calls: list = []
    with patch("backend.api.database.async_session", session_factory(sess)), \
         patch("backend.shared.helpers.settings.get_int", lambda k, d=0: days), \
         patch.object(ops_tasks.asyncio, "sleep", fake_sleep(2, calls)):
        with pytest.raises(asyncio.CancelledError):
            await ops_tasks._task_sim_cleanup()
    return calls


async def test_sim_cleanup_purges_three_tables_and_commits():
    sess = MagicMock()
    sess.execute = AsyncMock(return_value=MagicMock(rowcount=3))
    sess.commit = AsyncMock()
    calls = await _run_sim_cleanup(30, sess)
    assert sess.execute.await_count == 3     # algo_orders, agent_events, sim_iterations
    sess.commit.assert_awaited_once()
    assert calls[0] == 30 and 0 < calls[1] <= 24 * 3600   # sleeps until next 03:00


async def test_sim_cleanup_disabled_when_retention_zero():
    sess = MagicMock()
    sess.execute = AsyncMock()
    sess.commit = AsyncMock()
    await _run_sim_cleanup(0, sess)
    sess.execute.assert_not_awaited()


async def test_sim_cleanup_db_error_is_swallowed():
    sess = MagicMock()
    sess.execute = AsyncMock(side_effect=RuntimeError("db down"))
    sess.commit = AsyncMock()
    calls = await _run_sim_cleanup(30, sess)   # reaches the daily sleep
    assert len(calls) == 2
    sess.commit.assert_not_awaited()


# ── post-market cron slots ──────────────────────────────────────────────────

def _at(h, m):
    return datetime(2026, 12, 18, h, m)


async def test_late_night_prunes_in_window_once_per_day():
    sess = MagicMock()
    sess.execute = AsyncMock(return_value=MagicMock(rowcount=4))
    sess.commit = AsyncMock()
    state: dict = {}
    with patch.object(post_market, "timestamp_indian", lambda: _at(2, 45)), \
         patch("backend.api.database.async_session", session_factory(sess)):
        await post_market._run_late_night_once(state)
        await post_market._run_late_night_once(state)   # idempotent same day
    assert sess.execute.await_count == 1
    assert state["late_night_done"] == _at(2, 45).date()


async def test_late_night_outside_window_is_noop():
    sess = MagicMock()
    sess.execute = AsyncMock()
    state: dict = {}
    with patch.object(post_market, "timestamp_indian", lambda: _at(5, 0)), \
         patch("backend.api.database.async_session", session_factory(sess)):
        await post_market._run_late_night_once(state)
    sess.execute.assert_not_awaited()
    assert state == {}


async def test_late_night_failure_clears_flag_for_retry():
    sess = MagicMock()
    sess.execute = AsyncMock(side_effect=RuntimeError("boom"))
    state: dict = {}
    with patch.object(post_market, "timestamp_indian", lambda: _at(3, 0)), \
         patch("backend.api.database.async_session", session_factory(sess)):
        await post_market._run_late_night_once(state)
    assert "late_night_done" not in state


async def test_monthly_statement_gates():
    state: dict = {}
    with patch.object(post_market, "timestamp_indian", lambda: _at(1, 0)):
        await post_market._run_monthly_statement_once(state)
    assert state == {}                                    # before 02:00
    with patch.object(post_market, "timestamp_indian", lambda: _at(2, 5)), \
         patch("backend.shared.helpers.utils.is_enabled", lambda cap: False):
        await post_market._run_monthly_statement_once(state)
    assert state["monthly_done"] == _at(2, 5).date()      # mail off: marked, no work
    with patch.object(post_market, "timestamp_indian", lambda: _at(2, 6)):
        await post_market._run_monthly_statement_once(state)  # same day: early return


async def test_monthly_statement_sends_only_pending_and_resets_on_failure():
    u1, u2 = MagicMock(id=1), MagicMock(id=2)
    sess = MagicMock()
    sess.execute = AsyncMock(side_effect=[
        MagicMock(scalars=lambda: MagicMock(all=lambda: [u1, u2])),
        MagicMock(scalars=lambda: MagicMock(all=lambda: [1])),   # u1 already sent
    ])
    state: dict = {}
    send = AsyncMock()
    with patch.object(post_market, "timestamp_indian", lambda: _at(2, 5)), \
         patch("backend.shared.helpers.utils.is_enabled", lambda cap: True), \
         patch("backend.shared.helpers.settings.get_bool", lambda k, d=False: True), \
         patch("backend.api.database.async_session", session_factory(sess)), \
         patch.object(post_market, "_send_one_monthly_statement", send), \
         patch.object(post_market.asyncio, "sleep", AsyncMock()):
        await post_market._run_monthly_statement_once(state)
    send.assert_awaited_once_with(u2, 2026, 11)

    bad = MagicMock()
    bad.execute = AsyncMock(side_effect=RuntimeError("db"))
    state2: dict = {}
    with patch.object(post_market, "timestamp_indian", lambda: _at(2, 5)), \
         patch("backend.shared.helpers.utils.is_enabled", lambda cap: True), \
         patch("backend.shared.helpers.settings.get_bool", lambda k, d=False: True), \
         patch("backend.api.database.async_session", session_factory(bad)):
        await post_market._run_monthly_statement_once(state2)
    assert "monthly_done" not in state2


async def test_post_market_cron_skips_when_idle_and_runs_slots_otherwise():
    names = ["_run_close_once", "_run_strategy_snapshot_once", "_run_nav_compute_once",
             "_run_monthly_statement_once", "_run_late_night_once"]
    mocks = {n: AsyncMock() for n in names}
    idle = iter([True, False])
    calls: list = []
    with patch("backend.shared.helpers.utils.is_engine_idle", lambda: next(idle)), \
         patch.object(post_market.asyncio, "sleep", fake_sleep(3, calls)):
        ctx = [patch.object(post_market, n, m) for n, m in mocks.items()]
        for c in ctx:
            c.start()
        try:
            with pytest.raises(asyncio.CancelledError):
                await post_market._task_post_market_cron({})
        finally:
            for c in ctx:
                c.stop()
    for m in mocks.values():
        assert m.await_count == 1    # idle tick skipped, second tick ran each slot once
