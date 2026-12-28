"""#136: what each nightly body deletes, pinned before the loops moved into the market
cycle. The expected statements (`maint_world.EXPECTED`) did not change with the move;
only the way a pass is driven did."""
import pytest

from backend.api.background_tasks import ops_tasks, perf_snapshot, post_market, retention
from backend.tests.maint_world import DAYS, EXPECTED, recording

pytestmark = pytest.mark.asyncio


async def one_pass(name: str) -> None:
    """One nightly pass of the body behind the cycle task."""
    await {
        "persistence": retention._purge_persistence_caches_once,
        "audit_log": retention._purge_audit_log_once,
        "visitor_log": retention._purge_visitor_log_once,
        "impersonation": retention._purge_impersonation_events_once,
        "admin_email": retention._purge_admin_email_events_once,
        "perf_snapshots": perf_snapshot._purge_perf_snapshots_once,
        "mcp_audit": ops_tasks._mcp_audit_cleanup_once,
        "sim": ops_tasks._sim_cleanup_once,
        "app_messages": post_market._prune_app_messages_once,
    }[name]()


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
