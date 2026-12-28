"""#136: what each nightly body deletes, pinned before the loops moved into the market
cycle. The expected statements (`maint_world.EXPECTED`) did not change with the move;
only the way a pass is driven did."""
from unittest.mock import patch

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


async def _rows_after(tmp_path, purge, table, seed):
    """Run `purge` against a real SQLite copy of `table` holding `seed`; return what stays."""
    from sqlalchemy import select
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
    from backend.api import database

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'db'}")
    async with engine.begin() as c:
        await c.run_sync(table.__table__.create)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as s:
        s.add_all(seed)
        await s.commit()
    with patch.object(database, "async_session", factory):
        await purge()
        await purge()                                   # a second pass changes nothing
    async with factory() as s:
        left = (await s.execute(select(table))).scalars().all()
    await engine.dispose()
    return left


async def test_sparkline_purge_keeps_recent_rows_and_each_symbols_latest(tmp_path):
    from datetime import date, timedelta
    from backend.api.models import DailyBook
    today = date(2026, 12, 29)

    def book(age, symbol, kind="sparkline", account="__firm__"):
        return DailyBook(date=today - timedelta(days=age), account=account, segment="equity",
                         kind=kind, symbol=symbol)

    seed = [book(90, "A"), book(31, "A"), book(30, "A"), book(1, "A"),
            book(200, "STALE"), book(100, "STALE"),            # only old rows: keep the newest
            book(365, "ONCE"),
            book(90, "A", kind="holdings", account="X1"), book(90, "A", kind="positions")]
    left = await _rows_after(
        tmp_path, lambda: retention._purge_sparkline_rows_once(today), DailyBook, seed)
    assert sorted((r.kind, r.symbol, (today - r.date).days) for r in left) == [
        ("holdings", "A", 90), ("positions", "A", 90), ("sparkline", "A", 1),
        ("sparkline", "A", 30), ("sparkline", "ONCE", 365), ("sparkline", "STALE", 100)]


async def test_run_records_older_than_90_days_of_one_cycle_are_pruned(tmp_path):
    from datetime import date, timedelta
    from backend.api.models_market_cycle import MarketCycleRun
    today = date(2026, 12, 29)

    def run(age, code="IN"):
        return MarketCycleRun(cycle_code=code, cycle_date=today - timedelta(days=age),
                              task="t", stage="s")

    left = await _rows_after(
        tmp_path, lambda: retention._purge_market_cycle_runs_once("IN", today),
        MarketCycleRun, [run(91), run(90), run(0), run(400, "US")])
    assert sorted((r.cycle_code, (today - r.cycle_date).days) for r in left) == [
        ("IN", 0), ("IN", 90), ("US", 400)]
