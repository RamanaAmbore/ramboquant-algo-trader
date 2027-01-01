"""
SQLAlchemy async database setup — PostgreSQL.

Two databases on the same PostgreSQL server:
  - ramboq       (production — deploy_branch == 'main')
  - ramboq_dev   (development — any other branch)

Credentials from secrets.yaml: db_user, db_password.
The deploy_branch in backend_config.yaml determines which DB to use.
"""

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from backend.api.persistence.timed_pool import TimedQueuePool
from sqlalchemy.orm import DeclarativeBase

from backend.shared.helpers.utils import resolved_deploy_branch
from backend.shared.helpers.utils import config, is_prod_branch, secrets
from backend.shared.helpers.db_guard import guard_test_db_name
from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger(__name__)


def _build_url() -> str:
    """
    Build the PostgreSQL URL from secrets.yaml + the resolved deploy branch.

    Uses `is_prod_branch()` (resolved once at `backend.shared.helpers.utils`
    import time from the committed YAML scalar cross-checked against the
    real on-disk install path / an explicit env override) rather than a raw
    raw YAML `deploy_branch` read — this is the exact scenario Sprint 1
    (D4) exists to protect: a lost server-side branch patch must never
    silently point dev at the prod database.
    """
    user     = secrets.get("db_user", "rambo_admin")
    password = secrets.get("db_password", "")
    host     = secrets.get("db_host", "localhost")
    port     = secrets.get("db_port", 5432)

    db_name = guard_test_db_name("ramboq" if is_prod_branch() else "ramboq_dev")

    url = f"postgresql+asyncpg://{user}:{password}@{host}:{port}/{db_name}"
    logger.info(f"Database: PostgreSQL → {db_name} on {host}:{port}")
    return url


DATABASE_URL = _build_url()

engine = create_async_engine(
    DATABASE_URL,
    echo=False,
    poolclass=TimedQueuePool,  # counts checkout waits per priority level (#197)
    pool_size=5,
    max_overflow=10,
    pool_pre_ping=True,   # validate connections on checkout; prevents stale-conn errors after overnight idle
    pool_recycle=1800,    # recycle proactively every 30 min — before pgbouncer / server idle timeout
)
async_session = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)


def _build_shared_url() -> str:
    """Build the PostgreSQL URL that always points to the shared `ramboq`
    database, regardless of which branch/env is running.

    Used exclusively for the `broker_accounts` table so that both the dev
    API and the prod API read and write the same set of broker credentials.
    All other tables (users, algo_orders, agents, ...) stay on the
    branch-local DB via the regular `async_session`.

    NOTE: broker_accounts schema changes (ALTER TABLE ... IF NOT EXISTS)
    still run against the branch-local DB via `init_db()` — those are
    idempotent no-ops on `ramboq_dev` and the real effective migration
    always lands first on `ramboq` (the shared table). Do NOT move
    broker_accounts DDL here; keep it in init_db so the prod DB gets it.

    NOTE: `_reload_connections` (brokers.py) calls `Connections.rebuild_from_db()`
    locally. When `RAMBOQ_USE_CONN_SERVICE=1` that path short-circuits and
    does NOT ping conn_service's `/rebuild` endpoint — conn_service sees the
    updated shared DB only on its next scheduled poll or manual restart.
    That is a pre-existing gap; surfaced here for operator awareness.
    """
    user     = secrets.get("db_user", "rambo_admin")
    password = secrets.get("db_password", "")
    host     = secrets.get("db_host", "localhost")
    port     = secrets.get("db_port", 5432)
    url = f"postgresql+asyncpg://{user}:{password}@{host}:{port}/{guard_test_db_name('ramboq')}"  # always the shared prod DB
    logger.info("Shared broker DB: PostgreSQL -> ramboq on %s:%s", host, port)
    return url


_SHARED_DATABASE_URL = _build_shared_url()

# Separate engine/session for tables shared between dev and prod branches.
# Currently only `broker_accounts` uses this session. Sized conservatively
# (pool_size=3) because the shared DB sees half the write traffic of the
# main engine even in the worst case.
_shared_engine = create_async_engine(
    _SHARED_DATABASE_URL,
    echo=False,
    pool_size=3,
    max_overflow=5,
    pool_pre_ping=True,   # same rationale as primary engine
    pool_recycle=1800,
)
shared_async_session = async_sessionmaker(
    _shared_engine, class_=AsyncSession, expire_on_commit=False
)


# ---------------------------------------------------------------------------
# Dev-only, read-only cross-database session for `broker_pnl_history`
# (2026-11-29, operator-requested). Prod and dev each already run on an
# entirely separate PostgreSQL database (`ramboq` / `ramboq_dev`) on the
# SAME physical host — confirmed live: `ramboq_dev.broker_pnl_history`
# has 0 rows while `ramboq` carries the real Kite/Dhan backfill. The
# operator wants dev's "Historical Performance" / admin Tradebook+Ledger
# surfaces to read that real data LIVE from prod's own table, rather than
# duplicating or syncing it — the same "read the one real source of
# truth" shape the `broker_accounts` shared-DB mechanism above already
# uses, but for `broker_pnl_history` instead, and READ-ONLY (unlike
# `shared_async_session`, which is read-write `rambo_admin` and must
# NEVER be reused for this — see `PnlHistorySourceUnavailable` below).
#
# Network feasibility (confirmed via `ssh ramboq`, read-only checks, no
# server config touched): `pg_hba.conf` already has
#   host  all  all  127.0.0.1/32  scram-sha-256
# — maximally permissive (any role, any database, loopback TCP). Dev's
# own process already opens a cross-database connection to `ramboq` for
# `shared_async_session` above, over this exact rule. No `pg_hba.conf`
# or `postgresql.conf` edit, and no reload, is needed for a NEW role —
# only `CREATE ROLE ... ; GRANT CONNECT ON DATABASE ramboq ...; GRANT
# SELECT ON TABLE broker_pnl_history ...` on the server (see the ops
# runbook entry / operator-facing report for the exact commands — this
# repo never runs them itself).
#
# Three independent gates, ALL required, in `_pnl_history_cross_db_enabled()`:
#   1. HARDCODED structural exclusion: `deploy_branch == "main"` (prod)
#      returns False unconditionally, before any config/flag is even
#      read. This is NOT delegated to `is_enabled()` — that helper's
#      `cap_in_prod.<cap>` defaults to True-on-main when the key is
#      absent, which is the wrong default for a mechanism this
#      sensitive. A misconfigured `cap_in_prod` dict (or a future
#      accidental copy-paste of a dev config block onto a prod server)
#      can therefore never activate this on prod, because prod's
#      branch check short-circuits before that dict is even consulted.
#   2. Explicit dev opt-in: `cap_in_dev.pnl_history_read_from_prod: true`
#      in backend_config.yaml — the SAME `cap_in_dev` dict `is_enabled()`
#      reads, deliberately NOT routed through `is_enabled()` itself
#      (which also checks a DB `notifications.*` override first — an
#      unrelated mechanism that could misfire here). `cap_in_dev` is
#      preserved by `deploy.sh`'s config-merge step across every deploy
#      (see that script's own comment), so this survives a `git reset
#      --hard` the same way `cap_in_prod`/`cap_in_dev` always have.
#      Defaults OFF (absent key / False), matching `cap_in_dev`'s own
#      "dev opt-in" convention everywhere else in this codebase.
#   3. Read-only credentials present in `secrets.yaml`
#      (`pnl_history_ro_db_user` / `pnl_history_ro_db_password`) AND that
#      role is NOT the same as `db_user` — a pasted-in `rambo_admin`
#      credential in the read-only slot would silently defeat the whole
#      read-only guarantee, so it is refused outright (logged CRITICAL).
#
# Even with all three gates passed, `_pnl_ro_self_check()` empirically
# verifies (via `has_table_privilege(...)`) that the configured role
# genuinely cannot write to `broker_pnl_history`, once per process, on
# first real use — never trusting configuration alone for a real-money
# P&L table. Any failure — self-check, connection, schema drift (dev
# code querying a column prod's schema doesn't have yet) — raises
# `PnlHistorySourceUnavailable`; callers MUST map that to an explicit
# "unavailable" response (HTTP 503), never a silent fall-back to dev's
# own (empty) local table, which would read as a false "no history"
# (this codebase's missing-vs-zero convention).
# ---------------------------------------------------------------------------

class PnlHistorySourceUnavailable(RuntimeError):
    """Raised when the dev→prod read-only cross-database session for
    `broker_pnl_history` cannot be used — any of: the self-check found
    write privilege, a connection/auth failure, a timeout, or a schema
    mismatch (dev-branch code selecting a column prod's DB doesn't have
    yet — see the module-level comment above `shared_async_session`'s
    dev-only sibling for the deploy-coupling this implies).

    Callers (route handlers) MUST map this to an explicit "unavailable"
    HTTP response (503) — never silently fall back to the local,
    structurally-empty-on-dev table, and never return `0`/`[]` as if it
    were a confirmed answer."""


class _PnlHistoryReadOnlySession(AsyncSession):
    """`AsyncSession` subclass used ONLY by the dev→prod read-only
    sessionmaker (`_build_pnl_history_ro_sessionmaker()`) — never by the
    local `async_session` / `shared_async_session` above.

    A query-time failure against the prod source — a dropped connection,
    a Postgres restart on prod, a schema-drift `ProgrammingError`
    (dev-branch code selecting a column prod's own DB doesn't have yet),
    or the `command_timeout` connect_arg firing mid-query — would
    otherwise surface as a raw, unmapped `DBAPIError`/`OSError`/
    `TimeoutError` from inside a route's `async with session_factory()
    as s: ... await s.execute(...)` block. `resolve_pnl_history_session_
    factory()`'s own try/except covers only building the engine and the
    ONE-TIME self-check that runs before this class's first real query —
    it cannot see a failure on the 2nd, 100th, or 1000th query, long
    after the self-check has already passed. Wrapping `execute()` here
    is the one place that catches every later query, for every caller,
    without a second 503-mapping mechanism at each call site.

    The LOCAL `async_session`/`shared_async_session` are deliberately
    NEVER given this class — a real local-database error must still
    propagate as itself, not be reclassified as a prod-source issue."""

    async def execute(self, *args, **kwargs):
        from sqlalchemy.exc import DBAPIError

        try:
            return await super().execute(*args, **kwargs)
        except PnlHistorySourceUnavailable:
            raise
        except (DBAPIError, OSError, TimeoutError) as e:
            logger.error("[PNL-HISTORY-RO] query against prod failed: %s", e)
            raise PnlHistorySourceUnavailable(
                f"prod broker_pnl_history query failed: {e}"
            ) from e


_PNL_CROSS_DB_ENABLED: "bool | None" = None
_pnl_ro_engine = None
_pnl_ro_sessionmaker = None
_pnl_ro_self_check_done = False


def _pnl_history_cross_db_enabled() -> bool:
    """The three gates described above. Memoised after the first call —
    `deploy_branch`/`cap_in_dev`/secrets are all static for the life of
    a process (a deploy always restarts the process), so re-deriving
    this on every call would be pure overhead, never a different answer
    within one process lifetime."""
    global _PNL_CROSS_DB_ENABLED
    if _PNL_CROSS_DB_ENABLED is not None:
        return _PNL_CROSS_DB_ENABLED

    if resolved_deploy_branch() == "main":
        _PNL_CROSS_DB_ENABLED = False
        return False

    caps = config.get("cap_in_dev") or {}
    if not isinstance(caps, dict) or not caps.get("pnl_history_read_from_prod", False):
        _PNL_CROSS_DB_ENABLED = False
        return False

    ro_user = secrets.get("pnl_history_ro_db_user")
    ro_password = secrets.get("pnl_history_ro_db_password")
    if not ro_user or not ro_password:
        logger.warning(
            "[PNL-HISTORY-RO] cap_in_dev.pnl_history_read_from_prod is set but "
            "pnl_history_ro_db_user/pnl_history_ro_db_password are missing from "
            "secrets.yaml -- falling back to the local database."
        )
        _PNL_CROSS_DB_ENABLED = False
        return False

    if ro_user == secrets.get("db_user", "rambo_admin"):
        logger.critical(
            "[PNL-HISTORY-RO] pnl_history_ro_db_user is the same role as db_user "
            "-- refusing to activate the cross-database read path (this would "
            "silently defeat the read-only guarantee)."
        )
        _PNL_CROSS_DB_ENABLED = False
        return False

    _PNL_CROSS_DB_ENABLED = True
    return True


def _build_pnl_history_ro_sessionmaker():
    """Builds (once, lazily — never at import time, never on prod) the
    engine/sessionmaker for the dev→prod read-only connection. Small
    pool: this is a narrow admin-page reporting surface, not a hot
    path. `connect_args` carries a short connect timeout + a 15s
    statement timeout so a stuck prod-side connection degrades this one
    dev feature quickly rather than hanging a request; `application_name`
    makes the connection identifiable in `pg_stat_activity` on prod."""
    global _pnl_ro_engine, _pnl_ro_sessionmaker
    if _pnl_ro_sessionmaker is not None:
        return _pnl_ro_sessionmaker

    ro_user     = secrets.get("pnl_history_ro_db_user")
    ro_password = secrets.get("pnl_history_ro_db_password")
    host        = secrets.get("db_host", "localhost")
    port        = secrets.get("db_port", 5432)
    url = f"postgresql+asyncpg://{ro_user}:{ro_password}@{host}:{port}/ramboq"

    logger.warning(
        "[PNL-HISTORY-RO] activating cross-database READ-ONLY session to "
        "prod `ramboq.broker_pnl_history` for this dev process."
    )
    _pnl_ro_engine = create_async_engine(
        url,
        echo=False,
        pool_size=2,
        max_overflow=2,
        pool_pre_ping=True,
        pool_recycle=1800,
        connect_args={
            "timeout": 5,
            "command_timeout": 15,
            "server_settings": {"application_name": "ramboq_dev_pnl_ro"},
        },
    )
    _pnl_ro_sessionmaker = async_sessionmaker(
        _pnl_ro_engine, class_=_PnlHistoryReadOnlySession, expire_on_commit=False
    )
    return _pnl_ro_sessionmaker


async def _pnl_ro_self_check(factory) -> None:
    """Empirical, not configuration-trusting: asks Postgres itself
    whether the configured role can (a) genuinely read the table and
    (b) cannot write to it. Runs once per process (gated by
    `_pnl_ro_self_check_done` in the caller) on first real use, not at
    import/startup, since it needs a live connection and an event loop.

    This check alone cannot catch every later failure (a prod restart,
    a schema-drift column mismatch, a mid-query timeout) — those are
    caught per-query by `_PnlHistoryReadOnlySession.execute()` above,
    on every call, not just this first one."""
    from sqlalchemy import text

    async with factory() as session:
        can_select = bool((await session.execute(
            text(
                "SELECT has_table_privilege(current_user, "
                "'public.broker_pnl_history', 'SELECT')"
            )
        )).scalar())
        if not can_select:
            logger.critical(
                "[PNL-HISTORY-RO] configured pnl_history_ro role CANNOT SELECT "
                "from broker_pnl_history -- the GRANT is missing or wrong."
            )
            raise PnlHistorySourceUnavailable(
                "configured pnl_history_ro role has no SELECT privilege on "
                "broker_pnl_history."
            )

        result = await session.execute(
            text(
                "SELECT has_table_privilege(current_user, "
                "'public.broker_pnl_history', 'INSERT,UPDATE,DELETE,TRUNCATE')"
            )
        )
        can_write = bool(result.scalar())
    if can_write:
        logger.critical(
            "[PNL-HISTORY-RO] configured pnl_history_ro role CAN WRITE to "
            "broker_pnl_history -- refusing to use it."
        )
        raise PnlHistorySourceUnavailable(
            "configured pnl_history_ro role has write privilege on "
            "broker_pnl_history -- refusing to use it for the cross-database "
            "read path."
        )


async def resolve_pnl_history_session_factory():
    """The ONE place that decides whether a `BrokerPnlHistory` reader
    should use the dev→prod cross-database read-only factory. Returns
    that factory when all three gates above pass (always False on
    prod); otherwise returns `None`.

    Deliberately returns `None`, NOT this module's own `async_session`,
    when disabled. `pnl_history.py` and `routes/history.py` each import
    `async_session` differently — `pnl_history.py` re-imports it fresh
    INSIDE each function body (so it already sees a monkeypatched
    `backend.api.database.async_session`), while `routes/history.py`
    binds it ONCE at module import time into its own `history.py`
    namespace (so tests monkeypatch `history.async_session` directly,
    per that file's own `console_session_factory` fixture comment — "
    patching the attribute on the original `backend.api.database`
    module has no effect on the already-bound name in `history`'s
    namespace"). If THIS function returned `database.async_session`
    directly, it would silently read the WRONG (unpatched) reference
    for any caller that relies on its own locally-bound name — exactly
    the bug this `None` contract avoids. Each caller falls back to
    its OWN appropriate local `async_session` reference.

    Raises `PnlHistorySourceUnavailable` on a self-check failure,
    connection error, or any other exception building/using the
    cross-database path -- callers must map this to an explicit
    "unavailable" response, never a silent empty-table fallback."""
    global _pnl_ro_self_check_done

    if not _pnl_history_cross_db_enabled():
        return None

    try:
        factory = _build_pnl_history_ro_sessionmaker()
        if not _pnl_ro_self_check_done:
            await _pnl_ro_self_check(factory)
            _pnl_ro_self_check_done = True
        return factory
    except PnlHistorySourceUnavailable:
        raise
    except Exception as e:
        logger.error("[PNL-HISTORY-RO] cross-database session unavailable: %s", e)
        raise PnlHistorySourceUnavailable(
            f"prod broker_pnl_history source unavailable: {e}"
        ) from e


class Base(DeclarativeBase):
    pass


from backend.api.database_migrations_agents import (  # noqa: F401 — re-exported facade names
    _migrate_agents_cli_source,
    _migrate_agents_group_name,
    _migrate_agents_given,
    _migrate_agents_preamble,
    _migrate_agents_preamble_alert_cooldown,
    _migrate_agents_has_explicit_alert,
    _migrate_agents_seed_spec_hash,
    _migrate_agents_priority,
    _migrate_agents_run_priority,
    _migrate_agents_require_release,
    _migrate_agents_events_operator_edited,
    _migrate_agents_strip_notify_from_actions,
    _migrate_agents_owner_user_id,
)
from backend.api.database_display_order import build_display_order_update
from backend.api.database_migrations_unique import _migrate_unique_indexes
from backend.api.database_migrations import (  # noqa: F401 — re-exported facade names
    _migrate_rename_kite_console_pnl_sync_to_broker_pnl_history,
    _migrate_algo_orders_base,
    _migrate_fo_entry_baselines_columns,
    _migrate_agent_events_rename,
    _migrate_market_report_generated_by,
    _migrate_agent_events_mode,
    _migrate_agents_columns,
    _migrate_users_columns,
    _migrate_audit_and_request,
    _migrate_slice_g,
    _migrate_slice_l,
    _migrate_slice_m,
    _migrate_grammar_source_and_schema_version,
    _migrate_log_events,
    _migrate_order_hold,
    _migrate_watchlist_global,
    _migrate_slice_q,
    _migrate_slice_s6_watchlist_fk,
    _migrate_slice_r6_indexes,
    _migrate_slice_t,
    _migrate_s7_trgm_index,
    _migrate_persistence_tables,
    _migrate_audit_stability_indexes,
    _migrate_code_metrics_perf_snapshots,
    _migrate_daily_book_previous_close,
    _migrate_daily_book_backfill_previous_close,
    _migrate_daily_book_previous_close_backup,
    _migrate_daily_book_rename_prev_close,
    _migrate_algo_orders_chase_timing,
    _migrate_algo_orders_intent,
    _migrate_exchange_schedule_table,
    _migrate_market_special_sessions_source,
    _migrate_kite_console_pnl_sync_columns,
    _migrate_kite_console_pnl_sync_broker,
    _migrate_drop_position_pairs_table,
    _migrate_drop_order_templates_and_bracket_columns,
    _migrate_algo_orders_gtt_order_id,
    _migrate_algo_orders_superseded_ids,
    _migrate_app_messages_table,
    _migrate_algo_orders_sprint1a_columns,
    _migrate_algo_orders_mcp_request_id,
    _migrate_mode_session_linkage_columns,
    _migrate_mode_sessions_start_params,
    _migrate_mode_sessions_summary,
)
from backend.api.database_migrations_trade_fills import (
    _migrate_trade_fills_exchange_order_id, _migrate_daily_book_prev_close_source,
)


async def _migrate_create_tables(conn) -> None:
    """Create all branch-local tables via metadata.create_all (idempotent)."""
    from backend.api.models import (  # noqa: F401 — ensure model registered
        User, Agent, AgentEvent, AlgoOrderEvent, MarketReport, MarketOutlook,
        NewsHeadline, GrammarToken, Setting, DailyBook, Watchlist, WatchlistItem, VisitorLog,
        CodeMetricsSnapshot, MarketLifecycleEvent, MarketHoliday,
        MarketSpecialSession, BrokerAccount, PerfSnapshot, AppMessage,
        ExchangeSchedule, TickerCalendarVerdict, BrokerPnlHistory, FoEntryBaseline, ModeSession,
    )
    from backend.api.models_trade_fills import TradeFill  # noqa: F401
    from backend.api.models_price_snapshot import PriceSnapshot  # noqa: F401
    from backend.api.models_market_cycle import MarketCycleRun, upgrade_run_table  # noqa: F401
    from backend.api.models_market_history import MarketReportHistory, MarketOutlookHistory  # noqa: F401
    from sqlalchemy import text
    _branch_local_tables = [
        t for t in Base.metadata.sorted_tables
        if t.name != BrokerAccount.__tablename__
    ]
    await conn.run_sync(
        lambda sync_conn: Base.metadata.create_all(
            sync_conn, tables=_branch_local_tables, checkfirst=True,
        )
    )
    await upgrade_run_table(conn)


# Sprint 1a — CREATE INDEX CONCURRENTLY statements for the three new
# algo_orders columns. Index names deliberately match the names
# SQLAlchemy's default `index=True` naming convention produces
# (`ix_<table>_<column>`) for the equivalent mapped_column declarations in
# models.py, so a brand-new DB's `create_all()` (which DOES build these
# indexes transactionally, since the table has zero rows at creation time)
# and this idempotent CONCURRENTLY statement never race to create two
# differently-named indexes for the same column.
_SPRINT1A_CONCURRENT_INDEX_STATEMENTS: tuple[str, ...] = (
    "CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_algo_orders_source "
    "ON algo_orders (source)",
    "CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_algo_orders_chase_session_id "
    "ON algo_orders (chase_session_id)",
    "CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_algo_orders_oco_pair_id "
    "ON algo_orders (oco_pair_id)",
)


async def _migrate_algo_orders_sprint1a_indexes_concurrent() -> None:
    """Create the Sprint 1a indexes via `CREATE INDEX CONCURRENTLY`.

    MUST be called AFTER init_db's `engine.begin()` block has exited (so
    the columns from `_migrate_algo_orders_sprint1a_columns` already exist)
    and MUST NOT be called with that block's `conn` — `CREATE INDEX
    CONCURRENTLY` cannot run inside any transaction at all. Each statement
    runs on its own connection opened via `engine.connect()` with
    `isolation_level="AUTOCOMMIT"` (no implicit transaction is ever opened
    on it), and is wrapped in its own try/except: a single index failure
    (e.g. a stale `INVALID` index left by a previously-interrupted
    CONCURRENTLY build, or a lock-wait timeout) logs and continues rather
    than raising — `init_db()` must never fail to boot the whole API over
    a non-critical index.
    """
    from sqlalchemy import text
    for stmt in _SPRINT1A_CONCURRENT_INDEX_STATEMENTS:
        try:
            async with engine.connect() as conn:
                await conn.execution_options(isolation_level="AUTOCOMMIT")
                await conn.execute(text(stmt))
        except Exception as e:
            logger.error(
                f"Database: Sprint 1a CONCURRENTLY index step failed "
                f"({stmt[:70]}...): {e}"
            )


async def _limit_migration(conn, lock_timeout: "str | None") -> None:
    """Deploy step only: cap the lock wait and how long the locks are held."""
    if lock_timeout:
        from sqlalchemy import text
        await conn.execute(text("SELECT set_config('lock_timeout', :l, true), "
                                "set_config('transaction_timeout', '30s', true)"), {"l": lock_timeout})


async def migrate_schema(lock_timeout: "str | None" = None) -> None:
    """Tables, columns and indexes only, idempotent, no seeds. `init_db()` runs it
    at boot; `scripts/migrate_schema.py` runs it before a deploy restarts the
    connection service (#219), passing `lock_timeout` as the old API is still live.
    `broker_accounts` is created on the shared engine, not the branch-local one.
    """
    async with engine.begin() as conn:
        await _limit_migration(conn, lock_timeout)
        # MUST run BEFORE `_migrate_create_tables()` — see this
        # function's own docstring for why (create_all would otherwise
        # create a brand-new empty `broker_pnl_history` table while the
        # real historical data sits orphaned under the old name).
        await _migrate_rename_kite_console_pnl_sync_to_broker_pnl_history(conn)
        await _migrate_create_tables(conn)
        await _migrate_algo_orders_base(conn)
        await _migrate_fo_entry_baselines_columns(conn)
        await _migrate_trade_fills_exchange_order_id(conn)
        await _migrate_daily_book_prev_close_source(conn)
        await _migrate_agent_events_rename(conn)
        await _migrate_agent_events_mode(conn)
        await _migrate_market_report_generated_by(conn)
        await _migrate_agents_columns(conn)
        await _migrate_users_columns(conn)
        await _migrate_audit_and_request(conn)
        await _migrate_slice_g(conn)
        await _migrate_slice_l(conn)
        await _migrate_slice_m(conn)
        await _migrate_watchlist_global(conn)
        await _migrate_order_hold(conn)
        await _migrate_log_events(conn)
        await _migrate_grammar_source_and_schema_version(conn)
        await _migrate_slice_q(conn)
        await _migrate_slice_s6_watchlist_fk(conn)
        await _migrate_slice_r6_indexes(conn)
        await _migrate_slice_t(conn)
        await _migrate_s7_trgm_index(conn)
        await _migrate_persistence_tables(conn)
        await _migrate_audit_stability_indexes(conn)
        await _migrate_unique_indexes(conn)
        await _migrate_code_metrics_perf_snapshots(conn)
        await _migrate_daily_book_previous_close(conn)
        await _migrate_daily_book_previous_close_backup(conn)
        await _migrate_daily_book_rename_prev_close(conn)
        await _migrate_daily_book_backfill_previous_close(conn)
        await _migrate_algo_orders_chase_timing(conn)
        await _migrate_algo_orders_intent(conn)
        await _migrate_algo_orders_gtt_order_id(conn)
        await _migrate_algo_orders_superseded_ids(conn)
        await _migrate_exchange_schedule_table(conn)
        await _migrate_app_messages_table(conn)
        await _migrate_algo_orders_sprint1a_columns(conn)
        await _migrate_algo_orders_mcp_request_id(conn)
        await _migrate_mode_session_linkage_columns(conn)
        await _migrate_mode_sessions_start_params(conn)
        await _migrate_mode_sessions_summary(conn)
        await _migrate_agents_cli_source(conn)
        await _migrate_agents_group_name(conn)
        await _migrate_agents_given(conn)
        await _migrate_agents_preamble(conn)
        await _migrate_agents_preamble_alert_cooldown(conn)
        await _migrate_agents_has_explicit_alert(conn)
        await _migrate_agents_seed_spec_hash(conn)
        await _migrate_agents_priority(conn)
        await _migrate_agents_run_priority(conn)
        await _migrate_agents_require_release(conn)
        await _migrate_agents_events_operator_edited(conn)
        await _migrate_agents_strip_notify_from_actions(conn)
        await _migrate_drop_position_pairs_table(conn)
        await _migrate_market_special_sessions_source(conn)
        await _migrate_kite_console_pnl_sync_columns(conn)
        await _migrate_kite_console_pnl_sync_broker(conn)
        await _migrate_agents_owner_user_id(conn)
        # MUST run LAST in this transaction — drops order_templates and
        # the 6 AlgoOrder/Agent columns that pointed at it. See the
        # function's own docstring for the full rationale and ordering.
        await _migrate_drop_order_templates_and_bracket_columns(conn)
    logger.info("Database: tables verified")

    # Sprint 1a — CONCURRENTLY index creation. MUST run after the
    # `engine.begin()` block above has exited (columns must already exist,
    # and CONCURRENTLY itself cannot run inside any transaction). Never
    # raises — see the function's own docstring.
    await _migrate_algo_orders_sprint1a_indexes_concurrent()

    # broker_accounts schema lives on the SHARED engine (ramboq DB) — always
    # points at prod's broker_accounts regardless of deploy_branch. Run
    # create_table + idempotent ALTERs here so both dev and prod agree on
    # the schema; on prod this is a no-op (columns already exist), on dev
    # it never touches the branch-local DB (which no longer has the table).
    await _ensure_shared_broker_schema(lock_timeout)


async def init_db() -> None:
    """Boot hook: schema first, then the seeds (all idempotent). Takes no
    parameters: Litestar would pass the app as the first one."""
    await migrate_schema()

    # Seed grammar tokens (condition / notify / action catalog) BEFORE agents
    # so any agent referencing a token can validate against the catalog.
    from backend.api.algo.grammar import seed_grammar_tokens
    await seed_grammar_tokens()

    # Load the grammar dispatch table — resolves every is_active token's
    # resolver path into an importable callable. Called again whenever the
    # admin edits a token (future UI endpoint).
    from backend.api.algo.grammar_registry import REGISTRY
    await REGISTRY.reload()

    # Seed agent templates (reusable notify/condition sub-trees). Has
    # to land BEFORE seed_agents so any builtin agent referencing a
    # template via $ref can resolve it on first dispatch.
    from backend.api.algo.template_registry import seed_agent_templates
    await seed_agent_templates()

    # Seed built-in agents
    from backend.api.algo.agent_engine import seed_agents
    await seed_agents()

    # Part 3 (Phase A) of the order/place_order unification (2026-10) —
    # one-time, idempotent backfill rewriting every stored `Agent.actions`
    # JSON entry's `"type": "place_order"` to `"type": "order"`. Runs
    # AFTER seed_agents() so any row freshly inserted/re-synced this boot
    # is covered by the same scan. Safe to call on every boot — a second
    # run finds nothing left to rewrite.
    from backend.api.algo.agent_engine import migrate_order_action_type_rename
    await migrate_order_action_type_rename()

    # Sprint D2 (Agent/Bracket/Template unification phase) — one-time,
    # self-contained backfill-then-DROP of the legacy agent_fragments
    # table. Runs AFTER seed_agents() so the migration's own slug-
    # collision check sees every built-in cycle/event agent's slug
    # already in place, and AFTER seed_agent_templates() above (which now
    # writes system Agent(kind='template') rows directly) so a system
    # Template's slug is already occupied before this reads the old
    # table's rows. No-ops immediately once the table is gone.
    from backend.api.algo.template_registry import migrate_and_retire_agent_fragments
    await migrate_and_retire_agent_fragments()

    # Rebuild the $ref cache in case this boot just backfilled new rows.
    from backend.api.algo.template_registry import REGISTRY as _tmpl_registry_boot
    await _tmpl_registry_boot.reload()

    # Seed DB-backed settings (populates `settings` table from
    # backend/shared/helpers/settings.py seed list; preserves operator
    # overrides on subsequent boots).
    from backend.shared.helpers.settings import seed_settings
    await seed_settings()

    # `templates_seed.seed_templates()` (system OrderTemplate rows —
    # Default Bull / Default Bear / Default Short Vol / None) and Sprint
    # E's OrderTemplate -> Agent(kind='bracket') mirror sync
    # (`bracket_registry.migrate_order_templates_to_bracket_agents()`)
    # are both removed (Bracket/Template-GTT removal, T3.1/T3.6, 2026-11)
    # along with `templates_seed.py` and `bracket_registry.py` themselves.
    # The `order_templates` table itself (and the AlgoOrder/Agent columns
    # that pointed at it) is dropped in the same T3.6 sub-sprint, via a
    # dedicated idempotent migration inside this file's own
    # `engine.begin()` block above. Any pre-existing `kind='bracket'`
    # Agent row is left in place (it is not deleted by this removal) but
    # is no longer kept in sync with anything, since there is nothing
    # left to sync from.

    # Seed the single shared 'Pinned' watchlist + migrate any per-user
    # Pinned/Default rows into it. Idempotent.
    from backend.api.routes.watchlist import seed_global_pinned
    await seed_global_pinned()

    # Seed illustrative special-session rows (idempotent — skips if already
    # present). Operator replaces/adds rows via DB when the exchange
    # publishes its actual Muhurat schedule.
    await seed_special_sessions()

    # Pre-warm the in-process special-sessions cache (2026-10-20 fix) —
    # we're on the main loop right here, so this is a direct `await`
    # with no `run_on_main_loop` hop. Without this, the first sync
    # caller of `fetch_special_sessions()` from an async context already
    # running on the main loop (ticket placement, basket, template
    # attach, chase) would hit the self-deadlock guard and the cache
    # would start the day poisoned to "no special session." See
    # `backend/brokers/broker_apis.py:fetch_special_sessions` docstring.
    from backend.brokers.broker_apis import warm_special_sessions_cache
    await warm_special_sessions_cache()

    # Warm the alert-recipient cache from the users table so the very
    # first alert after a restart already routes to the right addresses.
    from backend.shared.helpers.alert_utils import refresh_alert_recipients
    await refresh_alert_recipients()

    # Warm the manual-sentinel agent id cache (2026-10 audit fix) — lets
    # `resolve_origin()` (a sync, no-I/O function used deep inside the
    # alert renderer hot-path) recognise the "manual" sentinel Agent row
    # by id alone, for callers that only have a bare `agent_id` with no
    # resolved name (e.g. order-failure alerts).
    from backend.shared.helpers.alert_utils import warm_manual_agent_id_cache
    await warm_manual_agent_id_cache()


async def seed_special_sessions() -> None:
    """Insert illustrative special-session rows at boot (idempotent).

    These are example rows that demonstrate the override mechanism.  The
    operator should replace / extend them before the relevant dates arrive
    (NSE/MCX publish Muhurat timings ~2 weeks in advance).

    Primary key is ``(exchange, date, start_time)`` so the SELECT-before-
    INSERT guard is exact and concurrent boots cannot duplicate rows.

    2026-11-01 correction: the values below were originally seeded in
    July 2026 as a placeholder guess (date=2026-11-01, 18:00-19:00),
    months before NSE/MCX actually published their real 2026 Muhurat
    circulars. Those real circulars (both issued 2026-10-19 —
    NSE/CMTR/76941, NSE/FAOP/76940, and MCX/TRD/590/2026) say the real
    session is on Sunday 2026-11-08, not 2026-11-01, and runs ~14:20-
    15:40 (NSE: continuous trading opens 14:20, F&O normal market to
    15:40, CM closing auction ends 15:15) / ~14:20-15:30 (MCX, per a
    secondary source citing the same circular — not independently
    verified against the primary MCX PDF). The wrong placeholder was
    live in prod for ~4 months and fired a real (confusing but
    code-correct) "market open" alert on the wrong Sunday before this
    was caught and fixed. Confirmed via live restart test that this
    function has NO live NSE/MCX fetch of any kind — it is pure
    hardcoded Python, re-inserted byte-for-byte on every boot if the
    row is missing. Correcting this value does NOT retroactively fix
    an already-seeded wrong row in an existing database — that needs a
    one-time manual DELETE (already done on prod 2026-11-01) before the
    corrected row can seed in.
    """
    from datetime import date as _date, time as _time
    from sqlalchemy import select
    from backend.api.models import MarketSpecialSession

    _SEED_ROWS: list[dict] = [
        # NSE Diwali Muhurat 2026 — operator updates annually.
        {
            "exchange":   "NSE",
            "date":       _date(2026, 11, 8),
            "start_time": _time(14, 20),
            "end_time":   _time(15, 40),
            "reason":     "Diwali Muhurat 2026",
        },
        # MCX Diwali Muhurat 2026 — same date, slightly different close.
        {
            "exchange":   "MCX",
            "date":       _date(2026, 11, 8),
            "start_time": _time(14, 20),
            "end_time":   _time(15, 30),
            "reason":     "Diwali Muhurat 2026 (MCX)",
        },
    ]

    async with async_session() as session:
        for row in _SEED_ROWS:
            exists_q = await session.execute(
                select(MarketSpecialSession).where(
                    MarketSpecialSession.exchange   == row["exchange"],
                    MarketSpecialSession.date       == row["date"],
                    MarketSpecialSession.start_time == row["start_time"],
                )
            )
            if exists_q.first() is None:
                session.add(MarketSpecialSession(**row))
        await session.commit()
    logger.info("seed_special_sessions: seed check complete")


def _display_order_for_account(acct: str, broker_id: str, kite_n: int, groww_n: int) -> int:
    """Return the canonical display_order for an account."""
    bid = (broker_id or "").lower()
    pinned = config.get("broker_account_display_order") or {}
    if acct in pinned:
        return int(pinned[acct])
    if "kite" in bid or "zerodha" in bid:
        return kite_n * 10
    if "groww" in bid:
        return 200 + (groww_n - 1) * 10
    return 500


async def _seed_circuit_breaker_accounts() -> None:
    """One-shot migration: set circuit_breaker_enabled=TRUE for the accounts
    listed in backend_config.yaml `circuit_breaker_seed_accounts`."""
    from sqlalchemy import text
    async with _shared_engine.begin() as conn:
        for acct in config.get("circuit_breaker_seed_accounts") or []:
            already_enabled = await conn.scalar(
                text("SELECT circuit_breaker_enabled FROM broker_accounts "
                     "WHERE account = :a LIMIT 1"), {"a": acct})
            if already_enabled is False:
                await conn.execute(
                    text("UPDATE broker_accounts SET circuit_breaker_enabled = TRUE "
                         "WHERE account = :a"), {"a": acct})
                logger.info("_ensure_shared_broker_schema: circuit_breaker_enabled seeded")


def _build_display_order_map(rows: list) -> list[tuple[str, int]]:
    """Build (account, display_order) pairs for a list of (account, broker_id) rows."""
    kite_n = groww_n = 0
    order_map: list[tuple[str, int]] = []
    for acct, broker_id in rows:
        bid = (broker_id or "").lower()
        if "kite" in bid or "zerodha" in bid:
            kite_n += 1
        elif "groww" in bid:
            groww_n += 1
        order = _display_order_for_account(acct, broker_id, kite_n, groww_n)
        order_map.append((acct, order))
    return order_map


async def _seed_display_order() -> None:
    """One-shot migration: assign canonical display_order to all broker accounts."""
    from sqlalchemy import text
    async with _shared_engine.begin() as conn:
        do_already = await conn.scalar(
            text("SELECT 1 FROM broker_accounts WHERE display_order != 500 LIMIT 1")
        )
        if do_already:
            return
        rows = (await conn.execute(
            text("SELECT account, broker_id FROM broker_accounts ORDER BY account")
        )).fetchall()
        order_map = _build_display_order_map(rows)
        if order_map:
            stmt, params = build_display_order_update(order_map)
            await conn.execute(stmt, params)
        logger.info(
            "_ensure_shared_broker_schema: display_order seeded for %d accounts",
            len(rows),
        )


async def _migrate_broker_accounts_country(conn) -> None:
    """Additive, idempotent migration — `broker_accounts.country`
    (ISO-2, default 'IN'; country/currency backlog Sprint 3). Postgres
    applies the DEFAULT to every pre-existing row at ADD COLUMN time, so
    existing accounts read 'IN'; the UPDATE is belt-and-suspenders for a
    column that somehow landed nullable."""
    from sqlalchemy import text
    await conn.execute(text("SET LOCAL lock_timeout = '5s'"))
    await conn.execute(text(
        "ALTER TABLE broker_accounts ADD COLUMN IF NOT EXISTS "
        "country VARCHAR(2) NOT NULL DEFAULT 'IN'"
    ))
    await conn.execute(text(
        "UPDATE broker_accounts SET country = 'IN' WHERE country IS NULL"
    ))


async def _ensure_shared_broker_schema(lock_timeout: "str | None" = None) -> None:
    """Create + migrate broker_accounts on the shared engine (ramboq DB).
    Idempotent. The dev branch-local DB has no such table (dropped Jul 2026).
    """
    from sqlalchemy import text
    from backend.api.models import BrokerAccount  # noqa: F401
    async with _shared_engine.begin() as conn:
        await _limit_migration(conn, lock_timeout)
        await conn.run_sync(
            lambda sync_conn: Base.metadata.create_all(
                sync_conn,
                tables=[BrokerAccount.__table__],
                checkfirst=True,
            )
        )
        for stmt in (
            "ALTER TABLE broker_accounts ADD COLUMN IF NOT EXISTS client_id VARCHAR(64)",
            "ALTER TABLE broker_accounts ADD COLUMN IF NOT EXISTS access_token_enc TEXT",
            "ALTER TABLE broker_accounts ADD COLUMN IF NOT EXISTS priority INTEGER "
            "NOT NULL DEFAULT 100",
            "ALTER TABLE broker_accounts ADD COLUMN IF NOT EXISTS extra_config JSONB "
            "NOT NULL DEFAULT '{}'::jsonb",
            "ALTER TABLE broker_accounts ADD COLUMN IF NOT EXISTS "
            "historical_data_enabled BOOLEAN NOT NULL DEFAULT TRUE",
            "ALTER TABLE broker_accounts ADD COLUMN IF NOT EXISTS "
            "poll_priority VARCHAR(8) NOT NULL DEFAULT 'hot'",
            "ALTER TABLE broker_accounts ADD COLUMN IF NOT EXISTS "
            "auto_downgrade_enabled BOOLEAN NOT NULL DEFAULT FALSE",
            "ALTER TABLE broker_accounts ADD COLUMN IF NOT EXISTS "
            "auto_downgraded_at TIMESTAMPTZ",
            "ALTER TABLE broker_accounts ADD COLUMN IF NOT EXISTS "
            "auto_downgrade_reason TEXT",
            "ALTER TABLE broker_accounts ADD COLUMN IF NOT EXISTS "
            "circuit_breaker_enabled BOOLEAN NOT NULL DEFAULT FALSE",
            "ALTER TABLE broker_accounts ADD COLUMN IF NOT EXISTS "
            "display_order INTEGER NOT NULL DEFAULT 500",
        ):
            await conn.execute(text(stmt))
        await _migrate_broker_accounts_country(conn)

    # broker_connection_events lives in the shared DB (ramboq) — same as broker_accounts
    try:
        from backend.api.persistence.migrations import create_broker_connection_events_table
        async with _shared_engine.begin() as _bce_conn:
            await create_broker_connection_events_table(_bce_conn)
    except Exception as _bce_err:
        logger.warning("shared schema: broker_connection_events migration skipped — %s", _bce_err)

    # broker_issue_daily — nightly rollup of broker_connection_events
    try:
        from backend.api.persistence.migrations import create_broker_issue_daily_table
        async with _shared_engine.begin() as _bid_conn:
            await create_broker_issue_daily_table(_bid_conn)
    except Exception as _bid_err:
        logger.warning("shared schema: broker_issue_daily migration skipped — %s", _bid_err)

    await _seed_circuit_breaker_accounts()
    await _seed_display_order()
    logger.info("Shared broker schema verified on ramboq")


async def get_session() -> AsyncSession:
    """Yield an async session (for use in route handlers)."""
    async with async_session() as session:
        yield session
