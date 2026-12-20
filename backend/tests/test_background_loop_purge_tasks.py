"""One-iteration behaviour tests for the daily purge loops split out of
`background.py` (`backend/api/background_tasks/*`).

Each loop is: startup sleep -> purge -> (sleep until HH:MM -> purge)*. We
replace `asyncio.sleep` with a fake that cancels on the Nth call, so a run
of N=3 covers the startup purge and one scheduled purge. Asserts: the work
is done once per wake, a failing purge does not kill the loop, and a
retention of 0 days disables the purge.
"""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.api.background_tasks import ops_tasks, perf_snapshot, retention

# (module, task fn name, settings key, table)
PURGES = [
    (retention, "_task_purge_audit_log", "retention.audit_log_days", "audit_log"),
    (retention, "_task_purge_visitor_log", "retention.visitor_log_days", "visitor_log"),
    (retention, "_task_purge_impersonation_events",
     "retention.impersonation_events_days", "impersonation_events"),
    (retention, "_task_purge_admin_email_events",
     "retention.admin_email_events_days", "admin_email_events"),
    (perf_snapshot, "_task_purge_perf_snapshots",
     "retention.perf_snapshots_days", "perf_snapshots"),
    (ops_tasks, "_task_mcp_audit_cleanup", "mcp.audit_retention_days", "mcp_audit"),
]
IDS = [p[1] for p in PURGES]


def fake_sleep(limit: int, calls: list):
    async def _sleep(delay=0, *a, **k):
        calls.append(delay)
        if len(calls) >= limit:
            raise asyncio.CancelledError()
    return _sleep


def fake_session():
    s = MagicMock()
    s.commit = AsyncMock()

    @asynccontextmanager
    async def _cm():
        yield s
    return MagicMock(side_effect=lambda: _cm()), s


async def _run(coro_fn, *, days, apply, sleeps=3):
    calls: list = []
    factory, _s = fake_session()
    with patch.object(asyncio, "sleep", fake_sleep(sleeps, calls)), \
            patch("backend.shared.helpers.settings.get_int", return_value=days), \
            patch("backend.api.database.async_session", factory):
        with pytest.raises(asyncio.CancelledError):
            await coro_fn()
    return calls


@pytest.mark.asyncio
@pytest.mark.parametrize("mod,name,key,table", PURGES, ids=IDS)
async def test_purge_runs_at_startup_and_after_each_scheduled_sleep(mod, name, key, table):
    apply = AsyncMock(return_value=7)
    with patch.object(mod, "_apply_retention", apply):
        calls = await _run(getattr(mod, name), days=30, apply=apply)
    assert apply.await_count == 2            # startup pass + one scheduled pass
    for c in apply.await_args_list:
        assert c.args[1] == table and c.args[3] == 30
    assert calls[0] > 0 and len(calls) == 3  # startup settle, scheduled sleep, cancel


@pytest.mark.asyncio
@pytest.mark.parametrize("mod,name,key,table", PURGES, ids=IDS)
async def test_purge_failure_does_not_kill_the_loop(mod, name, key, table):
    apply = AsyncMock(side_effect=RuntimeError("db down"))
    with patch.object(mod, "_apply_retention", apply):
        await _run(getattr(mod, name), days=30, apply=apply)
    assert apply.await_count == 2            # still woke and retried after the failure


@pytest.mark.asyncio
@pytest.mark.parametrize("mod,name,key,table", PURGES, ids=IDS)
async def test_zero_days_disables_the_purge(mod, name, key, table):
    apply = AsyncMock()
    with patch.object(mod, "_apply_retention", apply):
        await _run(getattr(mod, name), days=0, apply=apply)
    apply.assert_not_awaited()


@pytest.mark.asyncio
async def test_sim_cleanup_deletes_three_tables_and_commits_each_wake():
    calls: list = []
    factory, sess = fake_session()
    sess.execute = AsyncMock(return_value=MagicMock(rowcount=2))
    with patch.object(asyncio, "sleep", fake_sleep(3, calls)), \
            patch("backend.shared.helpers.settings.get_int", return_value=30), \
            patch("backend.api.database.async_session", factory):
        with pytest.raises(asyncio.CancelledError):
            await ops_tasks._task_sim_cleanup()
    assert sess.execute.await_count == 6     # 3 deletes x 2 wakes
    assert sess.commit.await_count == 2


@pytest.mark.asyncio
async def test_sim_cleanup_survives_a_db_error():
    calls: list = []
    factory, sess = fake_session()
    sess.execute = AsyncMock(side_effect=RuntimeError("boom"))
    with patch.object(asyncio, "sleep", fake_sleep(3, calls)), \
            patch("backend.shared.helpers.settings.get_int", return_value=30), \
            patch("backend.api.database.async_session", factory):
        with pytest.raises(asyncio.CancelledError):
            await ops_tasks._task_sim_cleanup()
    assert sess.execute.await_count == 2 and sess.commit.await_count == 0


@pytest.mark.asyncio
async def test_sim_cleanup_zero_days_is_a_noop():
    calls: list = []
    factory, sess = fake_session()
    sess.execute = AsyncMock()
    with patch.object(asyncio, "sleep", fake_sleep(3, calls)), \
            patch("backend.shared.helpers.settings.get_int", return_value=0), \
            patch("backend.api.database.async_session", factory):
        with pytest.raises(asyncio.CancelledError):
            await ops_tasks._task_sim_cleanup()
    sess.execute.assert_not_awaited()
