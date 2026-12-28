"""#136: what each nightly body deletes, pinned before the loops moved into the market
cycle. The expected statements (`maint_world.EXPECTED`) did not change with the move;
only the way a pass is driven did."""
import asyncio
from unittest.mock import patch

import pytest

from backend.api.background_tasks import ops_tasks, perf_snapshot, post_market, retention
from backend.tests.maint_world import DAYS, EXPECTED, recording

pytestmark = pytest.mark.asyncio


async def _loop_pass(fn, sleeps: int) -> None:
    """Run a self-scheduled loop until its `sleeps`-th sleep."""
    seen = []

    async def sleep(*a, **k):
        seen.append(1)
        if len(seen) >= sleeps:
            raise asyncio.CancelledError()

    with patch.object(asyncio, "sleep", sleep):
        with pytest.raises(asyncio.CancelledError):
            await fn()


async def one_pass(name: str) -> None:
    if name == "persistence":
        await _loop_pass(retention._task_purge_persistence_caches, 3)   # no run at boot
    elif name == "app_messages":
        from datetime import datetime
        from zoneinfo import ZoneInfo
        at = datetime(2026, 12, 29, 2, 30, tzinfo=ZoneInfo("Asia/Kolkata"))
        with patch.object(post_market, "timestamp_indian", lambda: at):
            await post_market._run_late_night_once({})
    else:
        await _loop_pass({
            "audit_log": retention._task_purge_audit_log,
            "visitor_log": retention._task_purge_visitor_log,
            "impersonation": retention._task_purge_impersonation_events,
            "admin_email": retention._task_purge_admin_email_events,
            "perf_snapshots": perf_snapshot._task_purge_perf_snapshots,
            "mcp_audit": ops_tasks._task_mcp_audit_cleanup,
            "sim": ops_tasks._task_sim_cleanup,
        }[name], 2)


@pytest.mark.parametrize("name", list(EXPECTED))
async def test_one_pass_issues_exactly_these_deletes_then_commits(name):
    async with recording() as db:
        await one_pass(name)
    assert len(db.statements) == len(EXPECTED[name])
    for got, want in zip(db.statements, EXPECTED[name]):
        assert got.startswith(want), got
    assert db.commits == 1


@pytest.mark.parametrize("name", [n for n in EXPECTED if n not in ("persistence", "app_messages")])
async def test_zero_retention_days_deletes_nothing(name):
    async with recording(dict.fromkeys(DAYS, 0)) as db:
        await one_pass(name)
    assert db.statements == []
