"""The retention bodies behind the maintenance tasks of the market cycle (#136). One
call is one pass: it does the work, a failure is logged and raised (so the cycle records
it and retries), and a retention of 0 days disables the purge."""
from __future__ import annotations

from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.api.background_tasks import ops_tasks, perf_snapshot, retention

# (module, function name, settings key, table)
PURGES = [
    (retention, "_purge_audit_log_once", "retention.audit_log_days", "audit_log"),
    (retention, "_purge_visitor_log_once", "retention.visitor_log_days", "visitor_log"),
    (retention, "_purge_impersonation_events_once",
     "retention.impersonation_events_days", "impersonation_events"),
    (retention, "_purge_admin_email_events_once",
     "retention.admin_email_events_days", "admin_email_events"),
    (perf_snapshot, "_purge_perf_snapshots_once",
     "retention.perf_snapshots_days", "perf_snapshots"),
    (ops_tasks, "_mcp_audit_cleanup_once", "mcp.audit_retention_days", "mcp_audit"),
]
IDS = [p[1] for p in PURGES]


def fake_session():
    s = MagicMock()
    s.commit = AsyncMock()

    @asynccontextmanager
    async def _cm():
        yield s
    return MagicMock(side_effect=lambda: _cm()), s


async def _run(coro_fn, *, days, session=None):
    factory = session or fake_session()[0]
    with patch("backend.shared.helpers.settings.get_int", return_value=days), \
            patch("backend.api.database.async_session", factory):
        await coro_fn()


@pytest.mark.asyncio
@pytest.mark.parametrize("mod,name,key,table", PURGES, ids=IDS)
async def test_one_pass_purges_once(mod, name, key, table):
    apply = AsyncMock(return_value=7)
    with patch.object(mod, "_apply_retention", apply):
        await _run(getattr(mod, name), days=30)
    apply.assert_awaited_once()
    assert apply.await_args.args[1] == table and apply.await_args.args[3] == 30


@pytest.mark.asyncio
@pytest.mark.parametrize("mod,name,key,table", PURGES, ids=IDS)
async def test_purge_failure_is_raised(mod, name, key, table):
    apply = AsyncMock(side_effect=RuntimeError("db down"))
    with patch.object(mod, "_apply_retention", apply):
        with pytest.raises(RuntimeError):
            await _run(getattr(mod, name), days=30)


@pytest.mark.asyncio
@pytest.mark.parametrize("mod,name,key,table", PURGES, ids=IDS)
async def test_zero_days_disables_the_purge(mod, name, key, table):
    apply = AsyncMock()
    with patch.object(mod, "_apply_retention", apply):
        await _run(getattr(mod, name), days=0)
    apply.assert_not_awaited()


@pytest.mark.asyncio
async def test_sim_cleanup_deletes_three_tables_and_commits():
    factory, sess = fake_session()
    sess.execute = AsyncMock(return_value=MagicMock(rowcount=2))
    await _run(ops_tasks._sim_cleanup_once, days=30, session=factory)
    assert sess.execute.await_count == 3 and sess.commit.await_count == 1


@pytest.mark.asyncio
async def test_sim_cleanup_db_error_is_raised():
    factory, sess = fake_session()
    sess.execute = AsyncMock(side_effect=RuntimeError("boom"))
    with pytest.raises(RuntimeError):
        await _run(ops_tasks._sim_cleanup_once, days=30, session=factory)
    assert sess.execute.await_count == 1 and sess.commit.await_count == 0


@pytest.mark.asyncio
async def test_sim_cleanup_zero_days_is_a_noop():
    factory, sess = fake_session()
    sess.execute = AsyncMock()
    await _run(ops_tasks._sim_cleanup_once, days=0, session=factory)
    sess.execute.assert_not_awaited()
