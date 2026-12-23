"""LIVE test: the Bracket/Template drop migration against a real scratch Postgres.

Moved out of test_bracket_removal_t3_6.py. It needs a Postgres reachable on
127.0.0.1:5432 (OS-user trust/peer auth) and creates + drops its OWN throwaway
database, never touching dev/prod. The default (DB-less) pytest run cannot
collect it; the migration's SQL and call ordering stay covered offline by the
_FakeTxConn tests in test_bracket_removal_t3_6.py.

Run explicitly:
    venv/bin/pytest backend/tests/live/live_bracket_drop_migration.py -v
"""
import pytest

# ═══════════════════════════════════════════════════════════════════════
# 11c. database.py — real scratch-Postgres integration test
#
# Skipped (not failed) when no local Postgres is reachable — this is a
# genuine integration test, not a unit test, and this project's test
# suite otherwise never requires a live Postgres (every other `_migrate_*`
# test in this codebase uses the _FakeTxConn pattern above). Creates and
# drops its OWN throwaway scratch database — never touches dev/prod.
# ═══════════════════════════════════════════════════════════════════════

def _pg_scratch_dsn_sync() -> "str | None":
    """Best-effort local-Postgres probe via the OS user's own peer/trust
    auth (same convention the local psql client already uses on this
    machine) — returns None (never raises) when unreachable, so the
    gated test below can skip cleanly instead of failing in an
    environment with no local Postgres."""
    import getpass
    import socket
    try:
        sock = socket.create_connection(("127.0.0.1", 5432), timeout=1)
        sock.close()
    except OSError:
        return None
    return f"postgresql://{getpass.getuser()}@127.0.0.1:5432/postgres"


@pytest.mark.asyncio
async def test_drop_migration_real_postgres_scratch_db():
    try:
        import asyncpg
    except ImportError:
        pytest.skip("asyncpg not installed")

    base_dsn = _pg_scratch_dsn_sync()
    if base_dsn is None:
        pytest.skip("no local Postgres reachable on 127.0.0.1:5432")

    import uuid
    scratch_name = f"ramboq_t36_scratch_{uuid.uuid4().hex[:12]}"

    try:
        admin_conn = await asyncpg.connect(base_dsn)
    except Exception as e:
        pytest.skip(f"could not connect to local Postgres: {e}")

    try:
        await admin_conn.execute(f'CREATE DATABASE "{scratch_name}"')
    finally:
        await admin_conn.close()

    scratch_dsn = base_dsn.rsplit("/", 1)[0] + f"/{scratch_name}"
    try:
        conn = await asyncpg.connect(scratch_dsn)
        try:
            # Build the OLD schema this migration is meant to tear down:
            # order_templates + the 6 AlgoOrder/Agent columns + both FKs.
            await conn.execute("""
                CREATE TABLE order_templates (
                    id SERIAL PRIMARY KEY,
                    name VARCHAR(128) NOT NULL
                )
            """)
            await conn.execute("""
                CREATE TABLE algo_orders (
                    id SERIAL PRIMARY KEY,
                    hold_json TEXT,
                    superseded_broker_order_ids_json TEXT,
                    template_id INTEGER REFERENCES order_templates(id) ON DELETE SET NULL,
                    attached_gtts_json TEXT,
                    template_overrides_json TEXT,
                    template_hold_override BOOLEAN
                )
            """)
            await conn.execute("""
                CREATE TABLE agents (
                    id SERIAL PRIMARY KEY,
                    legacy_template_id INTEGER UNIQUE
                        REFERENCES order_templates(id) ON DELETE SET NULL,
                    bracket_config JSONB
                )
            """)
            # Seed one row in each to prove DROP COLUMN survives real data.
            tid = await conn.fetchval(
                "INSERT INTO order_templates (name) VALUES ('default-bull') RETURNING id"
            )
            await conn.execute(
                "INSERT INTO algo_orders (template_id, attached_gtts_json, hold_json) "
                "VALUES ($1, '[]', NULL)", tid,
            )
            await conn.execute(
                "INSERT INTO agents (legacy_template_id, bracket_config) VALUES ($1, '{}')",
                tid,
            )

            import backend.api.database as dbmod

            class _RealConnAdapter:
                """Thin async-SQLAlchemy-text-shaped adapter over a raw
                asyncpg connection, matching the `conn.execute(text(...))`
                call shape `_migrate_drop_order_templates_and_bracket_
                columns` uses — enough to drive the real function against
                a real database without pulling in the full SQLAlchemy
                async engine for one test."""
                def __init__(self, raw):
                    self._raw = raw

                async def execute(self, stmt, *a, **k):
                    return await self._raw.execute(str(stmt))

            adapter = _RealConnAdapter(conn)

            # Run it TWICE — proves idempotency against a real database,
            # not just the fake-conn statement recorder above.
            await dbmod._migrate_drop_order_templates_and_bracket_columns(adapter)
            await dbmod._migrate_drop_order_templates_and_bracket_columns(adapter)

            table_exists = await conn.fetchval(
                "SELECT EXISTS (SELECT 1 FROM information_schema.tables "
                "WHERE table_name = 'order_templates')"
            )
            assert table_exists is False

            for table, col in (
                ("algo_orders", "template_id"),
                ("algo_orders", "attached_gtts_json"),
                ("algo_orders", "template_overrides_json"),
                ("algo_orders", "template_hold_override"),
                ("agents", "legacy_template_id"),
                ("agents", "bracket_config"),
            ):
                exists = await conn.fetchval(
                    "SELECT EXISTS (SELECT 1 FROM information_schema.columns "
                    "WHERE table_name = $1 AND column_name = $2)", table, col,
                )
                assert exists is False, f"{table}.{col} still exists after the drop"

            # hold_json / superseded_broker_order_ids_json must survive,
            # with the row's own data intact (DROP COLUMN on siblings
            # must never touch an unrelated column's data).
            for table, col in (
                ("algo_orders", "hold_json"),
                ("algo_orders", "superseded_broker_order_ids_json"),
            ):
                exists = await conn.fetchval(
                    "SELECT EXISTS (SELECT 1 FROM information_schema.columns "
                    "WHERE table_name = $1 AND column_name = $2)", table, col,
                )
                assert exists is True, f"{table}.{col} must survive the drop"

            remaining_row_count = await conn.fetchval("SELECT count(*) FROM algo_orders")
            assert remaining_row_count == 1, (
                "dropping columns must not delete the row itself"
            )
        finally:
            await conn.close()
    finally:
        admin_conn2 = await asyncpg.connect(base_dsn)
        try:
            await admin_conn2.execute(f'DROP DATABASE IF EXISTS "{scratch_name}"')
        finally:
            await admin_conn2.close()
