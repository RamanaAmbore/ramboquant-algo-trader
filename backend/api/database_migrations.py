"""Schema migrations split out of `database.py` (no behaviour change).

Every `_migrate_*` coroutine here takes the open `conn` of `init_db()`'s
`engine.begin()` block. `_migrate_create_tables` (needs `Base`) and
`_migrate_algo_orders_sprint1a_indexes_concurrent` (needs `engine`) stay in
`database.py`, which re-exports every name defined here.
"""
from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger("backend.api.database")


async def _migrate_rename_kite_console_pnl_sync_to_broker_pnl_history(conn) -> None:
    """Renames `kite_console_pnl_sync` -> `broker_pnl_history` IN PLACE
    (2026-11-28), preserving every existing row (prod carries real Kite
    Console P&L/tradebook/ledger history — this is a live-data table
    rename, never a drop-and-recreate).

    MUST run BEFORE `_migrate_create_tables()`'s `Base.metadata.
    create_all()`, and therefore is called first, standalone, before
    `init_db()`'s normal `_migrate_create_tables(conn)` call — not added
    to the ordered list further down this file. The model's
    `__tablename__` is now `broker_pnl_history`. If `create_all` ran
    first, it would see no table named `broker_pnl_history` yet and
    CREATE A BRAND NEW EMPTY ONE under that name, while every historical
    row sat orphaned forever under the old name — `create_all`'s own
    `checkfirst=True` only skips a table it already finds BY NAME; it
    never renames or merges an existing table with different content.

    Four states, explicitly:
      - old table only            -> rename it (the normal/expected case
                                      on an already-deployed prod/dev DB).
      - new table only            -> no-op (already renamed on a prior
                                      boot, or a genuinely fresh DB where
                                      `create_all` will create it next).
      - neither exists            -> no-op (fresh DB; `create_all` creates
                                      `broker_pnl_history` next).
      - BOTH exist                -> logs CRITICAL and touches NOTHING.
                                      This should never happen in normal
                                      operation; a human must resolve it.
                                      Silently dropping/merging either
                                      table here would risk destroying
                                      real P&L/tradebook/ledger history.

    Index/constraint renames (`ALTER INDEX ... RENAME TO` /
    `ALTER TABLE ... RENAME CONSTRAINT ... TO ...`) run AFTER the table
    rename succeeds, each inside its OWN SAVEPOINT (`conn.begin_nested()`)
    — cosmetic-only (the one UPSERT in this table, `ingest_rows()`'s
    `on_conflict_do_update`, matches by `index_elements=[...]` column
    list, not by constraint name, so a stale index/constraint name can
    never break that upsert), so a failure here is rolled back to its
    own savepoint and does not abort the table rename itself (already
    committed to the surrounding transaction's work so far) or any
    later migration in `init_db()`'s same `engine.begin()` transaction.

    A bare try/except around a statement with NO savepoint would NOT be
    enough here — Postgres marks the WHOLE enclosing transaction
    "aborted" the instant any one statement fails, and catching the
    Python exception does not clear that server-side state. Every
    subsequent statement in THIS function's loop, and every later
    migration function called from the same `engine.begin()` block in
    `init_db()`, would then also fail with "current transaction is
    aborted", crashing startup on every restart. A SAVEPOINT scopes the
    abort to just that one nested block; `ROLLBACK TO SAVEPOINT` (what
    `begin_nested()`'s own `__aexit__` issues on an exception) clears it
    and lets the OUTER transaction continue normally.

    `_migrate_kite_console_pnl_sync_columns`/`_migrate_kite_console_pnl_sync_broker`
    (further down this file) run AFTER `_migrate_create_tables` in
    `init_db()`'s normal ordered list, i.e. AFTER this function has
    already renamed the table — their own `ALTER TABLE` targets were
    updated to `broker_pnl_history` in the same change that added this
    function, so they are not stale."""
    from sqlalchemy import text

    old_name, new_name = "kite_console_pnl_sync", "broker_pnl_history"

    async def _table_exists(name: str) -> bool:
        result = await conn.execute(text(
            "SELECT EXISTS (SELECT 1 FROM information_schema.tables "
            "WHERE table_schema = current_schema() AND table_name = :t)"
        ), {"t": name})
        return bool(result.scalar())

    old_exists = await _table_exists(old_name)
    new_exists = await _table_exists(new_name)

    if old_exists and new_exists:
        logger.critical(
            "[MIGRATION] both %s and %s exist — refusing to rename or "
            "merge them automatically. This table holds real broker "
            "P&L/tradebook/ledger history; a human must reconcile these "
            "two tables manually before this migration can proceed.",
            old_name, new_name,
        )
        return
    if not old_exists:
        # Either already renamed on a prior boot, or a genuinely fresh
        # DB where create_all() will create `new_name` next. Nothing to do.
        return

    # old_exists and not new_exists -> the normal, expected rename.
    await conn.execute(text("SET LOCAL lock_timeout = '5s'"))
    await conn.execute(text(f"ALTER TABLE {old_name} RENAME TO {new_name}"))
    logger.info("[MIGRATION] renamed %s -> %s", old_name, new_name)

    for stmt in (
        f"ALTER TABLE {new_name} RENAME CONSTRAINT "
        "uq_kite_console_pnl_sync_account_type_key "
        "TO uq_broker_pnl_history_account_type_key",
        "ALTER INDEX IF EXISTS ix_kite_console_pnl_sync_account_segment "
        "RENAME TO ix_broker_pnl_history_account_segment",
        "ALTER INDEX IF EXISTS ix_kite_console_pnl_sync_symbol "
        "RENAME TO ix_broker_pnl_history_symbol",
        "ALTER INDEX IF EXISTS ix_kite_console_pnl_sync_expiry "
        "RENAME TO ix_broker_pnl_history_expiry",
        "ALTER INDEX IF EXISTS ix_kite_console_pnl_sync_root "
        "RENAME TO ix_broker_pnl_history_root",
        "ALTER INDEX IF EXISTS ix_kite_console_pnl_sync_broker "
        "RENAME TO ix_broker_pnl_history_broker",
    ):
        try:
            async with conn.begin_nested():
                await conn.execute(text(stmt))
        except Exception as e:
            # `begin_nested()`'s own __aexit__ already issued
            # `ROLLBACK TO SAVEPOINT` on this exception, so the outer
            # transaction (the table rename above, and every later
            # migration in init_db()'s same engine.begin() block) is
            # NOT left in Postgres's "aborted" state — only this one
            # cosmetic statement is undone.
            logger.warning(
                "[MIGRATION] cosmetic index/constraint rename skipped "
                "(table rename itself already succeeded): %s — %s",
                stmt, e,
            )


# #211 — one-time marking of orders that predate the booked counter, so no
# already-booked fill is booked again. Only NULL rows, so re-running is a no-op.
# Lots missed before the counter existed are not rebuilt.
LEDGER_BOOKED_BACKFILL_SQL = (
    "UPDATE algo_orders SET "
    "ledger_booked_qty = CASE WHEN status = 'FILLED' THEN quantity "
    "WHEN status IN ('CANCELLED','UNFILLED','REJECTED') THEN filled_quantity ELSE 0 END, "
    "ledger_booked_value = COALESCE(fill_price, 0) * CASE WHEN status = 'FILLED' THEN quantity "
    "WHEN status IN ('CANCELLED','UNFILLED','REJECTED') THEN filled_quantity ELSE 0 END "
    "WHERE ledger_booked_qty IS NULL"
)


async def _migrate_algo_orders_base(conn) -> None:
    """Idempotent column + index additions for algo_orders (base slice)."""
    from sqlalchemy import text
    # #211 — bound every lock wait for the rest of the startup transaction (the
    # ALTERs take an exclusive lock on algo_orders). A timeout rolls it all back
    # and fails startup, so no half-migrated schema is served.
    await conn.execute(text("SET LOCAL lock_timeout = '15s'"))
    await conn.execute(text(
        "ALTER TABLE algo_orders ADD COLUMN IF NOT EXISTS mode VARCHAR(8) "
        "NOT NULL DEFAULT 'live'"
    ))
    await conn.execute(text(
        "UPDATE algo_orders SET mode = 'sim' WHERE mode = 'test'"
    ))
    await conn.execute(text(
        "ALTER TABLE algo_orders ADD COLUMN IF NOT EXISTS agent_id INTEGER "
        "REFERENCES agents(id)"
    ))
    await conn.execute(text(
        "ALTER TABLE algo_orders ADD COLUMN IF NOT EXISTS strategy_id INTEGER "
        "REFERENCES strategies(id) ON DELETE SET NULL"
    ))
    for stmt in (
        "CREATE INDEX IF NOT EXISTS ix_algo_orders_agent_id ON algo_orders (agent_id)",
        "CREATE INDEX IF NOT EXISTS ix_algo_orders_mode ON algo_orders (mode)",
        "CREATE INDEX IF NOT EXISTS ix_algo_orders_status ON algo_orders (status)",
        "CREATE INDEX IF NOT EXISTS ix_algo_orders_created_at ON algo_orders (created_at)",
        "CREATE INDEX IF NOT EXISTS ix_algo_orders_broker_order_id ON algo_orders (broker_order_id)",
        "CREATE INDEX IF NOT EXISTS ix_algo_orders_strategy_id ON algo_orders (strategy_id)",
        "CREATE INDEX IF NOT EXISTS ix_algo_order_events_order_id ON algo_order_events (order_id)",
        "CREATE INDEX IF NOT EXISTS ix_agent_events_agent_id ON agent_events (agent_id)",
        "CREATE INDEX IF NOT EXISTS ix_agent_events_timestamp ON agent_events (timestamp)",
        "CREATE INDEX IF NOT EXISTS ix_daily_book_date ON daily_book (date)",
        "CREATE INDEX IF NOT EXISTS ix_daily_book_date_account ON daily_book (date, account)",
        "CREATE INDEX IF NOT EXISTS ix_daily_book_date_segment ON daily_book (date, segment)",
    ):
        await conn.execute(text(stmt))


async def _migrate_fo_entry_baselines_columns(conn) -> None:
    """Idempotent: `trade_id` / `reconcile_key` (entry_baseline_reconcile, 2026-12) and a
    nullable `algo_order_id` on fo_entry_baselines. `create_all` never alters an existing
    table, so a DB created before those columns (dev, 2026-12-16) failed every
    `fetch_entry_baseline_rows` with UndefinedColumn and every opened-today model P&L
    degraded to a gap. Prod already has them; `IF NOT EXISTS` makes this a no-op there."""
    from sqlalchemy import text
    await conn.execute(text(
        "ALTER TABLE fo_entry_baselines ADD COLUMN IF NOT EXISTS trade_id VARCHAR(64)"
    ))
    await conn.execute(text(
        "ALTER TABLE fo_entry_baselines ADD COLUMN IF NOT EXISTS reconcile_key VARCHAR(160)"
    ))
    await conn.execute(text(
        "ALTER TABLE fo_entry_baselines ALTER COLUMN algo_order_id DROP NOT NULL"
    ))
    await conn.execute(text(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_fo_entry_baselines_reconcile_key "
        "ON fo_entry_baselines (reconcile_key)"
    ))


async def _migrate_agent_events_rename(conn) -> None:
    """One-shot rename of agent_events.test_mode → sim_mode (idempotent)."""
    from sqlalchemy import text
    await conn.execute(text(
        "ALTER TABLE agent_events ADD COLUMN IF NOT EXISTS sim_mode BOOLEAN "
        "NOT NULL DEFAULT FALSE"
    ))
    await conn.execute(text("""
        DO $$
        BEGIN
          IF EXISTS (SELECT 1 FROM information_schema.columns
                     WHERE table_name='agent_events' AND column_name='test_mode') THEN
            UPDATE agent_events SET sim_mode = test_mode WHERE sim_mode = FALSE AND test_mode = TRUE;
            ALTER TABLE agent_events DROP COLUMN test_mode;
          END IF;
        END$$;
    """))


async def _migrate_market_report_generated_by(conn) -> None:
    """Additive nullable `market_report.generated_by` ('ai' | 'digest').
    Idempotent (`ADD COLUMN IF NOT EXISTS`). Existing rows stay NULL
    (= legacy / AI); no backfill."""
    from sqlalchemy import text
    await conn.execute(text(
        "ALTER TABLE market_report ADD COLUMN IF NOT EXISTS generated_by VARCHAR(16)"
    ))


async def _migrate_agent_events_mode(conn) -> None:
    """One-shot add of agent_events.mode + sim-row backfill (Sprint 18, D5).

    Idempotent on both halves:
      - `ADD COLUMN IF NOT EXISTS` makes the column-add a no-op on a
        second run.
      - The backfill UPDATE only ever touches rows where `mode IS NULL`
        (and `sim_mode` is true), so once every sim row has been
        backfilled a second run matches zero rows.

    A pre-existing `sim_mode=False` row is deliberately LEFT
    `mode=NULL` here, never backfilled to 'live' — `AgentEvent.mode`'s
    own column comment (backend/api/models.py) and
    `events._log_event()`'s docstring both document why NULL safely
    coalesces to 'live' on every read path, and why a pre-Sprint-18
    REPLAY-fired row (also written `sim_mode=False`, with no other
    replay marker in this table) is a permanent, accepted residual that
    will always read as 'live' after this migration — there is no data
    in this table to recover that distinction from.
    """
    from sqlalchemy import text
    await conn.execute(text(
        "ALTER TABLE agent_events ADD COLUMN IF NOT EXISTS mode VARCHAR(8)"
    ))
    await conn.execute(text(
        "UPDATE agent_events SET mode = 'sim' WHERE sim_mode AND mode IS NULL"
    ))


async def _migrate_agents_columns(conn) -> None:
    """Add lifespan, trade_mode, tier/topic, debounce, tags columns to agents."""
    from sqlalchemy import text
    for stmt in (
        "ALTER TABLE agents ADD COLUMN IF NOT EXISTS lifespan_type VARCHAR(16) "
        "NOT NULL DEFAULT 'persistent'",
        "ALTER TABLE agents ADD COLUMN IF NOT EXISTS lifespan_max_fires INTEGER",
        "ALTER TABLE agents ADD COLUMN IF NOT EXISTS "
        "lifespan_expires_at TIMESTAMP WITH TIME ZONE",
        "ALTER TABLE agents ADD COLUMN IF NOT EXISTS trade_mode VARCHAR(8) "
        "NOT NULL DEFAULT 'paper'",
        "ALTER TABLE agents ADD COLUMN IF NOT EXISTS tier VARCHAR(16) "
        "NOT NULL DEFAULT 'medium'",
        "ALTER TABLE agents ADD COLUMN IF NOT EXISTS topic VARCHAR(64) "
        "NOT NULL DEFAULT 'general'",
        "ALTER TABLE agents ADD COLUMN IF NOT EXISTS digest_window_sec "
        "INTEGER NOT NULL DEFAULT 30",
        "ALTER TABLE agents ADD COLUMN IF NOT EXISTS debounce_minutes "
        "INTEGER NOT NULL DEFAULT 0",
        "ALTER TABLE agents ADD COLUMN IF NOT EXISTS condition_first_true_at "
        "TIMESTAMP WITH TIME ZONE",
        "ALTER TABLE agents ADD COLUMN IF NOT EXISTS tags JSONB "
        "NOT NULL DEFAULT '[]'::jsonb",
        "ALTER TABLE agents ADD COLUMN IF NOT EXISTS blackout_windows JSONB "
        "NOT NULL DEFAULT '[]'::jsonb",
        "ALTER TABLE agents ADD COLUMN IF NOT EXISTS long_name "
        "VARCHAR(256)",
    ):
        await conn.execute(text(stmt))


async def _migrate_users_columns(conn) -> None:
    """Add user-management v2 columns and collapse is_super → role='designated'."""
    from sqlalchemy import text
    for stmt in (
        "ALTER TABLE users ADD COLUMN IF NOT EXISTS email_verified BOOLEAN "
        "NOT NULL DEFAULT FALSE",
        "ALTER TABLE users ADD COLUMN IF NOT EXISTS token_version INTEGER "
        "NOT NULL DEFAULT 1",
        "ALTER TABLE users ADD COLUMN IF NOT EXISTS suspended_at "
        "TIMESTAMP WITH TIME ZONE",
        "ALTER TABLE users ADD COLUMN IF NOT EXISTS terminated_at "
        "TIMESTAMP WITH TIME ZONE",
        "ALTER TABLE users ADD COLUMN IF NOT EXISTS receive_alerts BOOLEAN "
        "NOT NULL DEFAULT FALSE",
        "ALTER TABLE users ADD COLUMN IF NOT EXISTS must_change_password BOOLEAN "
        "NOT NULL DEFAULT FALSE",
        "ALTER TABLE users ADD COLUMN IF NOT EXISTS assigned_accounts JSONB "
        "NOT NULL DEFAULT '[]'::jsonb",
        "ALTER TABLE users ADD COLUMN IF NOT EXISTS assigned_strategies JSONB "
        "NOT NULL DEFAULT '[]'::jsonb",
        "ALTER TABLE users ADD COLUMN IF NOT EXISTS compliance_designated BOOLEAN "
        "NOT NULL DEFAULT FALSE",
    ):
        await conn.execute(text(stmt))
    await conn.execute(text("""
        DO $$
        BEGIN
          IF EXISTS (SELECT 1 FROM information_schema.columns
                     WHERE table_name='users' AND column_name='is_super') THEN
            UPDATE users SET role = 'designated' WHERE is_super = true;
            ALTER TABLE users DROP COLUMN is_super;
          END IF;
        END$$;
    """))
    await conn.execute(text("""
        UPDATE users SET role = 'partner'
        WHERE role IS NULL
           OR role = '';
    """))


async def _migrate_audit_and_request(conn) -> None:
    """Add audit_log.category and algo_orders.request_id columns + indexes."""
    from sqlalchemy import text
    await conn.execute(text(
        "ALTER TABLE audit_log ADD COLUMN IF NOT EXISTS category VARCHAR(32)"
    ))
    await conn.execute(text(
        "CREATE INDEX IF NOT EXISTS ix_audit_log_category "
        "ON audit_log (category)"
    ))
    await conn.execute(text(
        "ALTER TABLE algo_orders ADD COLUMN IF NOT EXISTS request_id VARCHAR(36)"
    ))
    await conn.execute(text(
        "CREATE INDEX IF NOT EXISTS ix_algo_orders_request_id "
        "ON algo_orders (request_id)"
    ))
    # `ix_algo_orders_trail_stop` removed (Bracket/Template-GTT removal,
    # T3.6, 2026-11) — a partial index on `algo_orders (mode, status)
    # WHERE attached_gtts_json IS NOT NULL`. It served `_task_trail_stop`,
    # removed in T3.2; `attached_gtts_json` itself is dropped below, so
    # creating an index predicated on it would raise on a future boot.
    await conn.execute(text(
        "CREATE INDEX IF NOT EXISTS ix_news_headlines_published_at "
        "ON news_headlines (published_at DESC)"
    ))
    await conn.execute(text(
        "CREATE INDEX IF NOT EXISTS ix_strategy_lots_open "
        "ON strategy_lots (strategy_id, account, symbol, side, remaining_qty, opened_at)"
    ))
    await conn.execute(text(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_investor_events_user_bootstrap "
        "ON investor_events (user_id) WHERE event_type = 'bootstrap'"
    ))


async def _migrate_slice_g(conn) -> None:
    """Slice G — FK ondelete + missing-index fixes (Jun 2026)."""
    from sqlalchemy import text
    # G1 — agent_events.agent_id → ON DELETE CASCADE
    for stmt in (
        "ALTER TABLE agent_events DROP CONSTRAINT IF EXISTS agent_events_agent_id_fkey",
        "ALTER TABLE agent_events ADD CONSTRAINT agent_events_agent_id_fkey "
        "FOREIGN KEY (agent_id) REFERENCES agents(id) ON DELETE CASCADE",
    ):
        await conn.execute(text(stmt))
    # G2 — fix uq_watchlist_global_pinned predicate shape
    await conn.execute(text("DROP INDEX IF EXISTS uq_watchlist_global_pinned"))
    await conn.execute(text(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_watchlist_global_pinned "
        "ON watchlists (name) WHERE is_global = true"
    ))
    # G3 — sim_iterations.parent_run_id self-FK → ON DELETE SET NULL
    for stmt in (
        "ALTER TABLE sim_iterations DROP CONSTRAINT IF EXISTS sim_iterations_parent_run_id_fkey",
        "ALTER TABLE sim_iterations ADD CONSTRAINT sim_iterations_parent_run_id_fkey "
        "FOREIGN KEY (parent_run_id) REFERENCES sim_iterations(id) ON DELETE SET NULL",
    ):
        await conn.execute(text(stmt))
    # G4 — daily_book (kind, date) composite
    await conn.execute(text(
        "CREATE INDEX IF NOT EXISTS ix_daily_book_kind_date "
        "ON daily_book (kind, date)"
    ))
    # G5 — algo_events.algo_order_id FK + index
    await conn.execute(text(
        "CREATE INDEX IF NOT EXISTS ix_algo_events_algo_order_id "
        "ON algo_events (algo_order_id)"
    ))
    for stmt in (
        "ALTER TABLE algo_events DROP CONSTRAINT IF EXISTS algo_events_algo_order_id_fkey",
        "ALTER TABLE algo_events ADD CONSTRAINT algo_events_algo_order_id_fkey "
        "FOREIGN KEY (algo_order_id) REFERENCES algo_orders(id) ON DELETE SET NULL",
    ):
        await conn.execute(text(stmt))
    # G6 — InvestorEvent / InvestorToken / ResearchThread created_by FKs
    await conn.execute(text(
        "CREATE INDEX IF NOT EXISTS ix_investor_events_created_by "
        "ON investor_events (created_by)"
    ))
    await conn.execute(text(
        "CREATE INDEX IF NOT EXISTS ix_investor_tokens_created_by "
        "ON investor_tokens (created_by)"
    ))
    await conn.execute(text(
        "CREATE INDEX IF NOT EXISTS ix_research_threads_created_by_user_id "
        "ON research_threads (created_by_user_id)"
    ))
    for stmt in (
        "ALTER TABLE investor_events DROP CONSTRAINT IF EXISTS investor_events_created_by_fkey",
        "ALTER TABLE investor_events ADD CONSTRAINT investor_events_created_by_fkey "
        "FOREIGN KEY (created_by) REFERENCES users(id) ON DELETE SET NULL",
        "ALTER TABLE investor_tokens DROP CONSTRAINT IF EXISTS investor_tokens_created_by_fkey",
        "ALTER TABLE investor_tokens ADD CONSTRAINT investor_tokens_created_by_fkey "
        "FOREIGN KEY (created_by) REFERENCES users(id) ON DELETE SET NULL",
    ):
        await conn.execute(text(stmt))
    # G7 — AlgoOrder.engine / .exchange server_default
    for stmt in (
        "ALTER TABLE algo_orders ALTER COLUMN engine SET DEFAULT 'manual'",
        "ALTER TABLE algo_orders ALTER COLUMN exchange SET DEFAULT 'NFO'",
    ):
        await conn.execute(text(stmt))


async def _migrate_slice_l(conn) -> None:
    """Slice L — defect cleanup (Jun 2026): agent_id FK + user_id FK ondelete chain."""
    from sqlalchemy import text
    # L2 — algo_orders.agent_id FK → ON DELETE SET NULL
    for stmt in (
        "ALTER TABLE algo_orders DROP CONSTRAINT IF EXISTS algo_orders_agent_id_fkey",
        "ALTER TABLE algo_orders ADD CONSTRAINT algo_orders_agent_id_fkey "
        "FOREIGN KEY (agent_id) REFERENCES agents(id) ON DELETE SET NULL",
    ):
        await conn.execute(text(stmt))
    # L3 — user_id FK ondelete chain for 4 tables
    for stmt in (
        "ALTER TABLE monthly_statements DROP CONSTRAINT IF EXISTS monthly_statements_user_id_fkey",
        "ALTER TABLE monthly_statements ADD CONSTRAINT monthly_statements_user_id_fkey "
        "FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE",
        "ALTER TABLE investor_events DROP CONSTRAINT IF EXISTS investor_events_user_id_fkey",
        "ALTER TABLE investor_events ADD CONSTRAINT investor_events_user_id_fkey "
        "FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE RESTRICT",
        "ALTER TABLE investor_tokens DROP CONSTRAINT IF EXISTS investor_tokens_user_id_fkey",
        "ALTER TABLE investor_tokens ADD CONSTRAINT investor_tokens_user_id_fkey "
        "FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE",
        "ALTER TABLE auth_tokens DROP CONSTRAINT IF EXISTS auth_tokens_user_id_fkey",
        "ALTER TABLE auth_tokens ADD CONSTRAINT auth_tokens_user_id_fkey "
        "FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE",
    ):
        await conn.execute(text(stmt))


async def _migrate_slice_m(conn) -> None:
    """Slice M — perf indexes + basket-order columns (Jun 2026).

    Four statements that used to live in this tuple (the
    `algo_orders.template_id` ADD COLUMN + its FK + index, and
    `algo_orders.attached_gtts_json`/`template_overrides_json` ADD
    COLUMN) and three that targeted `order_templates`
    (`tp_order_type`/`tp_scales_json`/`sl_trail_pct`) were removed
    (Bracket/Template-GTT removal, T3.6, 2026-11) — the columns/table
    they added are dropped by
    `_migrate_drop_order_templates_and_bracket_columns` below. Every
    other statement in this function is unrelated and unchanged."""
    from sqlalchemy import text
    await conn.execute(text(
        "CREATE INDEX IF NOT EXISTS ix_algo_orders_basket_tag "
        "ON algo_orders (basket_tag) WHERE basket_tag IS NOT NULL"
    ))
    for stmt in (
        "CREATE INDEX IF NOT EXISTS ix_algo_orders_account "
        "ON algo_orders (account)",
        "CREATE INDEX IF NOT EXISTS ix_algo_orders_symbol "
        "ON algo_orders (symbol)",
    ):
        await conn.execute(text(stmt))
    await conn.execute(text(
        "CREATE INDEX IF NOT EXISTS ix_agent_events_simmode_agent_ts "
        "ON agent_events (sim_mode, agent_id, timestamp DESC)"
    ))
    for stmt in (
        "ALTER TABLE algo_orders ADD COLUMN IF NOT EXISTS target_pct DOUBLE PRECISION",
        "ALTER TABLE algo_orders ADD COLUMN IF NOT EXISTS target_abs DOUBLE PRECISION",
        "ALTER TABLE algo_orders ADD COLUMN IF NOT EXISTS parent_order_id INTEGER "
        "REFERENCES algo_orders(id)",
        "ALTER TABLE algo_orders ADD COLUMN IF NOT EXISTS basket_tag VARCHAR(64)",
        "CREATE INDEX IF NOT EXISTS ix_algo_orders_parent_order_id "
        "ON algo_orders (parent_order_id)",
        "ALTER TABLE algo_orders ADD COLUMN IF NOT EXISTS current_limit DOUBLE PRECISION",
        "ALTER TABLE algo_orders ADD COLUMN IF NOT EXISTS product "
        "VARCHAR(8) NOT NULL DEFAULT 'NRML'",
        "ALTER TABLE algo_orders ADD COLUMN IF NOT EXISTS filled_quantity "
        "INTEGER NOT NULL DEFAULT 0",
        # #211 — no server default: NULL marks rows that predate the column.
        "ALTER TABLE algo_orders ADD COLUMN IF NOT EXISTS ledger_booked_qty INTEGER",
        "ALTER TABLE algo_orders ADD COLUMN IF NOT EXISTS ledger_booked_value DOUBLE PRECISION",
        "ALTER TABLE algo_orders ADD COLUMN IF NOT EXISTS ledger_booked_close BOOLEAN",
        LEDGER_BOOKED_BACKFILL_SQL,
        "CREATE INDEX IF NOT EXISTS ix_algo_orders_mode_status "
        "ON algo_orders (mode, status)",
        "CREATE INDEX IF NOT EXISTS ix_daily_book_kind_acct_sym_captured "
        "ON daily_book (kind, account, symbol, captured_at)",
    ):
        await conn.execute(text(stmt))


async def _migrate_grammar_source_and_schema_version(conn) -> None:
    """Idempotent: token source location and the agent rule-format version.

    The final statement (`algo_orders.template_hold_override` ADD
    COLUMN) was removed (Bracket/Template-GTT removal, T3.6, 2026-11) —
    that column is dropped by
    `_migrate_drop_order_templates_and_bracket_columns` below."""
    from sqlalchemy import text
    await conn.execute(text("ALTER TABLE grammar_tokens ADD COLUMN IF NOT EXISTS source JSONB"))
    await conn.execute(text(
        "ALTER TABLE agents ADD COLUMN IF NOT EXISTS schema_version INTEGER NOT NULL DEFAULT 1"
    ))
    await conn.execute(text(
        "ALTER TABLE agents ADD COLUMN IF NOT EXISTS kind VARCHAR(16) NOT NULL DEFAULT 'cycle'"
    ))
    await conn.execute(text(
        "ALTER TABLE agents ADD COLUMN IF NOT EXISTS seed_version INTEGER NOT NULL DEFAULT 0"
    ))


async def _migrate_log_events(conn) -> None:
    """GIN index on log_events.tags so tag filters stay fast (create_all does not add it)."""
    from sqlalchemy import text
    await conn.execute(text(
        "CREATE INDEX IF NOT EXISTS ix_log_events_tags ON log_events USING GIN (tags)"
    ))


async def _migrate_order_hold(conn) -> None:
    """Idempotent hold-state column for algo_orders (see order_hold.py)."""
    from sqlalchemy import text
    await conn.execute(text(
        "ALTER TABLE algo_orders ADD COLUMN IF NOT EXISTS hold_json TEXT"
    ))


async def _migrate_watchlist_global(conn) -> None:
    """Watchlist shared-global + item alias migration."""
    from sqlalchemy import text
    for stmt in (
        "ALTER TABLE watchlists ADD COLUMN IF NOT EXISTS is_global BOOLEAN "
        "NOT NULL DEFAULT FALSE",
        "ALTER TABLE watchlists ALTER COLUMN user_id DROP NOT NULL",
        "ALTER TABLE watchlist_items ADD COLUMN IF NOT EXISTS alias VARCHAR(64)",
    ):
        await conn.execute(text(stmt))


async def _migrate_slice_q(conn) -> None:
    """Slice Q — FK ondelete edges (Jun 2026)."""
    from sqlalchemy import text
    # Q5a — algo_orders.parent_order_id → ON DELETE SET NULL
    for stmt in (
        "ALTER TABLE algo_orders DROP CONSTRAINT IF EXISTS algo_orders_parent_order_id_fkey",
        "ALTER TABLE algo_orders ADD CONSTRAINT algo_orders_parent_order_id_fkey "
        "FOREIGN KEY (parent_order_id) REFERENCES algo_orders(id) ON DELETE SET NULL",
    ):
        await conn.execute(text(stmt))
    # Q5b — algo_order_events.order_id → ON DELETE CASCADE
    for stmt in (
        "ALTER TABLE algo_order_events DROP CONSTRAINT IF EXISTS algo_order_events_order_id_fkey",
        "ALTER TABLE algo_order_events ADD CONSTRAINT algo_order_events_order_id_fkey "
        "FOREIGN KEY (order_id) REFERENCES algo_orders(id) ON DELETE CASCADE",
    ):
        await conn.execute(text(stmt))


async def _migrate_slice_s6_watchlist_fk(conn) -> None:
    """S6 — watchlists.user_id FK → ON DELETE SET NULL (wrapped, ownership may vary)."""
    from sqlalchemy import text
    try:
        for stmt in (
            "ALTER TABLE watchlists DROP CONSTRAINT IF EXISTS watchlists_user_id_fkey",
            "ALTER TABLE watchlists ADD CONSTRAINT watchlists_user_id_fkey "
            "FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE SET NULL",
        ):
            await conn.execute(text(stmt))
    except Exception as _wl_err:
        logger.warning(
            "init_db: watchlists FK migration skipped — %s", _wl_err
        )


async def _migrate_slice_r6_indexes(conn) -> None:
    """R6a/b/c — index migrations wrapped for ownership-drift resilience."""
    from sqlalchemy import text
    _index_migrations = (
        "DROP INDEX IF EXISTS ix_agent_events_sim_mode",
        "CREATE UNIQUE INDEX IF NOT EXISTS ix_impersonation_active "
        "ON impersonation_events (actor_username, target_username) "
        "WHERE ended_at IS NULL",
        "CREATE INDEX IF NOT EXISTS ix_research_threads_updated_at "
        "ON research_threads (updated_at DESC)",
    )
    for _stmt in _index_migrations:
        try:
            await conn.execute(text(_stmt))
        except Exception as _idx_err:
            logger.warning(
                "init_db: non-critical index migration skipped — %s "
                "(stmt=%s)", _idx_err, _stmt[:80],
            )


async def _migrate_slice_t(conn) -> None:
    """Slice T — index additions + drops (Jun 2026)."""
    from sqlalchemy import text
    _slice_t_indexes = (
        "CREATE INDEX IF NOT EXISTS ix_algo_order_events_order_id_ts "
        "ON algo_order_events (order_id, ts)",
        "CREATE INDEX IF NOT EXISTS ix_admin_email_events_created_at "
        "ON admin_email_events (created_at DESC)",
        "CREATE INDEX IF NOT EXISTS ix_monthly_statements_period "
        "ON monthly_statements (period_year, period_month)",
        "DROP INDEX IF EXISTS ix_strategy_snapshots_date",
        "DROP INDEX IF EXISTS ix_audit_log_path",
    )
    for _stmt in _slice_t_indexes:
        try:
            await conn.execute(text(_stmt))
        except Exception as _t_err:
            logger.warning(
                "init_db: slice-T index migration skipped — %s "
                "(stmt=%s)", _t_err, _stmt[:80],
            )


async def _migrate_s7_trgm_index(conn) -> None:
    """S7 — replace btree audit_log.action index with pg_trgm GIN (graceful)."""
    from sqlalchemy import text
    try:
        await conn.execute(text("DROP INDEX IF EXISTS ix_audit_log_action"))
    except Exception as _trgm_err:
        logger.warning("init_db: could not drop ix_audit_log_action — %s", _trgm_err)
    try:
        await conn.execute(text("CREATE EXTENSION IF NOT EXISTS pg_trgm"))
        await conn.execute(text(
            "CREATE INDEX IF NOT EXISTS ix_audit_log_action_trgm "
            "ON audit_log USING gin (action gin_trgm_ops)"
        ))
    except Exception as _trgm_err:
        logger.warning(
            "init_db: pg_trgm GIN index for audit_log.action not created "
            "(extension may require superuser) — %s", _trgm_err,
        )


async def _migrate_persistence_tables(conn) -> None:
    """Stage 1-4 OHLCV / instruments / holidays / intraday persistence tables."""
    try:
        from backend.api.persistence.migrations import create_ohlcv_daily_table
        await create_ohlcv_daily_table(conn)
    except Exception as _ohlcv_err:
        logger.warning("init_db: ohlcv_daily migration skipped — %s", _ohlcv_err)
    try:
        from backend.api.persistence.migrations import create_instruments_snapshot_table
        await create_instruments_snapshot_table(conn)
    except Exception as _instr_err:
        logger.warning("init_db: instruments_snapshot migration skipped — %s", _instr_err)
    try:
        from backend.api.persistence.migrations import create_holidays_snapshot_table
        await create_holidays_snapshot_table(conn)
    except Exception as _hol_err:
        logger.warning("init_db: holidays_snapshot migration skipped — %s", _hol_err)
    try:
        from backend.api.persistence.migrations import create_intraday_bars_table
        await create_intraday_bars_table(conn)
    except Exception as _intraday_err:
        logger.warning("init_db: intraday_bars migration skipped — %s", _intraday_err)


async def _migrate_audit_stability_indexes(conn) -> None:
    """Audit a4f91d + a87bc7 — DB stability indexes (Jul 2026)."""
    from sqlalchemy import text
    _audit_indexes = (
        "CREATE INDEX IF NOT EXISTS ix_algo_orders_account_symbol "
        "ON algo_orders (account, symbol)",
        "CREATE INDEX IF NOT EXISTS ix_algo_events_timestamp "
        "ON algo_events (timestamp)",
    )
    for _stmt in _audit_indexes:
        try:
            await conn.execute(text(_stmt))
        except Exception as _ai_err:
            logger.warning(
                "init_db: audit index migration skipped — %s "
                "(stmt=%s)", _ai_err, _stmt[:80],
            )


async def _migrate_code_metrics_perf_snapshots(conn) -> None:
    """code_metrics_snapshots + perf_snapshots index DDLs (idempotent)."""
    from sqlalchemy import text
    await conn.execute(text(
        "CREATE INDEX IF NOT EXISTS ix_code_metrics_captured_at "
        "ON code_metrics_snapshots (captured_at DESC)"
    ))
    await conn.execute(text(
        "ALTER TABLE code_metrics_snapshots "
        "ADD COLUMN IF NOT EXISTS test_response_times JSONB"
    ))
    for _stmt in (
        "CREATE INDEX IF NOT EXISTS ix_perf_snapshots_page_captured "
        "ON perf_snapshots (page_or_route, captured_at)",
        "CREATE INDEX IF NOT EXISTS ix_perf_snapshots_captured_at "
        "ON perf_snapshots (captured_at DESC)",
    ):
        try:
            await conn.execute(text(_stmt))
        except Exception as _ps_err:
            logger.warning(
                "init_db: perf_snapshots index migration skipped — %s "
                "(stmt=%s)", _ps_err, _stmt[:80],
            )


async def _migrate_daily_book_previous_close(conn) -> None:
    """Add prev_close column to daily_book (idempotent).

    Frozen first-write per (date, account, kind, symbol): captures
    the prior-session settlement LTP at the first snapshot of each
    trading day. COALESCE in the UPSERT ensures subsequent intraday
    writes never overwrite a non-NULL value. Used by _positions_snapshot()
    to supply a correct prev_close during closed-hours reads instead of LTP.

    Originally added the column as `previous_close`; the rename migration
    _migrate_daily_book_rename_prev_close runs after this and renames it.
    This ADD COLUMN is still needed for the very first deploy on a fresh DB.
    """
    from sqlalchemy import text
    # On a post-rename DB, prev_close already exists — the IF NOT EXISTS guard
    # makes this a no-op.  On a fresh DB, create prev_close directly.
    has_prev_close = (await conn.execute(text(
        "SELECT column_name FROM information_schema.columns "
        "WHERE table_name='daily_book' AND column_name='previous_close'"
    ))).fetchone()
    if not has_prev_close:
        await conn.execute(text(
            "ALTER TABLE daily_book "
            "ADD COLUMN IF NOT EXISTS prev_close DOUBLE PRECISION"
        ))


async def _migrate_daily_book_backfill_previous_close(conn) -> None:
    """Backfill prev_close for historical daily_book rows that have NULL.

    Rows written before the prev_close column was added (May–Aug 2026)
    have prev_close = NULL. For each such row, use the most recent prior
    trading day's ltp from the same (account, symbol, kind) as the reference.

    The UPDATE is idempotent: WHERE prev_close IS NULL means already-filled
    rows are never touched. Rows with no prior ltp data remain NULL (first-ever
    snapshot for that symbol — acceptable).
    """
    from sqlalchemy import text
    await conn.execute(text("""
        UPDATE daily_book t
        SET    prev_close = p.ltp
        FROM   daily_book p
        WHERE  t.prev_close IS NULL
          AND  p.ltp IS NOT NULL
          AND  p.account = t.account
          AND  p.symbol  = t.symbol
          AND  p.kind    = t.kind
          AND  p.date    = (
               SELECT MAX(h.date) FROM daily_book h
               WHERE  h.account = t.account
                 AND  h.symbol  = t.symbol
                 AND  h.kind    = t.kind
                 AND  h.date    < t.date
                 AND  h.ltp IS NOT NULL
          )
    """))


async def _migrate_daily_book_previous_close_backup(conn) -> None:
    """Add prev_close_backup column to daily_book (idempotent).

    Saved by fix_daily_book_prev_close before it overwrites prev_close
    with yesterday's ltp. Allows reader safety nets in holdings.py and
    positions_helpers.py to fall back to the original value when the
    rolling-shift UPSERT corrupts prev_close (i.e. sets it equal to ltp).

    Originally added as `previous_close_backup`; the rename migration
    _migrate_daily_book_rename_prev_close renames it after this.
    """
    from sqlalchemy import text
    has_backup = (await conn.execute(text(
        "SELECT column_name FROM information_schema.columns "
        "WHERE table_name='daily_book' AND column_name='previous_close_backup'"
    ))).fetchone()
    if not has_backup:
        await conn.execute(text(
            "ALTER TABLE daily_book "
            "ADD COLUMN IF NOT EXISTS prev_close_backup DOUBLE PRECISION"
        ))


async def _migrate_daily_book_rename_prev_close(conn) -> None:
    """Rename previous_close → prev_close and previous_close_backup → prev_close_backup
    in daily_book (idempotent).

    Only runs when the old column names still exist (pre-rename deploy).
    After rename, subsequent boots see only prev_close / prev_close_backup and
    skip this migration entirely.
    """
    from sqlalchemy import text
    result = await conn.execute(text(
        "SELECT column_name FROM information_schema.columns "
        "WHERE table_name='daily_book' AND column_name='previous_close'"
    ))
    if result.fetchone():
        await conn.execute(text(
            "ALTER TABLE daily_book RENAME COLUMN previous_close TO prev_close"
        ))
        # Only rename backup if it also exists under the old name.
        bk = await conn.execute(text(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_name='daily_book' AND column_name='previous_close_backup'"
        ))
        if bk.fetchone():
            await conn.execute(text(
                "ALTER TABLE daily_book RENAME COLUMN previous_close_backup TO prev_close_backup"
            ))


async def _migrate_algo_orders_chase_timing(conn) -> None:
    """Add chase timing + interval columns to algo_orders (idempotent).

    last_attempt_at / next_attempt_at (Unix epoch seconds, DOUBLE
    PRECISION) — written by the chase loop on every cancel-and-replace
    so the chase panel can show a live countdown to the next re-quote.

    interval_seconds (INTEGER) — persisted chase cadence; eliminates
    the need for the UI to re-derive from /admin/settings per-row.

    All three columns are nullable — existing rows keep NULL, which
    the API serialises as None and the frontend treats as "unknown".
    """
    from sqlalchemy import text
    for stmt in (
        "ALTER TABLE algo_orders ADD COLUMN IF NOT EXISTS "
        "last_attempt_at DOUBLE PRECISION",
        "ALTER TABLE algo_orders ADD COLUMN IF NOT EXISTS "
        "next_attempt_at DOUBLE PRECISION",
        "ALTER TABLE algo_orders ADD COLUMN IF NOT EXISTS "
        "interval_seconds INTEGER",
    ):
        await conn.execute(text(stmt))


async def _migrate_algo_orders_intent(conn) -> None:
    """Add intent column to algo_orders (idempotent).

    intent VARCHAR(16) — NULL for normal open orders; "close" for
    position-close chases so recover_live_chases can reinstate
    intent="close" and bypass the 50-lot Kite ceiling on restart.
    """
    from sqlalchemy import text
    await conn.execute(text(
        "ALTER TABLE algo_orders ADD COLUMN IF NOT EXISTS intent VARCHAR(16)"
    ))


async def _migrate_exchange_schedule_table(conn) -> None:
    """Create the exchange_schedule table and its indexes (idempotent).

    Uses raw DDL so both the unique constraint with NULLS NOT DISTINCT and
    the composite index are created correctly on existing deployments (where
    metadata.create_all would skip already-existing tables). The constraint
    requires PostgreSQL 15+ which is satisfied by our PG17 deployment.
    """
    from sqlalchemy import text as _text
    await conn.execute(_text("""
        CREATE TABLE IF NOT EXISTS exchange_schedule (
            id                  SERIAL PRIMARY KEY,
            gate                VARCHAR(16) NOT NULL,
            exchanges           TEXT[]      NOT NULL,
            date                DATE,
            weekdays            INTEGER[],
            session_name        VARCHAR(32) NOT NULL DEFAULT 'regular',
            is_open             BOOLEAN     NOT NULL DEFAULT TRUE,
            open_time           TIME,
            close_time          TIME,
            snapshot_time       TIME,
            snapshot_reset_time TIME,
            reason              VARCHAR(200),
            source              VARCHAR(16) NOT NULL DEFAULT 'operator'
        )
    """))
    # Idempotent constraint add: DO $$ block avoids aborting the transaction
    # if the constraint already exists (UNIQUE NULLS NOT DISTINCT requires PG15+).
    await conn.execute(_text("""
        DO $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM pg_constraint
                WHERE conname = 'uq_exchange_schedule_gate_date_session'
            ) THEN
                ALTER TABLE exchange_schedule
                ADD CONSTRAINT uq_exchange_schedule_gate_date_session
                UNIQUE NULLS NOT DISTINCT (gate, date, session_name);
            END IF;
        END $$
    """))
    await conn.execute(_text("""
        CREATE INDEX IF NOT EXISTS ix_exchange_schedule_gate_date
        ON exchange_schedule (gate, date)
    """))


async def _migrate_market_special_sessions_source(conn) -> None:
    """Add `source` column to market_special_sessions (idempotent).

    Distinguishes operator-entered rows (NULL/"manual", e.g. a Diwali
    Muhurat session via /admin) from auto-inserted rows ("nse_auto",
    written by `_task_holiday_refresh` from the NSE feed's per-segment
    `evening_session` field) so the auto-ingestion job's upsert can never
    silently collide with/overwrite an operator-entered row for the same
    (exchange, date, start_time). 2026-10-20 — MCX evening-closed holiday
    granularity fix.
    """
    from sqlalchemy import text
    await conn.execute(text(
        "ALTER TABLE market_special_sessions ADD COLUMN IF NOT EXISTS "
        "source VARCHAR(20)"
    ))


async def _migrate_kite_console_pnl_sync_columns(conn) -> None:
    """Add `instrument_type` / `symbol_root` columns + a supporting index
    to `broker_pnl_history` (idempotent, additive — 2026-11-26).

    Function name kept as-is (historical — this migration predates the
    2026-11-28 table rename, which runs BEFORE this function in
    `init_db()`'s ordered list, so by the time this runs the table is
    already named `broker_pnl_history`; its SQL targets were updated to
    match in the same change that added the rename migration).

    The table itself was created very recently (via `_migrate_create_tables`,
    so no separate migration existed for the table itself), and these two
    columns were added to the ORM model in the same change that added
    this function — so on a fresh deploy `create_all` already emits them
    and this is a no-op. It exists anyway, following this file's own
    `_migrate_*` convention exactly, so a database that already created
    the table from an EARLIER version of the model (e.g. a dev box that
    deployed between the table's creation and this column addition)
    still picks the columns up on next startup, same as every other
    additive-column migration in this file.
    """
    from sqlalchemy import text
    await conn.execute(text(
        "ALTER TABLE broker_pnl_history ADD COLUMN IF NOT EXISTS "
        "instrument_type VARCHAR(16)"
    ))
    await conn.execute(text(
        "ALTER TABLE broker_pnl_history ADD COLUMN IF NOT EXISTS "
        "symbol_root VARCHAR(64)"
    ))
    await conn.execute(text(
        "CREATE INDEX IF NOT EXISTS ix_broker_pnl_history_root "
        "ON broker_pnl_history (account, symbol_root, instrument_type)"
    ))


async def _migrate_kite_console_pnl_sync_broker(conn) -> None:
    """Additive migration — `broker_pnl_history.broker` (2026-11-27,
    Dhan historical trade/ledger backfill). Same `SET LOCAL lock_timeout`
    pattern as every other migration here.

    Function name kept as-is (historical — see
    `_migrate_kite_console_pnl_sync_columns`'s own docstring for why; the
    same reasoning applies here).

    `broker VARCHAR(16) DEFAULT 'kite'` — every row this table has ever
    held before this change came from the Kite Console scraper, so
    backfilling existing rows to `'kite'` is simply correct, not a
    best-effort guess. Postgres applies a column's `DEFAULT` to every
    pre-existing row via catalog metadata (no table rewrite) the instant
    the column is added, so the explicit `UPDATE ... WHERE broker IS
    NULL` below is pure belt-and-suspenders for a column that somehow
    landed nullable with no default applied (e.g. a future manual
    schema edit) — in the normal case it matches zero rows.

    The ORM model's own column is `nullable=False` with
    `server_default="kite"`, matching `_migrate_agents_require_release`'s
    precedent of pairing a NOT-NULL model column with an idempotent
    `ADD COLUMN IF NOT EXISTS ... DEFAULT ...` migration rather than a
    bare nullable column + Python-side default."""
    from sqlalchemy import text
    await conn.execute(text("SET LOCAL lock_timeout = '5s'"))
    await conn.execute(text(
        "ALTER TABLE broker_pnl_history ADD COLUMN IF NOT EXISTS "
        "broker VARCHAR(16) DEFAULT 'kite'"
    ))
    await conn.execute(text(
        "UPDATE broker_pnl_history SET broker = 'kite' WHERE broker IS NULL"
    ))
    await conn.execute(text(
        "CREATE INDEX IF NOT EXISTS ix_broker_pnl_history_broker "
        "ON broker_pnl_history (broker)"
    ))


async def _migrate_drop_position_pairs_table(conn) -> None:
    """One-time drop of the retired `position_pairs` table.

    The manual position-pin feature (operator-persisted pairs, surfaced via
    `PositionRow.pin_group_key`) was removed per operator decision ("remove
    pair button and manual pair functionality"). This function is the
    idempotent teardown counterpart to the old `_migrate_position_pairs_table`
    it replaces: a deployment that already created the table gets it dropped
    on next startup; a fresh deployment never creates it in the first place
    (the `PositionPair` ORM model and all `/api/positions/pin` routes are
    gone, so `create_all` has nothing left to emit for it either). Safe to
    run forever — `DROP TABLE IF EXISTS` is a no-op once the table is gone.
    """
    from sqlalchemy import text as _text
    await conn.execute(_text("DROP TABLE IF EXISTS position_pairs"))


async def _migrate_drop_order_templates_and_bracket_columns(conn) -> None:
    """One-time drop of the retired `order_templates` table and the 6
    `algo_orders`/`agents` columns that pointed at or mirrored it
    (Bracket/Template-GTT removal, T3.6, 2026-11 — the final sub-sprint
    of a 6-part removal; see T3.1-T3.5's own code for everything that
    stopped reading/writing these first).

    Idempotent teardown counterpart to the retired feature's own schema
    footprint, matching `_migrate_drop_position_pairs_table`'s exact
    precedent: a deployment that still has the table/columns gets them
    dropped on next startup; a fresh deployment never creates any of
    them in the first place (the `OrderTemplate` ORM model and every
    column declaration below are gone from `models.py`, so `create_all`
    has nothing left to emit for them either). Safe to run forever —
    every statement is `IF EXISTS`/`IF NOT EXISTS`, a no-op once already
    applied.

    Order matters, and is NOT arbitrary:
      1. Drop the two REAL foreign-key columns first
         (`algo_orders.template_id`, `agents.legacy_template_id`).
         Dropping a column drops any index/constraint that depends on
         it alone (confirmed live on this Postgres version via a direct
         `pg_constraint` check on prod and dev before writing this
         function) — no separate `DROP CONSTRAINT`/`DROP INDEX` step is
         needed for either FK, its matching index, or `agents`'
         `uq_agents_legacy_template_id` UNIQUE constraint.
      2. Drop the remaining `algo_orders` columns
         (`attached_gtts_json`, `template_overrides_json`,
         `template_hold_override`) and `agents.bracket_config`. None of
         these carry a constraint of their own, but dropping
         `attached_gtts_json` also drops `ix_algo_orders_trail_stop`
         (the old trail-stop partial index predicated on it), the same
         way.
      3. `DROP TABLE IF EXISTS order_templates` LAST, with no CASCADE —
         by this point nothing in the schema should still reference it.
         A live `pg_constraint` check against prod and dev (run before
         writing this function) confirmed the ONLY two constraints with
         `confrelid = order_templates` were the two FKs dropped in step
         1 — so a plain `DROP TABLE` (no CASCADE) is expected to
         succeed outright; if some other, unexpected dependent exists,
         a bare `DROP TABLE` fails loudly instead of silently cascading
         away a dependent this function's own author didn't know about.

    `SET LOCAL lock_timeout` bounds how long each step can wait behind
    any in-flight row lock, matching the Sprint 1a precedent
    (`_migrate_algo_orders_sprint1a_columns`) — a `DROP COLUMN`/
    `DROP TABLE` that collides with a live chase/postback `FOR UPDATE`
    lock fails loudly with a clear `lock_timeout` error instead of
    hanging the whole API startup indefinitely.

    Deliberately NOT touched (confirmed by name, not by accident):
    `algo_orders.hold_json` (generic, shared across every hold
    category — `EXPIRY_CLOSE`/`AGENT_ORDER`/`AGENT_CLOSE`) and
    `algo_orders.superseded_broker_order_ids_json` (chase-owned,
    2026-10-23, unrelated to Bracket). Neither is referenced by this
    function at all.
    """
    from sqlalchemy import text

    await conn.execute(text("SET LOCAL lock_timeout = '5s'"))

    # Step 1 — the two real FK columns. Dropping each also drops its
    # own FK constraint, its own index, and (for legacy_template_id)
    # the uq_agents_legacy_template_id UNIQUE constraint.
    await conn.execute(text(
        "ALTER TABLE algo_orders DROP COLUMN IF EXISTS template_id"
    ))
    await conn.execute(text(
        "ALTER TABLE agents DROP COLUMN IF EXISTS legacy_template_id"
    ))

    # Step 2 — the remaining plain columns.
    for stmt in (
        "ALTER TABLE algo_orders DROP COLUMN IF EXISTS attached_gtts_json",
        "ALTER TABLE algo_orders DROP COLUMN IF EXISTS template_overrides_json",
        "ALTER TABLE algo_orders DROP COLUMN IF EXISTS template_hold_override",
        "ALTER TABLE agents DROP COLUMN IF EXISTS bracket_config",
    ):
        await conn.execute(text(stmt))

    # Step 3 — the table itself, last, no CASCADE.
    await conn.execute(text("DROP TABLE IF EXISTS order_templates"))


async def _migrate_algo_orders_gtt_order_id(conn) -> None:
    """Add gtt_order_id column to algo_orders if not present."""
    from sqlalchemy import text
    await conn.execute(text(
        "ALTER TABLE algo_orders ADD COLUMN IF NOT EXISTS gtt_order_id VARCHAR(64)"
    ))


async def _migrate_algo_orders_superseded_ids(conn) -> None:
    """Add superseded_broker_order_ids_json column to algo_orders (2026-10-23
    chase robustness). See AlgoOrder.superseded_broker_order_ids_json's own
    docstring in models.py for the full rationale."""
    from sqlalchemy import text
    await conn.execute(text(
        "ALTER TABLE algo_orders ADD COLUMN IF NOT EXISTS "
        "superseded_broker_order_ids_json TEXT"
    ))


async def _migrate_app_messages_table(conn) -> None:
    """Idempotent — create app_messages table + indexes.

    Uses raw DDL rather than metadata.create_all so the GIN index on
    tags and the partial index on retain_until are both created correctly
    on first boot (SQLAlchemy's create_all does not emit GIN indexes from
    the ORM Index(..., postgresql_using=...) unless the table is brand new;
    this function covers the upgrade path for existing deployments).
    """
    from sqlalchemy import text as _text
    await conn.execute(_text("""
        CREATE TABLE IF NOT EXISTS app_messages (
            id           BIGSERIAL PRIMARY KEY,
            created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
            level        VARCHAR(10)  NOT NULL,
            tags         TEXT[]       NOT NULL DEFAULT '{}',
            title        VARCHAR(255),
            body         TEXT         NOT NULL DEFAULT '',
            account      VARCHAR(50),
            symbol       VARCHAR(50),
            data         JSONB,
            retain_until DATE
        )
    """))
    for stmt in [
        "CREATE INDEX IF NOT EXISTS ix_app_messages_created ON app_messages (created_at DESC)",
        "CREATE INDEX IF NOT EXISTS ix_app_messages_tags ON app_messages USING gin(tags)",
        "CREATE INDEX IF NOT EXISTS ix_app_messages_retain ON app_messages (retain_until) WHERE retain_until IS NOT NULL",
        "CREATE INDEX IF NOT EXISTS ix_app_messages_account ON app_messages (account) WHERE account IS NOT NULL",
    ]:
        await conn.execute(_text(stmt))


# `_migrate_order_templates_wing_max_spread_pct` removed (Bracket/
# Template-GTT removal, T3.6, 2026-11) — it added a column to
# `order_templates`, now dropped entirely by
# `_migrate_drop_order_templates_and_bracket_columns` below. Calling
# `ALTER TABLE order_templates ADD COLUMN IF NOT EXISTS ...` against a
# table that no longer exists raises — `IF NOT EXISTS` guards the
# column, not the table — so this had to be removed, not just stop
# being called, or the very next boot after the drop would crash.


async def _migrate_algo_orders_sprint1a_columns(conn) -> None:
    """Sprint 1a — additive nullable columns for the unified order-lifecycle
    data model (docs/proposals/ORDER_LIFECYCLE_DATA_MODEL.md §2.2/§7.1/§7.3).

    Runs INSIDE init_db's normal `engine.begin()` transaction (conn is that
    transaction's connection) — plain `ADD COLUMN IF NOT EXISTS`, nullable,
    no default, no backfill. `SET LOCAL lock_timeout` bounds how long this
    step can wait behind any in-flight transaction already holding a lock
    on algo_orders/algo_order_events (e.g. a live `FOR UPDATE` chase/
    postback row-lock) — on timeout this ALTER (and therefore init_db)
    fails loudly with a clear Postgres `lock_timeout` error instead of
    hanging the whole API startup indefinitely. `SET LOCAL` scopes the
    timeout to this transaction only — it never leaks to any later
    migration step or caller.

    The `oco_pair_id` self-referencing FK is added separately via a
    `pg_constraint`-guarded `DO $$ ... $$` block (`ADD CONSTRAINT` has no
    `IF NOT EXISTS` clause) and marked `NOT VALID` so it never has to scan/
    lock the whole (potentially large) existing `algo_orders` table — a
    future background `VALIDATE CONSTRAINT` pass can upgrade it later.

    Indexes on the new columns are deliberately NOT created here — see
    `_migrate_algo_orders_sprint1a_indexes_concurrent()`, which MUST run
    via a separate AUTOCOMMIT connection OUTSIDE this transaction entirely
    (Postgres hard-errors on `CREATE INDEX CONCURRENTLY` inside a
    transaction block, which would abort this whole transaction — not just
    the index — and crash every migration step still queued behind it in
    `init_db()`).
    """
    from sqlalchemy import text
    await conn.execute(text("SET LOCAL lock_timeout = '5s'"))
    for stmt in (
        "ALTER TABLE algo_orders ADD COLUMN IF NOT EXISTS source VARCHAR(32)",
        "ALTER TABLE algo_orders ADD COLUMN IF NOT EXISTS chase_session_id VARCHAR(36)",
        "ALTER TABLE algo_orders ADD COLUMN IF NOT EXISTS oco_pair_id INTEGER",
        "ALTER TABLE algo_orders ADD COLUMN IF NOT EXISTS algo_id VARCHAR(32)",
        "ALTER TABLE algo_order_events ADD COLUMN IF NOT EXISTS "
        "broker_order_id_at_event VARCHAR(32)",
    ):
        await conn.execute(text(stmt))
    await conn.execute(text("""
        DO $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM pg_constraint WHERE conname = 'fk_algo_orders_oco_pair_id'
            ) THEN
                ALTER TABLE algo_orders
                    ADD CONSTRAINT fk_algo_orders_oco_pair_id
                    FOREIGN KEY (oco_pair_id) REFERENCES algo_orders (id)
                    ON DELETE SET NULL
                    NOT VALID;
            END IF;
        END $$;
    """))


async def _migrate_algo_orders_mcp_request_id(conn) -> None:
    """Additive migration — `algo_orders.mcp_request_id` (MCP audit-to-order
    linkage). Mirrors `_migrate_algo_orders_sprint1a_columns`'s exact
    pattern: runs inside init_db's normal `engine.begin()` transaction,
    `SET LOCAL lock_timeout` bounds how long this can wait behind any
    in-flight row lock, plain `ADD COLUMN IF NOT EXISTS` (nullable, no
    default, no backfill) so it's a no-op on an already-migrated DB and
    safe on a fresh one. No index — this column is looked up from the
    mcp_audit side (by request_id), not queried by algo_orders scans."""
    from sqlalchemy import text
    await conn.execute(text("SET LOCAL lock_timeout = '5s'"))
    await conn.execute(text(
        "ALTER TABLE algo_orders ADD COLUMN IF NOT EXISTS "
        "mcp_request_id VARCHAR(32)"
    ))


async def _migrate_mode_session_linkage_columns(conn) -> None:
    """Additive migration — `algo_orders.session_id` / `agent_events.
    session_id` (Sprint 22a — the new `mode_sessions` history table).

    The `mode_sessions` TABLE ITSELF needs no migration here: it's a
    brand-new `Base` subclass, so `_migrate_create_tables()` (which MUST
    run, and does run, before this function in `init_db`'s call list)
    already creates it via `Base.metadata.create_all(checkfirst=True)` —
    both on a fresh DB and on an existing one that has never seen this
    table before. These two `ALTER TABLE`s only need to add the new FK
    column to the two PRE-EXISTING tables `create_all`'s `checkfirst=True`
    will never touch again once they already exist.

    Mirrors `_migrate_algo_orders_mcp_request_id`'s exact pattern: runs
    inside init_db's normal `engine.begin()` transaction, `SET LOCAL
    lock_timeout` bounds how long this can wait behind any in-flight row
    lock, plain `ADD COLUMN IF NOT EXISTS` (nullable, no default, no
    backfill) so it's a no-op on an already-migrated DB and safe on a
    fresh one (where `create_all` already created both columns — with
    their FK — as part of the table itself, making the `ADD COLUMN`
    below a genuine no-op there too). The two indexes are added the same
    idempotent way; `mapped_column(..., index=True)` only emits them via
    `create_all` on a table `create_all` is actually creating fresh."""
    from sqlalchemy import text
    await conn.execute(text("SET LOCAL lock_timeout = '5s'"))
    await conn.execute(text(
        "ALTER TABLE algo_orders ADD COLUMN IF NOT EXISTS "
        "session_id INTEGER REFERENCES mode_sessions(id) ON DELETE SET NULL"
    ))
    await conn.execute(text(
        "CREATE INDEX IF NOT EXISTS ix_algo_orders_session_id "
        "ON algo_orders(session_id)"
    ))
    await conn.execute(text(
        "ALTER TABLE agent_events ADD COLUMN IF NOT EXISTS "
        "session_id INTEGER REFERENCES mode_sessions(id) ON DELETE SET NULL"
    ))
    await conn.execute(text(
        "CREATE INDEX IF NOT EXISTS ix_agent_events_session_id "
        "ON agent_events(session_id)"
    ))


async def _migrate_mode_sessions_start_params(conn) -> None:
    """Additive migration — `mode_sessions.start_params` (Sprint 22b —
    stores the full `SimDriver.start()` / `ReplayDriver.start()` kwargs
    a session was launched with, so a past sim/replay session can be
    re-run via `POST /api/admin/execution/sessions/{id}/replay`).

    Mirrors `_migrate_mode_session_linkage_columns`'s exact pattern:
    runs inside init_db's normal `engine.begin()` transaction, `SET
    LOCAL lock_timeout` bounds how long this can wait behind any
    in-flight row lock, plain `ADD COLUMN IF NOT EXISTS` (nullable
    JSONB, no default, no backfill) so it's a no-op on an
    already-migrated DB and safe on a fresh one (where `create_all`
    already created this column as part of the table itself, via the
    `ModeSession.start_params` mapped_column added in the same sprint —
    same "no-op there too" reasoning that migration's own docstring
    gives for its two columns)."""
    from sqlalchemy import text
    await conn.execute(text("SET LOCAL lock_timeout = '5s'"))
    await conn.execute(text(
        "ALTER TABLE mode_sessions ADD COLUMN IF NOT EXISTS "
        "start_params JSONB"
    ))


async def _migrate_mode_sessions_summary(conn) -> None:
    """Additive migration — `mode_sessions.summary` (Sprint 27 — stores
    the driver's own end-of-run P&L summary, computed by `backend.api.
    algo.mode_session_summary.compute_session_summary()` and stamped at
    session-close time, so a past sim/replay session's summary survives
    after the run ends rather than only existing in a live response).

    Mirrors `_migrate_mode_sessions_start_params`'s exact pattern: runs
    inside init_db's normal `engine.begin()` transaction, `SET LOCAL
    lock_timeout` bounds how long this can wait behind any in-flight row
    lock, plain `ADD COLUMN IF NOT EXISTS` (nullable JSONB, no default,
    no backfill) so it's a no-op on an already-migrated DB and safe on a
    fresh one (where `create_all` already created this column as part of
    the table itself, via the `ModeSession.summary` mapped_column added
    in the same sprint)."""
    from sqlalchemy import text
    await conn.execute(text("SET LOCAL lock_timeout = '5s'"))
    await conn.execute(text(
        "ALTER TABLE mode_sessions ADD COLUMN IF NOT EXISTS "
        "summary JSONB"
    ))
