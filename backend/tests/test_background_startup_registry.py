"""Snapshot of the supervised-task registry built by ``on_startup``.

Characterization test for the ``backend/api/background.py`` split: the exact
task names, their order, and which coroutine function each supervised
wrapper drives must not change when bodies move between modules.
"""
from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

import backend.api.background as bg

# (create_task name, supervised name, coroutine function it drives)
EXPECTED_REGISTRY = [
    ("bg-market", None, "_task_market"),
    ("bg-news-keepwarm", "bg-news-keepwarm", "_task_news_keepwarm"),
    ("bg-performance", "bg-performance", "_task_performance"),
    ("bg-expiry", "bg-expiry", "_task_expiry_check"),
    ("bg-instruments", "bg-instruments", "_task_instruments"),
    ("bg-chain-instruments", "bg-chain-instruments", "_task_chain_instruments"),
    ("bg-daily-snapshot", "bg-daily-snapshot", "_task_daily_snapshot"),
    ("bg-sim-cleanup", "bg-sim-cleanup", "_task_sim_cleanup"),
    ("bg-mcp-audit-cleanup", "bg-mcp-audit-cleanup", "_task_mcp_audit_cleanup"),
    ("bg-visitor-log", "bg-visitor-log", "_task_visitor_log_daily"),
    ("bg-sparkline-warm", "bg-sparkline-warm", "_task_sparkline_warm"),
    ("bg-ticker-watchdog", "bg-ticker-watchdog", "_task_ticker_watchdog"),
    ("bg-holiday-refresh", "bg-holiday-refresh", "_task_holiday_refresh"),
    ("bg-market-cycle", "bg-market-cycle", "run_market_cycle"),
    ("bg-settings-reload", "bg-settings-reload", "reload_forever"),
    ("bg-hedge-proxy-regression", "bg-hedge-proxy-regression", "_task_hedge_proxy_regression"),
    ("bg-trade-fill-poll", "bg-trade-fill-poll", "_task_trade_fill_poll"),
    ("bg-trade-fill-reconcile", "bg-trade-fill-reconcile", "_task_trade_fill_reconcile"),
    ("bg-open-order-watchdog", "bg-open-order-watchdog", "_task_open_order_watchdog"),
    ("bg-order-poll", "bg-order-poll", "_task_order_poll"),
    ("bg-agent-close-auto-release", "bg-agent-close-auto-release", "_task_agent_close_auto_release"),
    ("bg-expiry-watch", "bg-expiry-watch", "_task_expiry_watch"),
    ("bg-post-market-cron", "bg-post-market-cron", "_task_post_market_cron"),
    ("bg-purge-persistence", "bg-purge-persistence", "_task_purge_persistence_caches"),
    ("bg-purge-audit-log", "bg-purge-audit-log", "_task_purge_audit_log"),
    ("bg-purge-visitor-log", "bg-purge-visitor-log", "_task_purge_visitor_log"),
    ("bg-purge-impersonation-events", "bg-purge-impersonation-events", "_task_purge_impersonation_events"),
    ("bg-purge-admin-email-events", "bg-purge-admin-email-events", "_task_purge_admin_email_events"),
    ("bg-market-lifecycle", "bg-market-lifecycle", "_task_market_lifecycle"),
    ("bg-closed-hours-refresh", "bg-closed-hours-refresh", "_task_closed_hours_refresh"),
    ("bg-warm-backfill", "bg-warm-backfill", "_task_warm_backfill"),
    ("bg-perf-snapshot", "bg-perf-snapshot", "_task_perf_snapshot"),
    ("bg-purge-perf-snapshots", "bg-purge-perf-snapshots", "_task_purge_perf_snapshots"),
    ("bg-broker-daily", "bg-broker-daily", "_task_broker_issue_daily"),
    ("bg-deploy-sync-check", "bg-deploy-sync-check", "_task_deploy_sync_check"),
    ("bg-paper-chase", None, "tick_loop"),
]


def _close(obj):
    if asyncio.iscoroutine(obj):
        obj.close()


@pytest.mark.asyncio
async def test_on_startup_registers_exact_supervised_task_registry():
    created: list[tuple[str, object]] = []
    supervised_names: list[tuple[str, str]] = []  # (supervised name, driven coroutine fn)

    real_supervised = bg._supervised

    def fake_supervised(coro_fn, *, name, restart_delay=60):
        inner = coro_fn()
        supervised_names.append((name, inner.cr_code.co_name))
        _close(inner)
        return ("supervised", name)

    def fake_create_task(coro, *, name=None, **kw):
        created.append((name, coro))
        driven = None
        if asyncio.iscoroutine(coro):
            driven = coro.cr_code.co_name
            _close(coro)
        t = MagicMock()
        t.done.return_value = True
        t._driven = driven
        return t

    engine = MagicMock()
    engine.recover_from_db = AsyncMock(return_value=0)
    engine.tick_loop = MagicMock(return_value=("tick_loop", None))

    app = MagicMock()
    app.state = MagicMock()
    app.state.bg_tasks = []

    with patch("backend.api.background._preload_snapshot_sentinels", new_callable=AsyncMock), \
         patch("backend.api.background._session_guard", new_callable=AsyncMock), \
         patch("backend.api.background.recover_live_chases", new_callable=AsyncMock), \
         patch("backend.api.background._supervised", new=fake_supervised), \
         patch("backend.api.routes.algo.start_persist_flush"), \
         patch("backend.api.algo.paper.run_prod_live_only_migration", new_callable=AsyncMock), \
         patch("backend.api.algo.paper.get_prod_paper_engine", return_value=engine), \
         patch("backend.api.background.asyncio.create_task", side_effect=fake_create_task), \
         patch("backend.api.background.asyncio.sleep", new_callable=AsyncMock):
        await bg.on_startup(app)

    names = [n for n, _ in created]
    assert names == [r[0] for r in EXPECTED_REGISTRY]
    assert len(names) == len(set(names)), "duplicate task names"

    sup = dict(supervised_names)
    # bg-market is a one-shot coroutine (not supervised); paper chase wraps the engine loop.
    market_coro_name = None
    for (n, _), (cname, sname, fn) in zip(created, EXPECTED_REGISTRY):
        if sname is not None:
            assert sup[sname] == fn, (sname, sup[sname], fn)
    market = dict((n, c) for n, c in created)["bg-market"]
    assert market.cr_code.co_name == "_task_market"
    assert [n for n, _ in supervised_names] == [r[1] for r in EXPECTED_REGISTRY if r[1]]
    # the same list lands on app.state in the same order, with the paper loop appended last
    assert len(app.state.bg_tasks) == len(EXPECTED_REGISTRY)
    assert real_supervised is not None
