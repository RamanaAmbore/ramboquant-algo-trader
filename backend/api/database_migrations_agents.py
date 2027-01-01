"""Agents-table and later schema migrations split out of `database.py`
(no behaviour change); see `database_migrations.py` for the first half."""
from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger("backend.api.database")


async def _migrate_agents_cli_source(conn) -> None:
    """Additive migration — `agents.cli_source` (Sprint 1 of the CLI/text
    grammar agent-authoring effort). Mirrors
    `_migrate_algo_orders_mcp_request_id`'s exact pattern: runs inside
    init_db's normal `engine.begin()` transaction, `SET LOCAL lock_timeout`
    bounds how long this can wait behind any in-flight row lock on
    `agents`, plain `ADD COLUMN IF NOT EXISTS` (nullable TEXT, no default,
    no backfill) so it's a no-op on an already-migrated DB and safe on a
    fresh one. No index — this column is provenance/display-only, never
    queried by WHERE clause."""
    from sqlalchemy import text
    await conn.execute(text("SET LOCAL lock_timeout = '5s'"))
    await conn.execute(text(
        "ALTER TABLE agents ADD COLUMN IF NOT EXISTS cli_source TEXT"
    ))


async def _migrate_agents_group_name(conn) -> None:
    """Additive migration — `agents.group_name` (Sprint 7 of the CLI/text
    grammar agent-authoring effort, `#group=...` directive). Mirrors
    `_migrate_agents_cli_source`'s exact pattern: runs inside init_db's
    normal `engine.begin()` transaction, `SET LOCAL lock_timeout` bounds
    how long this can wait behind any in-flight row lock on `agents`,
    plain `ADD COLUMN IF NOT EXISTS` (nullable VARCHAR(64), no default,
    no backfill) so it's a no-op on an already-migrated DB and safe on a
    fresh one. No index — organisational/display metadata only, never
    queried by WHERE clause (unlike `topic`, which drives real
    execution-time tier suppression and must never be confused with
    this column)."""
    from sqlalchemy import text
    await conn.execute(text("SET LOCAL lock_timeout = '5s'"))
    await conn.execute(text(
        "ALTER TABLE agents ADD COLUMN IF NOT EXISTS group_name VARCHAR(64)"
    ))


async def _migrate_agents_given(conn) -> None:
    """Additive migration — `agents.given` (RamboQL Part 2, GIVEN
    server-evaluated bindings). Mirrors `_migrate_agents_cli_source`'s
    exact pattern: runs inside init_db's normal `engine.begin()`
    transaction, `SET LOCAL lock_timeout` bounds how long this can wait
    behind any in-flight row lock on `agents`, plain `ADD COLUMN IF NOT
    EXISTS` (nullable JSONB, no default at the DDL level — the ORM
    column itself defaults to `[]` on insert) so it's a no-op on an
    already-migrated DB and safe on a fresh one. No index — never
    queried by WHERE clause, only read per-row by
    `agent_engine._cycle_evaluate_given_bindings()`."""
    from sqlalchemy import text
    await conn.execute(text("SET LOCAL lock_timeout = '5s'"))
    await conn.execute(text(
        "ALTER TABLE agents ADD COLUMN IF NOT EXISTS given JSONB"
    ))


async def _migrate_agents_preamble(conn) -> None:
    """Additive migration — `agents.preamble` + `agents.preamble_fired_at`
    (grammar-unification plan, Design item 0/2). Mirrors
    `_migrate_agents_given`'s exact pattern: runs inside init_db's normal
    `engine.begin()` transaction, `SET LOCAL lock_timeout` bounds how
    long this can wait behind any in-flight row lock on `agents`, plain
    `ADD COLUMN IF NOT EXISTS` (nullable, no default at the DDL level) so
    it's a no-op on an already-migrated DB and safe on a fresh one. No
    index on either column — `preamble` is never queried by WHERE
    clause, only read per-row by `agent_engine._cycle_run_preamble()`;
    `preamble_fired_at` is only ever compared against a single row's own
    id in the atomic claim UPDATE (`agent_engine._cycle_claim_preamble_
    activation()`), never scanned."""
    from sqlalchemy import text
    await conn.execute(text("SET LOCAL lock_timeout = '5s'"))
    await conn.execute(text(
        "ALTER TABLE agents ADD COLUMN IF NOT EXISTS preamble JSONB"
    ))
    await conn.execute(text(
        "ALTER TABLE agents ADD COLUMN IF NOT EXISTS preamble_fired_at TIMESTAMPTZ"
    ))


async def _migrate_agents_preamble_alert_cooldown(conn) -> None:
    """Additive migration — `agents.preamble_alert_last_fired_at`
    (grammar-unification plan, Design item 2 — windowed cooldown gate
    for preamble `alert`/non-debug `log` entries, separate from the
    once-per-activation `preamble_fired_at` column above — see
    `Agent.preamble_alert_last_fired_at`'s own model-column comment for
    why these are two distinct columns rather than one shared field).
    Same pattern as `_migrate_agents_preamble`: `SET LOCAL lock_timeout`,
    plain nullable `ADD COLUMN IF NOT EXISTS`, no index (only ever
    compared against a single row's own id in the windowed claim
    UPDATE, never scanned)."""
    from sqlalchemy import text
    await conn.execute(text("SET LOCAL lock_timeout = '5s'"))
    await conn.execute(text(
        "ALTER TABLE agents ADD COLUMN IF NOT EXISTS preamble_alert_last_fired_at TIMESTAMPTZ"
    ))


async def _migrate_agents_has_explicit_alert(conn) -> None:
    """Additive migration — `agents.has_explicit_alert` (grammar-
    unification plan, Design item 0.C). Unlike every other migration in
    this file, this column is `NOT NULL` with no nullable grace period
    — every pre-existing row must read back `False`, never `NULL`
    (ambiguous tri-state would defeat the whole point of a boolean
    discriminator). `DEFAULT false` is required at the DDL level for
    exactly that reason: a plain `ADD COLUMN ... NOT NULL` with no
    default would fail outright against an already-populated `agents`
    table (Postgres has no value to backfill existing rows with
    otherwise). `SET LOCAL lock_timeout` bounds how long this can wait
    behind any in-flight row lock, same as every other migration here.
    No index — never queried by WHERE clause, only read per-row by
    `agent_engine._ae_dispatch_survivor_entry()`."""
    from sqlalchemy import text
    await conn.execute(text("SET LOCAL lock_timeout = '5s'"))
    await conn.execute(text(
        "ALTER TABLE agents ADD COLUMN IF NOT EXISTS has_explicit_alert "
        "BOOLEAN NOT NULL DEFAULT false"
    ))


async def _migrate_agents_seed_spec_hash(conn) -> None:
    """Additive migration — `agents.seed_spec_hash` (2026-10 fix for
    `seed_action()` silently overwriting an operator's UI edit to a
    seeded `kind='event'` agent on the next `SEED_VERSION` bump — see
    `Agent.seed_spec_hash`'s own model-column comment for the full
    mechanism). Nullable, no default — every pre-existing row reads back
    `NULL`, which `seed_action()` treats as "no seed-write history to
    compare against" (safe to update, identical to today's pre-fix
    behavior for legacy data; only rows seeded AFTER this column exists
    get the new protection). Same pattern as every other migration here:
    `SET LOCAL lock_timeout` bounds how long this can wait behind any
    in-flight row lock, plain `ADD COLUMN IF NOT EXISTS` so it's a no-op
    on an already-migrated DB. No index — only ever compared against a
    single row's own freshly-read `conditions`/`events`/`actions`,
    never scanned by WHERE clause."""
    from sqlalchemy import text
    await conn.execute(text("SET LOCAL lock_timeout = '5s'"))
    await conn.execute(text(
        "ALTER TABLE agents ADD COLUMN IF NOT EXISTS seed_spec_hash VARCHAR(64)"
    ))


async def _migrate_agents_priority(conn) -> None:
    """Additive migration — `agents.priority` (2026-10 routing-tree plan,
    see `Agent.priority`'s own model-column comment for why this is a
    distinct column from `tier`). Same pattern as every other migration
    here: `SET LOCAL lock_timeout` bounds how long this can wait behind
    any in-flight row lock on `agents`, plain `ADD COLUMN IF NOT EXISTS`
    (nullable VARCHAR(16), no default) so it's a no-op on an
    already-migrated DB and safe on a fresh one. No index — only ever
    read per-row by `alert_routing.py`'s resolver, never scanned by
    WHERE clause."""
    from sqlalchemy import text
    await conn.execute(text("SET LOCAL lock_timeout = '5s'"))
    await conn.execute(text(
        "ALTER TABLE agents ADD COLUMN IF NOT EXISTS priority VARCHAR(16)"
    ))


async def _migrate_agents_run_priority(conn) -> None:
    """Additive migration: `agents.run_priority` (#197, run order 1..9,
    default 5). NOT NULL with a DDL default so existing rows read 5; the
    check is inline so a re-run skips it together with the column."""
    from sqlalchemy import text
    await conn.execute(text("SET LOCAL lock_timeout = '5s'"))
    await conn.execute(text(
        "ALTER TABLE agents ADD COLUMN IF NOT EXISTS run_priority "
        "SMALLINT NOT NULL DEFAULT 5 "
        "CONSTRAINT ck_agents_run_priority CHECK (run_priority BETWEEN 1 AND 9)"
    ))


async def _migrate_agents_order_class(conn) -> None:
    """Additive migration: `agents.order_class` (#224), nullable; the built-in
    seed fills it."""
    from sqlalchemy import text
    await conn.execute(text("SET LOCAL lock_timeout = '5s'"))
    await conn.execute(text(
        "ALTER TABLE agents ADD COLUMN IF NOT EXISTS order_class VARCHAR(16)"))


async def _migrate_agents_require_release(conn) -> None:
    """Additive migration — `agents.require_release` + `agents.
    release_timeout_minutes` (Sprint 3, auto-close-short-option plan —
    generic per-agent hold/release infra). Same pattern as every other
    migration here: `SET LOCAL lock_timeout` bounds how long this can
    wait behind any in-flight row lock on `agents`. `require_release`
    is `NOT NULL` with a DDL-level `DEFAULT false` (same reasoning as
    `has_explicit_alert` — a boolean safety switch must never read back
    an ambiguous `NULL`); `release_timeout_minutes` is a plain nullable
    `INTEGER` with no default, matching `priority`'s convention — `None`
    is itself the meaningful "never auto-releases" value. No index on
    either column — both are read per-row only (`_dispatch_live_action`'s
    hold check, the auto-release scan in `background.py`), never
    scanned by a `WHERE` clause."""
    from sqlalchemy import text
    await conn.execute(text("SET LOCAL lock_timeout = '5s'"))
    await conn.execute(text(
        "ALTER TABLE agents ADD COLUMN IF NOT EXISTS require_release "
        "BOOLEAN NOT NULL DEFAULT false"
    ))
    await conn.execute(text(
        "ALTER TABLE agents ADD COLUMN IF NOT EXISTS release_timeout_minutes INTEGER"
    ))


async def _migrate_agents_events_operator_edited(conn) -> None:
    """Additive migration — `agents.events_operator_edited` (audit
    finding #8, 2026-11-24). Same `SET LOCAL lock_timeout` pattern as
    every other migration here. `NOT NULL DEFAULT false` for the same
    reason `require_release` has one — every pre-existing row reads
    back `False` (additive-sync keeps running for it, unchanged
    behaviour), never an ambiguous `NULL`."""
    from sqlalchemy import text
    await conn.execute(text("SET LOCAL lock_timeout = '5s'"))
    await conn.execute(text(
        "ALTER TABLE agents ADD COLUMN IF NOT EXISTS events_operator_edited "
        "BOOLEAN NOT NULL DEFAULT false"
    ))


async def _migrate_agents_strip_notify_from_actions(conn) -> None:
    """One-time data normalization — strips the retired `notify` sibling
    key from every entry of every `agents.actions` AND `agents.preamble`
    JSONB array (2026-11 channel-authoring retirement: the
    `notify=[...]` action-call param is removed with no replacement;
    see `actions.py`'s former "Part B" block and
    `routes/agents.py:_age_validate_action_entries`'s rejection of a
    `notify` key on any future save).

    2026-11-08 audit fix (item 9) — the original version of this
    migration only covered `actions`. `preamble` (a saved cycle-agent's
    unconditional-or-cooldown-gated statement list, see the
    "Saved cycle-agent preamble" design entry) carries the SAME shared
    statement vocabulary a DO-clause action does, so a hand-authored or
    API/MCP-written `notify=[...]` call could just as easily have landed
    there. The original fix's own live DB check (confirmed zero `actions`
    rows affected) was not re-run against `preamble` specifically for
    this follow-up — this closes the gap structurally for the future,
    not a claim that live `preamble` data was re-verified clean.

    Pure SQL, not a Python row-by-row rewrite — unlike a hypothetical
    sibling migration that also touched `conditions`/`events`/`actions`
    content covered by `event_agents.compute_seed_spec_hash()`, `notify`
    was NEVER part of any seeded agent's own actions (no `SEEDED_AGENTS`
    spec in `event_agents.py`, nor any `BUILTIN_AGENTS` spec in
    `agent_engine.py`, ever declares one — confirmed by grep before
    writing this migration) — `notify` only ever appeared on an
    operator-authored cycle agent's own DO-clause action. Stripping it
    therefore can never touch a seeded row's `seed_spec_hash` baseline
    (the hash covers `conditions`/`events`/`actions`), so no companion
    hash-recompute step is needed here, unlike a migration that touched
    seeded content.

    Idempotent: the `WHERE EXISTS (...)` guard only matches a row that
    actually still has a `notify` key on some object element of
    `actions`/`preamble`, so a re-run (next boot) is a no-op UPDATE of
    zero rows. `jsonb_typeof(elem) = 'object'` guards the
    `elem - 'notify'` subtraction — entries are always objects by
    construction (`_age_validate_action_entries` requires `{"type":
    ..., "params": {...}}`), but the CASE keeps a malformed non-object
    element (if one ever existed) untouched rather than raising.
    `actions`/`preamble` are both ORDERED lists (an agent's own
    execution order), so the rebuild uses `WITH ORDINALITY` +
    `jsonb_agg(... ORDER BY ord)` to make that order explicit and
    guaranteed, rather than relying on `jsonb_array_elements()`'s own
    (today incidentally stable, but unspecified) iteration order.
    `SET LOCAL lock_timeout` bounds how long this can wait behind any
    in-flight row lock on `agents`, same pattern as every other
    migration here. The two columns are stripped via two independent
    `UPDATE` statements rather than one combined query, since a row can
    have either column `NULL` independently of the other (`preamble`
    is optional; a non-persistent/dry-run agent may carry no `preamble`
    at all) — a single combined `WHERE` would need to handle every
    `(actions NULL/preamble NULL)` combination, more complex for no
    benefit over two simple, independently idempotent statements.
    """
    from sqlalchemy import text
    await conn.execute(text("SET LOCAL lock_timeout = '5s'"))
    await conn.execute(text("""
        UPDATE agents
        SET    actions = (
            SELECT COALESCE(
                jsonb_agg(
                    CASE WHEN jsonb_typeof(elem) = 'object'
                         THEN elem - 'notify'
                         ELSE elem
                    END
                    ORDER BY ord
                ),
                '[]'::jsonb
            )
            FROM jsonb_array_elements(actions) WITH ORDINALITY AS t(elem, ord)
        )
        WHERE  actions IS NOT NULL
          AND  jsonb_typeof(actions) = 'array'
          AND  EXISTS (
                SELECT 1 FROM jsonb_array_elements(actions) AS e
                WHERE jsonb_typeof(e) = 'object' AND e ? 'notify'
          )
    """))
    await conn.execute(text("""
        UPDATE agents
        SET    preamble = (
            SELECT COALESCE(
                jsonb_agg(
                    CASE WHEN jsonb_typeof(elem) = 'object'
                         THEN elem - 'notify'
                         ELSE elem
                    END
                    ORDER BY ord
                ),
                '[]'::jsonb
            )
            FROM jsonb_array_elements(preamble) WITH ORDINALITY AS t(elem, ord)
        )
        WHERE  preamble IS NOT NULL
          AND  jsonb_typeof(preamble) = 'array'
          AND  EXISTS (
                SELECT 1 FROM jsonb_array_elements(preamble) AS e
                WHERE jsonb_typeof(e) = 'object' AND e ? 'notify'
          )
    """))


async def _migrate_agents_owner_user_id(conn) -> None:
    """Additive migration — `agents.owner_user_id` (Wave 1/W5 RBAC fix,
    2026-12-06 — `update_agent`/`activate_agent`/`deactivate_agent`/
    `delete_agent` had no ownership check at all, so any `trader` could
    mutate ANY agent, including a built-in risk guard). Mirrors
    `Strategy.owner_user_id`'s exact column shape: nullable INTEGER FK
    to `users.id`, `ON DELETE SET NULL`, indexed (the ownership-gate
    lookup in `routes/agents.py:_age_check_mutation_auth` filters by it
    on every mutating call).

    Backfill semantic, explicitly chosen (no backfill is performed —
    every pre-existing row is left `owner_user_id = NULL`): a `trader`
    caller is REFUSED on a NULL-owner row, exactly as if it were owned
    by a different trader. This is the SAFER of the two options the
    plan called out — the alternative ("any trader may still touch an
    unowned legacy row") would let a trader freely rewrite every
    pre-migration row, which includes every seeded BUILTIN loss-guard /
    expiry-auto-close agent (none of those are ever backfilled with an
    owner — see `routes/agents.py`'s create path and this column's own
    model-comment in `models.py`). Only `designated` can touch an
    unowned, non-builtin row; `risk`/`designated` can additionally
    DEACTIVATE (never edit/activate/delete) any row regardless of this
    column via the separate `disable_any_agent` capability.

    `SET LOCAL lock_timeout` bounds how long this can wait behind any
    in-flight row lock on `agents`, same pattern as every other
    migration here. Plain `ADD COLUMN IF NOT EXISTS` (no DDL-level
    default — NULL is the intended value for every existing row, not a
    placeholder to be superseded) so this is a no-op on an
    already-migrated DB, and a true no-op on a fresh DB too (where
    `_migrate_create_tables`'s `metadata.create_all` already created
    the column straight from the ORM model)."""
    from sqlalchemy import text
    await conn.execute(text("SET LOCAL lock_timeout = '5s'"))
    await conn.execute(text(
        "ALTER TABLE agents ADD COLUMN IF NOT EXISTS owner_user_id INTEGER "
        "REFERENCES users(id) ON DELETE SET NULL"
    ))
    await conn.execute(text(
        "CREATE INDEX IF NOT EXISTS ix_agents_owner_user_id "
        "ON agents (owner_user_id)"
    ))


# `_migrate_agents_bracket_columns` removed (Bracket/Template-GTT
# removal, T3.6, 2026-11) — it added `agents.legacy_template_id` +
# `agents.bracket_config`, both dropped by
# `_migrate_drop_order_templates_and_bracket_columns` below, plus a FK
# constraint referencing `order_templates(id)`, a table also dropped
# there. Leaving this function in place would have silently RE-ADDED
# both columns on every future boot (its `ADD COLUMN IF NOT EXISTS`
# only guards against re-adding an already-present column, not against
# recreating a column this project has deliberately removed), and its
# FK-ADD statement would raise outright once `order_templates` is gone.
#
# `_migrate_order_templates_group_and_tags` removed (Bracket/
# Template-GTT removal, T3.6, 2026-11) — it added columns to
# `order_templates`, which no longer exists. Same "ALTER TABLE ...
# ADD COLUMN IF NOT EXISTS raises against a dropped table" hazard as
# `_migrate_order_templates_wing_max_spread_pct` above.
