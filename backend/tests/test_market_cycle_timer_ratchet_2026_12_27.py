"""Ratchet: scheduled work belongs to the market cycle. A new self-scheduled timer (a
loop that sleeps or waits with a timeout, or `call_later` /
`call_at`) under backend/api fails here. The list
only shrinks: a stale entry fails too, so remove it with the loop it named."""
import ast
from pathlib import Path

API = Path(__file__).resolve().parents[1] / "api"

ALLOWED: set = {
    "algo/market_cycle.py::heartbeat",
    "algo/order_poll.py::_task_order_poll",
    "algo/paper.py::tick_loop",
    "algo/replay/driver.py::_run_loop",
    "algo/sim/driver.py::_iteration_scheduler",
    "algo/sim/driver.py::_run_loop",
    "algo/sim/replay_driver.py::_run_loop",
    "algo/trade_fill_reconcile.py::_task_trade_fill_reconcile",
    "background.py::_supervised",
    "background_tasks/data_refresh.py::_task_chain_instruments",
    "background_tasks/data_refresh.py::_task_hedge_proxy_regression",
    "background_tasks/data_refresh.py::_task_holiday_refresh",
    "background_tasks/data_refresh.py::_task_instruments",
    "background_tasks/expiry_watch.py::_task_expiry_watch",
    "background_tasks/lifecycle.py::_task_closed_hours_refresh",
    "background_tasks/lifecycle.py::_task_market_lifecycle",
    "background_tasks/market_content.py::_task_news_keepwarm",
    "background_tasks/ops_tasks.py::_task_broker_issue_daily",
    "background_tasks/ops_tasks.py::_task_deploy_sync_check",
    "background_tasks/ops_tasks.py::_task_mcp_audit_cleanup",
    "background_tasks/ops_tasks.py::_task_sim_cleanup",
    "background_tasks/ops_tasks.py::_task_visitor_log_daily",
    "background_tasks/order_tasks.py::_task_agent_close_auto_release",
    "background_tasks/order_tasks.py::_task_open_order_watchdog",
    "background_tasks/perf_refresh.py::_task_performance",
    "background_tasks/perf_snapshot.py::_task_perf_snapshot",
    "background_tasks/perf_snapshot.py::_task_purge_perf_snapshots",
    "background_tasks/pnl_sync_guard.py::wait_for_session_roll",
    "background_tasks/post_market.py::_task_expiry_check",
    "background_tasks/post_market.py::_task_monthly_statement",
    "background_tasks/post_market.py::_task_post_market_cron",
    "background_tasks/retention.py::_task_purge_admin_email_events",
    "background_tasks/retention.py::_task_purge_audit_log",
    "background_tasks/retention.py::_task_purge_impersonation_events",
    "background_tasks/retention.py::_task_purge_persistence_caches",
    "background_tasks/retention.py::_task_purge_visitor_log",
    "background_tasks/session_cycle.py::_task_daily_snapshot",
    "background_tasks/ticker_watchdog.py::_task_ticker_watchdog",
    "background_tasks/ticker_watchdog.py::_watchdog_cutover_heal_loop",
    "background_tasks/trade_fill_poll.py::_task_trade_fill_poll",
    "background_tasks/warm_tasks.py::_task_sparkline_warm",
    "middleware/perf_stats.py::periodic_flush_loop",
    "persistence/cache_worker.py::_run_loop",
    "persistence/cache_worker.py::run",
    "persistence/db_worker.py::_run_loop",
    "persistence/db_worker.py::run",
    "persistence/event_queue.py::_flush_loop",
    "routes/quote.py::_event_gen",
}


# `settings_live` waits: a sleep that a saved setting can end early (#147)
_SETTINGS_WAITS = ("idle", "wait_or_change")


def _name(call: ast.Call) -> str:
    f = call.func
    return f.attr if isinstance(f, ast.Attribute) else getattr(f, "id", "")


def _timed_wait(call: ast.Call) -> bool:
    """`wait_for(<event>.wait(), timeout=...)`: a sleep that can be woken."""
    return (_name(call) == "wait_for" and bool(call.args) and isinstance(call.args[0], ast.Call)
            and _name(call.args[0]) in ("wait", "get"))


def timers_in(source: str, path: str) -> set:
    """`path::function` of every function that schedules itself."""
    found: set = set()

    def visit(node, owner, looping):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            owner, looping = node.name, False
        elif isinstance(node, (ast.While, ast.AsyncFor)):
            looping = True
        elif isinstance(node, ast.Call):
            name = _name(node)
            waits = "sleep" in name or name in _SETTINGS_WAITS or _timed_wait(node)
            if name in ("call_later", "call_at") or (looping and waits):
                found.add(f"{path}::{owner}")
        for child in ast.iter_child_nodes(node):
            visit(child, owner, looping)

    visit(ast.parse(source), "<module>", False)
    return found


def test_no_new_self_scheduled_timer():
    found: set = set()
    for p in sorted(API.rglob("*.py")):
        found |= timers_in(p.read_text(), p.relative_to(API).as_posix())
    assert found - ALLOWED == set(), "declare a market-cycle task instead of a new timer"
    assert ALLOWED - found == set(), "stale allow-list entry: remove it"


def test_the_scan_sees_each_timer_shape():
    src = ("async def a():\n    while True:\n        await asyncio.sleep(1)\n"
           "async def b():\n    while go():\n        await gate_sleep(1)\n"
           "def c(loop):\n    loop.call_later(1, c)\n"
           "async def d():\n    await asyncio.sleep(1)\n"
           "async def e(ev):\n    while True:\n        await asyncio.wait_for(ev.wait(), timeout=1)\n")
    assert timers_in(src, "f.py") == {"f.py::a", "f.py::b", "f.py::c", "f.py::e"}


def test_the_settings_aware_waits_count_as_timers():
    for wait in _SETTINGS_WAITS:
        source = f"async def loop():\n    while True:\n        await {wait}(30)\n"
        assert timers_in(source, "x.py") == {"x.py::loop"}
