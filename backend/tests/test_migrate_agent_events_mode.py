"""
Tests for `_migrate_agent_events_mode` — Sprint 18 (D5), the one-shot
add of `agent_events.mode` + sim-row backfill.

Mirrors the `_FakeTxConn` statement-shape convention
`test_migrate_drop_position_pairs.py`/`test_migrate_agents_strip_notify.py`
already use for every other migration in `database.py` — this codebase's
migration tests assert on the SQL text and call-ordering, never against
a real Postgres connection (Postgres-only syntax like `ADD COLUMN IF NOT
EXISTS` cannot run on the sqlite test DB).

Covers:
  1. Statement shape — exactly two statements: the idempotent
     `ADD COLUMN IF NOT EXISTS` and the sim-row backfill `UPDATE`.
  2. Idempotent on a second run (statement text is identical both
     times — `ADD COLUMN IF NOT EXISTS` makes the add a no-op, and the
     backfill's own `WHERE mode IS NULL` guard makes a second run match
     zero real rows against a real DB, even though this fake connection
     can't prove the zero-rows-matched part itself).
  3. `init_db()` calls it inside the `engine.begin()` transactional
     block, right after `_migrate_agent_events_rename(conn)` and before
     `_migrate_agents_columns(conn)`.
  4. Backfill-semantics documentation check — the UPDATE only ever sets
     `mode='sim'` for a `sim_mode=True` row, never touches a
     `sim_mode=False` row (NULL stays NULL, per D5's literal spec and
     `events._log_event()`'s own coalesce-to-'live' read-side
     contract).
"""

from __future__ import annotations

import asyncio
import inspect

import backend.api.database as dbmod


class _FakeResult:
    def fetchone(self): return None
    def fetchall(self): return []
    def scalar(self): return None
    def scalar_one_or_none(self): return None
    def all(self): return []
    def first(self): return None
    def scalars(self): return self
    def __iter__(self): return iter(())


class _FakeTxConn:
    def __init__(self):
        self.executed: list[str] = []

    async def execute(self, stmt, *a, **k):
        self.executed.append(str(stmt))
        return _FakeResult()

    async def run_sync(self, fn, *a, **k):
        return None


def test_migrate_agent_events_mode_statement_shape():
    conn = _FakeTxConn()
    asyncio.run(dbmod._migrate_agent_events_mode(conn))

    assert len(conn.executed) == 2, (
        f"Expected exactly 2 statements (ADD COLUMN + backfill UPDATE), "
        f"got {len(conn.executed)}: {conn.executed}"
    )
    joined = "\n".join(conn.executed)
    assert "ALTER TABLE agent_events" in joined
    assert "ADD COLUMN IF NOT EXISTS mode VARCHAR(8)" in joined
    assert "UPDATE agent_events" in joined
    assert "SET mode = 'sim'" in joined
    assert "WHERE sim_mode" in joined
    assert "mode IS NULL" in joined


def test_migrate_agent_events_mode_never_backfills_a_false_sim_mode_row():
    """The backfill UPDATE's own WHERE clause is `sim_mode AND mode IS
    NULL` — it can never touch a `sim_mode=False` row, matching D5's
    explicit "NULL stays NULL for a non-sim row" decision (see this
    migration's own docstring and `AgentEvent.mode`'s column comment in
    backend/api/models.py)."""
    conn = _FakeTxConn()
    asyncio.run(dbmod._migrate_agent_events_mode(conn))
    update_stmt = next(s for s in conn.executed if s.strip().upper().startswith("UPDATE"))
    assert "sim_mode" in update_stmt
    assert "mode IS NULL" in update_stmt
    # Never a backfill to "live" anywhere in this migration.
    assert "'live'" not in update_stmt


def test_migrate_agent_events_mode_is_idempotent_statement_wise():
    """Calling it twice (simulating two startups) never raises, and
    issues the exact same (WHERE-guarded, hence idempotent at the data
    level) statements both times."""
    conn = _FakeTxConn()
    asyncio.run(dbmod._migrate_agent_events_mode(conn))
    first_run = list(conn.executed)

    conn2 = _FakeTxConn()
    asyncio.run(dbmod._migrate_agent_events_mode(conn2))
    second_run = list(conn2.executed)

    assert first_run == second_run, (
        "A second run must issue byte-identical statements — the "
        "idempotency guarantee is in the SQL's own WHERE clauses "
        "(ADD COLUMN IF NOT EXISTS + mode IS NULL), not in this "
        "function skipping work on a repeat call."
    )


def test_migrate_agent_events_mode_wired_into_init_db_sequence():
    """`init_db()` calls `_migrate_agent_events_mode(conn)` right after
    `_migrate_agent_events_rename(conn)` and before
    `_migrate_agents_columns(conn)` — same transactional block, correct
    position relative to the sibling agent_events migration."""
    src = inspect.getsource(dbmod.migrate_schema)
    rename_idx = src.index("_migrate_agent_events_rename(conn)")
    mode_idx = src.index("_migrate_agent_events_mode(conn)")
    columns_idx = src.index("_migrate_agents_columns(conn)")
    assert rename_idx < mode_idx < columns_idx, (
        "Expected call order: _migrate_agent_events_rename -> "
        "_migrate_agent_events_mode -> _migrate_agents_columns"
    )
