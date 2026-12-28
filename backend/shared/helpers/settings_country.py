"""Which settings belong to a country, and the key each country's value is stored under
(#147). Every seeded key is in exactly one of the two sets (`test_settings_country.py`).

The default country (IN) keeps the plain key, so nothing migrates. Any other country is
stored as `<category>.<cc>.<name>` (the market-cycle marker convention) and never reads
IN's value: `country_value` raises when its own value is missing.
"""
from __future__ import annotations

from backend.shared.helpers.settings_registry import _EXPIRY, _k

DEFAULT_COUNTRY = "IN"

# market hours, schedules, holidays, expiry / close, market cycle, currency, regulation,
# broker accounts
COUNTRY_SCOPED: "frozenset[str]" = frozenset(_EXPIRY + (
    "market.extra_trading_days", "market.bellwether_symbols",
    "market.claude_primary_enabled", "market.claude_wait_until_ist",
    "market_lifecycle.settled_offset_min", "algo.expiry_check_time",
    "performance.open_summary_offset_min", "performance.close_summary_offset_min",
    "alerts.baseline_offset_min",          # minutes after the session start
    "alerts.suppress_delta_abs",           # an amount of money in the home currency
    "compliance.algo_id",                  # the regulator's algo id
    # a broker account trades in one country
    "connections.price_account", "connections.sparkline_account", "orders.default_account",
))

GLOBAL: "frozenset[str]" = frozenset(
    _k("alerts", ("cooldown_minutes rate_window_min suppress_delta_pct show_underlying_breakdown "
                  "max_underlyings_per_alert show_rate_in_static_alerts "
                  "summary_show_underlying_breakdown fire_at_window_sec urgent_repeat_count"))
    + _k("polling", "idle_timeout_min book_live_ms book_closed_ms slow_ms trade_fill_poll_seconds")
    + _k("simulator", ("positions_every_n_ticks auto_stop_minutes default_rate_ms "
                       "default_spread_pct chase_max_attempts default_iterations "
                       "default_max_minutes default_regimes default_seed_mode "
                       "default_force_close_on_timeout notify_during_run "
                       "block_during_market_hours iteration_retention_days"))
    + _k("retention", ("algo_events_days algo_order_events_days auth_tokens_days audit_log_days "
                       "visitor_log_days impersonation_events_days admin_email_events_days "
                       "perf_snapshots_days list_funds_hard_cap"))
    + _k("notifications", ("telegram_enabled email_enabled monthly_statement_email "
                           "agent_alerts_enabled market_summary_enabled visitor_report_enabled "
                           "market_feed_enabled genai_enabled"))
    + _k("genai", ("thinking_budget fallback_model backup_provider_enabled backup_base_url "
                   "backup_model backup_timeout_s"))
    + _k("algo", ("chase_interval_seconds aggression_step max_attempts "
                  "chase_rejection_backoff_seconds default_target_pct"))
    + _k("visitors", "report_time_ist retention_days ignore_ips ignore_companies")
    + ("mcp.audit_retention_days",)
    + _k("connections", "retry_count")
    + _k("kite_ticker", "unhealthy_threshold swap_cooldown_seconds all_down_watchdog_seconds")
    + _k("logging", "file_log_level console_log_level error_log_level")
    + _k("log", "db_min_level retention_days")
    + _k("perf", "slow_call_ms slow_route_ms executor_queue_depth window_minutes")
    + _k("quote", "cached_first_s stale_max_s")
    + _k("orders", ("postback_require_token open_order_watchdog_seconds "
                    "order_poll_seconds"))
    + _k("preflight", "enforce_margin_dhan enforce_margin_groww margin_blocks_placement")
    + _k("hedge_proxies", "regression_enabled regression_window_days regression_max_age_days")
    + _k("perf_snapshot", "runtime_enabled runtime_timeout_s")
    + _k("execution", "default_agent_trade_mode dev_active")
    + ("performance.refresh_interval", "pulse.tick_interval_ms", "ui.ltp_flash_pct",
       "hold.agent_close_auto_release_poll_seconds", "templates.wing_max_spread_pct",
       "replay.max_days", "replay.auto_stop_minutes", "auth.enforce_password_standard",
       "audit.log_failed_mutations", "debug.ohlcv_trace")
)


def scope_of(key: str) -> str:
    return "country" if key in COUNTRY_SCOPED else "global"


def storage_key(key: str, country: str = DEFAULT_COUNTRY) -> str:
    """The settings-table key holding `key` for `country`."""
    code = (country or DEFAULT_COUNTRY).upper()
    if code == DEFAULT_COUNTRY or key not in COUNTRY_SCOPED:
        return key
    category, name = key.split(".", 1)
    return f"{category}.{code.lower()}.{name}"


def base_key(stored: str) -> "str | None":
    """The seeded key behind a country-qualified row, None for any other key."""
    parts = stored.split(".", 2)
    if len(parts) != 3 or len(parts[1]) != 2:
        return None
    key = f"{parts[0]}.{parts[2]}"
    return key if key in COUNTRY_SCOPED else None


def country_value(key: str, country: str = DEFAULT_COUNTRY) -> str:
    """The saved value of `key` for `country`, as text. Raises LookupError when another
    country has none: market times are never borrowed from IN."""
    from backend.shared.helpers import settings
    stored = storage_key(key, country)
    if stored == key:
        return settings.get_string(key, str(settings.seed_default(key)))
    value = settings._lookup_raw(stored)
    if value is None:
        raise LookupError(f"{key} has no value for {country}")
    return value
