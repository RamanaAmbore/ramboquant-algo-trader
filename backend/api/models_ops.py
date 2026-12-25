"""
ORM models split from models.py (broker events, sim, market, settings, books).

Re-exported from backend.api.models (same Base.metadata).
"""

from datetime import date, datetime, time, timezone
from typing import Optional

from sqlalchemy import Boolean, Date, DateTime, Float, ForeignKey, Index, Integer, JSON, Numeric, String, Text, Time, UniqueConstraint, text
from sqlalchemy import func
from sqlalchemy.dialects.postgresql import ARRAY as PG_ARRAY, JSONB
from sqlalchemy.orm import Mapped, mapped_column


from backend.api.database import Base




class BrokerConnectionEvent(Base):
    __tablename__ = "broker_connection_events"

    id:         Mapped[int]            = mapped_column(primary_key=True, autoincrement=True)
    account:    Mapped[str]            = mapped_column(String(32), nullable=False, index=True)
    broker_id:  Mapped[str]            = mapped_column(String(32), nullable=False)
    event_type: Mapped[str]            = mapped_column(String(32), nullable=False, index=True)
    event_ts:   Mapped[datetime]       = mapped_column(
        DateTime(timezone=True), nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )
    detail:     Mapped[Optional[dict]] = mapped_column(JSONB, nullable=True)


class BrokerIssueDaily(Base):
    __tablename__ = "broker_issue_daily"
    __table_args__ = (
        UniqueConstraint("broker_id", "account", "issue_date",
                         name="uq_broker_issue_daily_broker_account_date"),
        Index("ix_broker_issue_daily_date", "issue_date"),
        Index("ix_broker_issue_daily_broker_date", "broker_id", "issue_date"),
    )
    id:          Mapped[int]      = mapped_column(primary_key=True, autoincrement=True)
    broker_id:   Mapped[str]      = mapped_column(String(32), nullable=False)
    account:     Mapped[str]      = mapped_column(String(32), nullable=False)
    issue_date:  Mapped[date]     = mapped_column(Date, nullable=False)
    issue_count: Mapped[int]      = mapped_column(Integer, nullable=False, default=0)
    breakdown:   Mapped[Optional[dict]] = mapped_column(JSONB, nullable=True)
    updated_at:  Mapped[datetime] = mapped_column(DateTime(timezone=True),
                                                   nullable=False,
                                                   default=lambda: datetime.now(timezone.utc),
                                                   onupdate=lambda: datetime.now(timezone.utc))


# ---------------------------------------------------------------------------
# Sim iteration — one row per simulator iteration. A single `/start` call
# with `iterations: N` creates N rows, all sharing the same `parent_run_id`
# (the SimIteration row of iteration 1). Stats land in `summary_json` at
# the end of each iteration so reports survive a `/clear` wipe of the
# detailed event/order rows.
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# Sim recording — deterministic event log for "replay this sim run later".
#
# When the operator runs a sim with record_mode=true, SimDriver buffers
# every state-mutating event (tick, position add/close, GTT lifecycle,
# chase fill, agent fire) with a relative timestamp. On sim stop the
# buffer flushes to one row here. SimReplayDriver consumes the row to
# re-emit the events at configurable speed — the operator's screen
# looks identical to the original run.
#
# Industry analogue: NinjaTrader Market Replay binary, IBKR session log
# replay. Event-stream recording (not input-only) keeps replay
# deterministic regardless of code changes between record + replay.
# ---------------------------------------------------------------------------

class SimRecording(Base):
    __tablename__ = "sim_recordings"

    id: Mapped[int]            = mapped_column(primary_key=True, autoincrement=True)
    # Operator-supplied free-form label ("NIFTY -3% with Default-Bull").
    label: Mapped[str]         = mapped_column(String(160), nullable=False, default="")
    scenario: Mapped[Optional[str]]   = mapped_column(String(64), nullable=True)
    seed_mode: Mapped[Optional[str]]  = mapped_column(String(32), nullable=True)
    # Wall-clock timestamps of the recording window. duration_sec is
    # ended_at - started_at; surfaced as a column so the Replays tab
    # doesn't have to compute it client-side.
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )
    ended_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True,
    )
    duration_sec: Mapped[float] = mapped_column(Numeric(12, 4), nullable=False, default=0.0)
    tick_count: Mapped[int]    = mapped_column(Integer, nullable=False, default=0)
    event_count: Mapped[int]   = mapped_column(Integer, nullable=False, default=0)
    # Event log — list of {t, kind, payload} dicts. Compact at ~150 KB
    # per ~10-min sim; bounded by SimDriver's tick rate * duration.
    payload: Mapped[dict]      = mapped_column(JSONB, nullable=False, default=dict)
    owner_user_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )


class SimIteration(Base):
    __tablename__ = "sim_iterations"

    id: Mapped[int]                = mapped_column(primary_key=True, autoincrement=True)
    slug: Mapped[str]              = mapped_column(String(64), nullable=False, unique=True, index=True)
    # First iteration of a multi-run; iteration 1 references itself.
    parent_run_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("sim_iterations.id", ondelete="SET NULL"),
        nullable=True, index=True,
    )
    iteration_index: Mapped[int]   = mapped_column(Integer, nullable=False, default=1)
    iterations_total: Mapped[int]  = mapped_column(Integer, nullable=False, default=1)
    regime: Mapped[str]            = mapped_column(String(64), nullable=False)
    seed: Mapped[Optional[int]]    = mapped_column(Integer, nullable=True)
    started_at: Mapped[datetime]   = mapped_column(
        DateTime(timezone=True), nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )
    ended_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    # 'book_empty' | 'time_limit' | 'scenario_complete' | 'stopped' | 'failed'
    end_reason: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    # Full start() params as JSON — used by /replay to reconstruct the run
    params_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # End-of-iteration stats: P&L per account, # agent fires, # orders, etc.
    summary_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)


# ---------------------------------------------------------------------------
# Market report — single-row cache (id=1). Reused across deploys when <24h old.
# ---------------------------------------------------------------------------

class MarketReport(Base):
    __tablename__ = "market_report"

    id: Mapped[int]            = mapped_column(Integer, primary_key=True)
    content: Mapped[str]       = mapped_column(Text, nullable=False)
    cycle_date: Mapped[str]    = mapped_column(String(32), nullable=False)
    refreshed_at: Mapped[str]  = mapped_column(String(128), nullable=False)
    generated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )
    # 'ai' | 'digest' (deterministic non-AI snapshot). NULL = legacy row
    # written before 2026-12-16 (treated as AI). Migration:
    # database._migrate_market_report_generated_by.
    generated_by: Mapped[str | None] = mapped_column(String(16), nullable=True)


class MarketOutlook(Base):
    """Qualitative month-ahead market outlook/thesis (2026-12) — directional
    bias + named catalysts/risks per asset class, and how current
    holdings/positions would likely be affected. Same id=1 upsert shape as
    MarketReport. Generated once daily by
    `background._perform_outlook_refresh_once`, AFTER that day's
    MarketReport + news have both refreshed (the outlook prompt consumes
    their content as input) — never generated from a live request; the
    `GET /api/market/outlook` route is DB-read-only."""
    __tablename__ = "market_outlook"

    id: Mapped[int]            = mapped_column(Integer, primary_key=True)
    content: Mapped[str]       = mapped_column(Text, nullable=False)
    cycle_date: Mapped[str]    = mapped_column(String(32), nullable=False)
    refreshed_at: Mapped[str]  = mapped_column(String(128), nullable=False)
    generated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )


# ---------------------------------------------------------------------------
# Agent grammar — the extensible token catalog that defines every condition,
# notify channel, and action available to the Agent engine. Built-in tokens
# are seeded at startup with is_system=True; operators add/tune runtime
# tokens via the admin UI (planned) without restarting.
# ---------------------------------------------------------------------------

class GrammarToken(Base):
    __tablename__ = "grammar_tokens"

    id: Mapped[int]           = mapped_column(primary_key=True, autoincrement=True)

    # Three grammar domains — each has its own token namespace:
    #   'condition' : metric, scope, operator, function
    #   'notify'    : channel, format, template
    #   'action'    : action_type
    grammar_kind: Mapped[str] = mapped_column(String(16),  nullable=False, index=True)
    token_kind: Mapped[str]   = mapped_column(String(32),  nullable=False, index=True)
    token: Mapped[str]        = mapped_column(String(128), nullable=False)

    # Semantic classification of the value the token produces or accepts.
    # 'number' | 'string' | 'boolean' | 'enum' | 'array' | 'object' | 'void'
    value_type: Mapped[Optional[str]] = mapped_column(String(16),  nullable=True)
    # Human-readable unit for numeric metrics: "₹", "%", "₹/min", "%/min", "min", ...
    units: Mapped[Optional[str]]      = mapped_column(String(16),  nullable=True)
    description: Mapped[str]          = mapped_column(Text,        nullable=False, default="")

    # Dispatch pointer. For metric/scope/operator/action_type/function: dotted
    # path to a Python resolver/handler function. For channel/format: dotted
    # path to a class or callable. The engine imports by name at reload time.
    resolver: Mapped[Optional[str]]   = mapped_column(String(256), nullable=True)

    # Structured schema describing expected params — used by the admin UI to
    # render forms and by the runtime to validate. Shape:
    #   {"param_name": {"type": "number|string|enum|...", "required": true,
    #                    "enum": [...], "default": ..., "token_ref_ok": true}}
    params_schema: Mapped[Optional[dict]] = mapped_column(JSONB, nullable=True)
    # For enum value_types: list of legal string values.
    enum_values: Mapped[Optional[list]]   = mapped_column(JSONB, nullable=True)
    # For notify template tokens: the template body with ${placeholder} syntax.
    template_body: Mapped[Optional[str]]  = mapped_column(Text, nullable=True)

    # System tokens ship with the code and are regenerated from seeds each boot.
    # Operators cannot delete them; they can only deactivate. Custom tokens have
    # is_system=False and are freely editable/deletable via the admin UI.
    is_system: Mapped[bool]   = mapped_column(Boolean, nullable=False, default=False)
    is_active: Mapped[bool]   = mapped_column(Boolean, nullable=False, default=True)
    # Where a token's data lives, e.g. {"table": "log_events", "column": "tags", "match": "contains"}.
    source: Mapped[Optional[dict]] = mapped_column(JSONB, nullable=True)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False,
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
    )

    __table_args__ = (
        UniqueConstraint('grammar_kind', 'token_kind', 'token',
                         name='uq_grammar_token'),
    )


# ---------------------------------------------------------------------------
# Settings — DB-backed tunables. Previously lived in backend_config.yaml;
# moved here so operators can tweak thresholds, cadences, and capability
# flags from /admin/settings without a deploy. Seeded on first boot from
# YAML defaults (see backend/api/algo/settings_seed.py).
# ---------------------------------------------------------------------------

class Setting(Base):
    __tablename__ = "settings"

    id: Mapped[int]           = mapped_column(primary_key=True, autoincrement=True)
    # Bucket name shown as a section heading on /admin/settings. Seeded
    # buckets: alerts / performance / simulator / notifications / logging.
    category: Mapped[str]     = mapped_column(String(32), nullable=False, index=True)
    # Dotted path key, unique across all categories.
    key: Mapped[str]          = mapped_column(String(128), unique=True, nullable=False, index=True)
    # Value type discriminator: 'int' | 'float' | 'bool' | 'string' | 'enum'.
    value_type: Mapped[str]   = mapped_column(String(16), nullable=False)
    # Serialised value string — always text; parsers handle coercion.
    value: Mapped[str]        = mapped_column(Text, nullable=False, default="")
    # Default shipped with the code; used when "Reset" is pressed.
    default_value: Mapped[str] = mapped_column(Text, nullable=False, default="")
    # One-line human description rendered in the UI.
    description: Mapped[str]  = mapped_column(Text, nullable=False, default="")
    # For enum: {"enum": ["..."]}. For numeric: {"min": ..., "max": ..., "step": ...}.
    schema: Mapped[Optional[dict]] = mapped_column(JSONB, nullable=True)
    # Units shown after the value in the UI: '₹', '%', 'min', '₹/min', etc.
    units: Mapped[Optional[str]]   = mapped_column(String(16), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False,
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
    )


# ---------------------------------------------------------------------------
# Agent templates — RETIRED (Sprint D2, Agent/Bracket/Template unification
# phase, 2026-10). The `AgentTemplate` model / `agent_fragments` table that
# used to live here were fully migrated into `Agent` rows with
# `kind='template'` (see `Agent` below, and
# `backend/api/algo/template_registry.py`'s `migrate_and_retire_agent_
# fragments()` for the one-time backfill-then-drop migration). A saved
# condition/notify sub-tree is now just an ordinary `Agent` row, referenced
# inline via `{"$ref": "<slug>"}` exactly as before — only the storage
# changed, not the `$ref` mechanism itself.
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# `OrderTemplate` (the `order_templates` table) removed in full (Bracket/
# Template-GTT removal, T3.6, 2026-11, the final sub-sprint of a 6-part
# removal — see T3.1-T3.5 for everything that stopped reading/writing it
# first). It used to carry the TP/SL/Wing exit-rule presets the operator
# picked at OrderTicket submit time; that whole template-attach pipeline
# (`backend/api/algo/template_attach.py`) was deleted in T3.1. The table
# and the 6 `AlgoOrder`/`Agent` columns that pointed at or mirrored it are
# dropped via the idempotent `_migrate_drop_order_templates_and_bracket_
# columns` migration (`database.py`).
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# News headlines — accumulated throughout the day, truncated at 07:00 IST
# ---------------------------------------------------------------------------

class NewsHeadline(Base):
    __tablename__ = "news_headlines"

    link: Mapped[str]          = mapped_column(Text, primary_key=True)
    title: Mapped[str]         = mapped_column(Text, nullable=False)
    source: Mapped[str]        = mapped_column(String(128), nullable=False, default="")
    timestamp_display: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    published_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )


# ---------------------------------------------------------------------------
# Broker accounts — DB-backed credentials with at-rest encryption.
# secrets.yaml seeds this table on first run; subsequent CRUD edits go
# through the /admin/brokers UI and the Connections singleton reloads
# from here without a service restart.
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# Daily book — per-account, per-symbol end-of-day snapshot for P&L tracking
# ---------------------------------------------------------------------------

class DailyBook(Base):
    """Per-account, per-symbol daily snapshot — feeds the P&L
    date-range page. One row per (date, account, kind, symbol)."""
    __tablename__ = "daily_book"

    id: Mapped[int]            = mapped_column(primary_key=True, autoincrement=True)
    date: Mapped[datetime]     = mapped_column(Date, nullable=False, index=True)
    account: Mapped[str]       = mapped_column(String(32), nullable=False, index=True)
    segment: Mapped[str]       = mapped_column(String(16), nullable=False)   # 'equity' | 'commodity' | 'currency' | 'derivatives'
    kind: Mapped[str]          = mapped_column(String(16), nullable=False)   # 'holdings' | 'positions' | 'trades'
    symbol: Mapped[str]        = mapped_column(String(64), nullable=False)
    exchange: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)
    qty: Mapped[int]           = mapped_column(Integer, nullable=False, default=0)
    lots: Mapped[int]          = mapped_column(Integer, nullable=False, default=1)
    lot_size: Mapped[int]      = mapped_column(Integer, nullable=False, default=1)
    avg_cost: Mapped[Optional[float]] = mapped_column(Numeric(16, 4), nullable=True)
    ltp: Mapped[Optional[float]]      = mapped_column(Numeric(16, 4), nullable=True)
    day_pnl: Mapped[Optional[float]]  = mapped_column(Numeric(16, 4), nullable=True)
    total_pnl: Mapped[Optional[float]] = mapped_column(Numeric(16, 4), nullable=True)
    # Frozen first-write per (date, account, kind, symbol). Captures
    # the prior-session settlement LTP at the first snapshot of each
    # trading day. COALESCE in the UPSERT ensures subsequent writes never
    # overwrite a non-NULL value. Used by _positions_snapshot() to supply
    # a correct prev_close during closed-hours reads instead of LTP.
    prev_close: Mapped[Optional[float]] = mapped_column(Numeric(16, 4), nullable=True)
    prev_close_backup: Mapped[Optional[float]] = mapped_column(Numeric(16, 4), nullable=True)
    # GAP-10: provenance of prev_close ('settlement' | 'broker'); NULL on legacy rows.
    prev_close_source: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)
    payload_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)  # raw row for forensics
    captured_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        nullable=False,
    )

    __table_args__ = (
        # One snapshot per symbol per day per account per kind. Re-running
        # the snapshot updates the row instead of duplicating.
        UniqueConstraint("date", "account", "kind", "symbol", name="uq_daily_book_day_acct_kind_sym"),
        # Sprint F (post-audit) — `_override_stale_close_from_snapshot`
        # (Sprint D) runs on every `/api/positions/` cache miss and
        # executes a `DISTINCT ON (account, symbol) ... ORDER BY
        # account, symbol, captured_at DESC` over kind='positions'.
        # With ~100 positions × multiple accounts that's a real query.
        # Composite supports the DISTINCT ON sort.
        Index(
            "ix_daily_book_kind_acct_sym_captured",
            "kind", "account", "symbol", "captured_at",
        ),
    )


class AdminEmailEvent(Base):
    """Audit row for admin/designated outbound emails to partners.
    One row per /api/admin/email-partners POST — captures who sent
    what to whom, when, and how many deliveries succeeded."""
    __tablename__ = "admin_email_events"

    id:               Mapped[int]      = mapped_column(primary_key=True, autoincrement=True)
    created_at:       Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False,
        default=lambda: datetime.now(timezone.utc),
        index=True,   # backs admin.py ORDER BY created_at DESC (slice T-8b)
    )
    actor_username:   Mapped[str]      = mapped_column(String(64), nullable=False, index=True)
    actor_role:       Mapped[str]      = mapped_column(String(32), nullable=False)
    # JSON array of usernames actually sent to (post-resolution of presets).
    recipients:       Mapped[list]     = mapped_column(JSONB, nullable=False, default=list)
    subject:          Mapped[str]      = mapped_column(String(256), nullable=False)
    # First 500 chars of body — full body NOT persisted to bound PII risk + DB size.
    body_preview:     Mapped[str]      = mapped_column(Text, nullable=False, default="")
    sent_count:       Mapped[int]      = mapped_column(Integer, nullable=False, default=0)
    failed_count:     Mapped[int]      = mapped_column(Integer, nullable=False, default=0)
    # First 200 chars of per-recipient failure notes; empty when all sent.
    failures_summary: Mapped[str]      = mapped_column(Text, nullable=False, default="")


class BrokerAccount(Base):
    __tablename__ = "broker_accounts"

    id: Mapped[int]              = mapped_column(primary_key=True, autoincrement=True)
    # Account code (e.g. "ZG0790") — keep unique so the code paths that
    # already key on this string keep working without a per-row id rewrite.
    account: Mapped[str]         = mapped_column(String(32), unique=True, nullable=False)
    # Canonical vendor identifier. Matches the key in registry._ADAPTERS.
    # Values: "zerodha_kite" (canonical), "kite" (legacy YAML-seeded alias).
    # Future values: "upstox", "angel_one", "dhan", "fyers" etc.
    # Column width 32 to accommodate future multi-word identifiers.
    broker_id: Mapped[str]       = mapped_column(String(32), nullable=False, default="zerodha_kite")
    # api_key is plaintext — Kite API keys aren't a credentialing secret
    # (they pair with api_secret to authenticate, but the key alone leaks
    # nothing). Keeping it in the clear means it shows up unmasked in
    # admin UI lists, which is what operators expect.
    # Type TEXT (not VARCHAR(64)) because some vendors use long JWTs
    # as the api_key value — Groww in particular: their api_key is a
    # ~900-char JWT used as the Bearer header for the access-token mint
    # endpoint, not a short ID like Kite's. Kept TEXT to accommodate
    # any future vendor that does the same.
    api_key: Mapped[str]         = mapped_column(Text, nullable=False)
    # Fernet-encrypted; key derived from cookie_secret via HKDF.
    api_secret_enc: Mapped[str]  = mapped_column(Text, nullable=False)
    password_enc: Mapped[str]    = mapped_column(Text, nullable=False)
    totp_token_enc: Mapped[str]  = mapped_column(Text, nullable=False)
    # IPv6 source binding (Kite enforces one IP per app). Optional —
    # accounts without this fall back to the OS default route.
    source_ip: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    is_active: Mapped[bool]      = mapped_column(Boolean, nullable=False, default=True)
    notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    # ── Multi-broker fields (Sprint 2 prep, May 2026) ─────────────────
    # client_id — for brokers that authenticate by client_id + permanent
    #             access_token (Dhan-style) rather than the api_key /
    #             api_secret / TOTP flow Kite uses. Plaintext, like
    #             api_key (the client_id alone doesn't authenticate).
    # access_token_enc — Fernet-encrypted long-lived access token for
    #             Dhan-style brokers. Operators paste the token from
    #             the broker dashboard; we encrypt at rest and the
    #             adapter reads it during Connections.rebuild_from_db.
    # priority — fallback ordering for PriceBroker market-data calls.
    #            Lower = tried first. Lets the operator tune "if Kite
    #            rate-limits, hit Dhan next" without code changes.
    # extra_config — free-form JSON for per-broker tuning knobs
    #            (rate-limit overrides, custom endpoints, future
    #            adapter settings). Adapters read what they need;
    #            unknown keys are ignored.
    client_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    access_token_enc: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    priority: Mapped[int]            = mapped_column(Integer, nullable=False, default=100)
    extra_config: Mapped[dict]       = mapped_column(JSONB, nullable=False, default=dict)
    # When True (default), this account is eligible for /api/options/historical
    # fallback. The historical endpoint walks the ordered list returned by
    # get_historical_brokers(); accounts with this flag False are skipped so
    # operators can reserve low-rate-limit accounts for order-flow only.
    historical_data_enabled: Mapped[bool] = mapped_column(
        Boolean, default=True, nullable=False, server_default="true"
    )
    # ── Per-account poll priority (Dhan-only, Jul 2026) ───────────────────
    # poll_priority — controls how often the background 30s poller
    #   re-fetches positions/holdings/margins for THIS account.
    #   hot (default) = every 30s, warm = every 120s, cold = every 600s.
    #   Kite + Groww accounts ignore this field; it gates ONLY the Dhan
    #   background poll path.  Values: 'hot' | 'warm' | 'cold'.
    # auto_downgrade_enabled — when True the breaker-open history watcher
    #   will automatically drop this account to 'cold' after ≥5 breaker
    #   opens within a 15-min window.
    # auto_downgraded_at — epoch when the last auto-downgrade fired;
    #   NULL means the current poll_priority was set manually.
    # auto_downgrade_reason — human-readable cause string stamped at
    #   auto-downgrade time, e.g. "5 breaker opens in 15 min".
    poll_priority: Mapped[str] = mapped_column(
        String(8), nullable=False, default="hot", server_default="hot"
    )
    auto_downgrade_enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    auto_downgraded_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    auto_downgrade_reason: Mapped[Optional[str]] = mapped_column(
        Text, nullable=True
    )
    # ── Per-account circuit breaker opt-in (Jul 2026) ────────────────────
    # circuit_breaker_enabled — when True, the 3-fail / 5-min open-circuit
    #   breaker is fully active for this account.  When False (the default)
    #   the account still gets its last_ok_at / last_fail_at health stamps
    #   for the admin badge but the OPEN / HALF-OPEN state machine is
    #   bypassed so transient blips on one account never freeze the others.
    #   Currently opt-in only for DH6847; all other accounts stay at False
    #   unless the operator explicitly toggles via PATCH /api/admin/brokers/{id}.
    circuit_breaker_enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    # ── Display ordering (Jul 2026) ───────────────────────────────────────
    # display_order — canonical position for UI surfaces: dropdowns,
    #   health-badge chip popup, PerformancePage rows, dashboard tables,
    #   order-ticket pickers. Lower = shown earlier.
    #   Seeded at startup via _ensure_shared_broker_schema() one-shot
    #   migration (settings marker 'migrations.display_order_seeded_v1').
    #   Operator can adjust live via PATCH /api/admin/brokers/{id}.
    #   Default 500 so new/unknown accounts land in the middle, not last.
    display_order: Mapped[int] = mapped_column(
        Integer, nullable=False, default=500, server_default="500"
    )
    # ISO-3166 alpha-2 country this account trades in (country/currency
    # backlog Sprint 3). Existing rows read "IN" via the additive migration
    # `_migrate_broker_accounts_country`. Validated against the exchange
    # registry's COUNTRIES in routes/brokers.py.
    country: Mapped[str] = mapped_column(
        String(2), nullable=False, default="IN", server_default="IN"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False,
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
    )
