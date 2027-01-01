"""Declared priority level of every entry point (#197). Levels and how they
travel: `backend/brokers/priority.py`.

Every route owner, background task and market cycle activity is listed here;
`backend/tests/test_priority_entry_points_197.py` fails on one that is not.
What is not declared at run time still gets a safe default: routes 3, tasks 4.
"""
from __future__ import annotations

import functools
from typing import Any, Callable

from backend.brokers.priority import BACKGROUND, ORDER, SAFETY, SCREEN, raise_level, set_level

DEFAULT_ROUTE_LEVEL = SCREEN
DEFAULT_TASK_LEVEL = BACKGROUND

# Route owner (controller class, or function handler) -> level.
ROUTE_LEVELS: dict[str, int] = {name: SCREEN for name in (
    "AccountsController", "AdminController", "AgentController", "AlertsController",
    "AuditController", "AuthController", "BrokerConnectionEventsController",
    "BrokerHealthController", "BrokersController", "ChartsController",
    "ClaudeMarketPublishController", "ConfigController", "DerivativesController",
    "EconomicController", "ExchangeScheduleController", "ExecutionController",
    "ExpiryController", "FundsController", "GrammarTokenController", "GttController",
    "HealthController", "HedgeProxiesController", "HeldOrdersController",
    "HistoryController", "HoldingsController", "InstrumentsController",
    "InvestorAdminController", "InvestorPortalController",
    "InvestorStatementsController", "LegacyLabMcpController",
    "LegacyLabResearchController", "LiveController", "LogsController",
    "MarketAdminController", "MarketController", "MarketCycleController",
    "MarketHistoryController", "McpController", "MessagesController",
    "MetaController", "MetricsController", "NavController", "NewsController",
    "OptionsController", "OrdersController", "PerfAdminController", "PerfController",
    "PersistenceAdminController", "PnLController", "PollingSettingsController",
    "PositionsController", "QuoteController", "ReplayController",
    "ResearchController", "SettingsController", "SimulatorController",
    "SparklineController", "StrategiesController", "SymbolsController",
    "TradeFillsController", "WatchlistController",
    "algo_ws_handler", "performance_ws_handler", "public_health",
    # framework handlers: API schema, built frontend files
    "handle_schema_path_not_found", "get_handler", "head_handler",
    "_spa_fallback", "_spa_root", "HTTPRoute", "OpenAPIPlugin",
)}
ROUTE_LEVELS["ContactController"] = BACKGROUND

# Single handlers that differ from their owner. Order data reads inside a
# screen route mark their own broker call (`order_to_thread`, `as_order`).
HANDLER_LEVELS: dict[str, int] = {
    "OrdersController.cancel_order": SAFETY,
    "OrdersController.cancel_all_orders": SAFETY,
    "OrdersController.kill_chase": SAFETY,
    "HeldOrdersController.cancel": SAFETY,
    "GttController.cancel_gtt_handler": SAFETY,
    "McpController.cancel_order": SAFETY,
    "OrdersController.preflight_order": ORDER,
    "OrdersController.spread_check": ORDER,
    "OrdersController.ticket_order": ORDER,
    "OrdersController.modify_order": ORDER,
    "OrdersController.basket_margin": ORDER,
    "OrdersController.basket_order": ORDER,
    "OrdersController.order_postback": ORDER,
    "OrdersController.order_postback_dhan": ORDER,
    "OrdersController.order_postback_groww": ORDER,
    "HeldOrdersController.release": ORDER,
    "McpController.place_order": ORDER,
    "McpController.modify_order": ORDER,
    "ExecutionController.set_mode": SAFETY,     # the halt switch
    # listed so that no order-side write is left to the default
    **{name: SCREEN for name in (
        "ExecutionController.replay_session", "McpController.activate_agent",
        "McpController.deactivate_agent", "McpController.draft_token",
        "McpController.mint_confirm_token", "McpController.update_agent",
        "OrdersController.create_draft", "OrdersController.delete_draft",
        "OrdersController.update_draft", "OrdersController.reconcile_algo_orders",
        "OrdersController.reconcile_single_order",
    )},
    "FundsController.get_order_margin": ORDER,
}

# Background task name (as given to create_task / the supervisor) -> level.
TASK_LEVELS: dict[str, int] = {
    "bg-expiry-watch": SAFETY,
    "bg-chase-recovery": SAFETY,       # and "bg-chase-recovery-<order id>"
    "bg-open-order-watchdog": ORDER,
    "bg-order-poll": ORDER,
    "bg-cancel-failed": ORDER,
    "bg-agent-close-auto-release": ORDER,
    "bg-market": SCREEN,
    "bg-instruments": SCREEN,
    "bg-chain-instruments": SCREEN,
    "bg-paper-chase": SCREEN,
    "bg-performance": SCREEN,          # positions the loss agents evaluate
    "bg-ticker-watchdog": SCREEN,
    "bg-market-cycle": SCREEN,         # and "bg-market-cycle-<country>"
    "bg-market-lifecycle": SCREEN,
    "bg-closed-hours-refresh": SCREEN,
    "bg-trade-fill-poll": SCREEN,
    "bg-news-keepwarm": BACKGROUND,
    "bg-settings-reload": BACKGROUND,
    "bg-warm-backfill": BACKGROUND,
    "bg-deploy-sync-check": BACKGROUND,
}

# Market cycle task key -> level.
ACTIVITY_LEVELS: dict[str, int] = {
    **{key: SCREEN for key in (
        "broker_daily", "calendar_refresh", "chain_instruments", "close_summary",
        "devolve_backfill", "draft_sweep", "entry_baseline", "instruments",
        "market_status_report", "mcx_snapshot", "mcx_ticker_stop", "movers_snapshot",
        "nav_final", "nav_interim", "nonmcx_snapshot", "nonmcx_unsub",
        "perf_snapshot", "prev_close_marker", "price_close_cds", "price_close_mcx",
        "price_close_nfo", "price_close_nse", "price_fill", "price_settle_cds",
        "price_settle_mcx", "price_settle_nfo", "price_settle_nse",
        "snapshot_health_cds", "snapshot_health_mcx", "snapshot_health_nse",
        "strategy_snapshot", "ticker_connect", "trade_fill_reconcile",
    )},
    **{key: BACKGROUND for key in (
        "app_messages_prune", "content_digest", "content_market", "content_news",
        "content_outlook", "hedge_proxy_regression", "market_cycle_prune",
        "mcp_audit_cleanup", "monthly_statement", "news_retention_purge",
        "pnl_dhan", "pnl_dhan_derive", "pnl_kite", "pnl_sync_done",
        "purge_admin_email_events", "purge_audit_log", "purge_impersonation_events",
        "purge_perf_snapshots", "purge_persistence", "purge_sparkline_rows",
        "purge_visitor_log", "sim_cleanup", "sparkline_warm_mcx",
        "sparkline_warm_night", "sparkline_warm_nonmcx", "tradebook_gap_check",
        "visitor_log",
    )},
}


def handler_name(route_handler: Any) -> str:
    """`Owner.method` (or the function name) of a Litestar route handler."""
    return getattr(getattr(route_handler, "fn", None), "__qualname__", "")


def route_level(route_handler: Any) -> int:
    name = handler_name(route_handler)
    return HANDLER_LEVELS.get(
        name, ROUTE_LEVELS.get(name.split(".")[0], DEFAULT_ROUTE_LEVEL))


def _is_prod() -> bool:
    """Dev shares prod's conn service and limiter, and only trades on paper, so
    its tasks and agents never go ahead of screens."""
    from backend.shared.helpers.utils import is_prod_branch
    return is_prod_branch()


def task_level(name: str) -> int:
    for family in ("bg-market-cycle", "bg-chase-recovery"):
        if name.startswith(family):
            name = family
    level = TASK_LEVELS.get(name, DEFAULT_TASK_LEVEL)
    return level if _is_prod() else max(level, SCREEN)


def activity_level(key: str) -> int:
    return ACTIVITY_LEVELS.get(key, DEFAULT_TASK_LEVEL)


def declare_request_level(route_handler: Any) -> None:
    """Set the current request's level (Litestar `before_request`)."""
    set_level(route_level(route_handler))


def at_action_level(run: Callable) -> Callable:
    """Agent actions run at level 1; simulator, replay and dev (paper) runs
    never go ahead of live work."""
    @functools.wraps(run)
    async def _execute(agent, actions: list, context: dict):
        simulated = (context.get("sim_mode") or context.get("replay_mode")
                     or not _is_prod())
        with raise_level(SCREEN if simulated else SAFETY):
            return await run(agent, actions, context)
    return _execute
