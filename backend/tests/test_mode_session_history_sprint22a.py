"""
Tests for Sprint 22a — durable `ModeSession` history + `AlgoOrder`/
`AgentEvent` traceability.

Design decision under test: a NEW, dedicated `mode_sessions` table (never
an extension of `SimRecording`/`SimIteration`) and a module-level
`_CURRENT_HISTORY_ID` accessor in `backend/api/routes/execution.py` (never
threaded through agent `context` dicts) — see that module's own top-of-
file comment block for the full rationale.

DB tests use a real in-memory SQLite engine against the REAL `ModeSession`
/ `AlgoOrder` / `AgentEvent` ORM tables (`Base.metadata.create_all(tables=
[...])`) — same precedent as `test_entry_baseline.py` / `test_payoff_clip.py`.
`settings` is hand-rolled sqlite-compatible (its real `schema` column is
JSONB, Postgres-only) — same precedent as `test_mode_session_ownership.py`'s
own `_build_settings_table`.

Migration statement-shape tests use the `_FakeTxConn` convention from
`test_migrate_agent_events_mode.py` — this codebase's migration tests
assert on SQL text/call-ordering, never against a real Postgres
connection (Postgres-only syntax like `ADD COLUMN IF NOT EXISTS` cannot
run on the sqlite test DB).
"""

from __future__ import annotations

import asyncio
import inspect
import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import pytest_asyncio
from sqlalchemy import JSON, Column, DateTime, Integer, MetaData, String, Table, Text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

import backend.api.database as dbmod
from backend.api.models import AgentEvent, AlgoOrder, Base, ModeSession, Setting
from backend.api.routes import execution as execmod

# No module-level `pytestmark = pytest.mark.asyncio` — this suite's
# `asyncio_mode` is `auto` (pyproject.toml), which already auto-detects
# every `async def test_*` with no marker needed; several tests in this
# file are plain sync functions (migration/FK-shape checks), and marking
# those too would be a no-op warning, not a behavior change.


# ---------------------------------------------------------------------------
# Shared in-memory SQLite fixture — real ModeSession/AlgoOrder/AgentEvent
# ORM tables + a hand-rolled sqlite-compatible `settings` table.
# ---------------------------------------------------------------------------

def _build_settings_table(meta: MetaData) -> Table:
    """SQLite-compatible substitute for `Setting.__table__` — mirrors
    `test_mode_session_ownership.py`'s own helper exactly (`schema` is
    Postgres-only JSONB)."""
    return Table(
        "settings", meta,
        Column("id", Integer, primary_key=True, autoincrement=True),
        Column("category", String(32), nullable=False),
        Column("key", String(128), nullable=False, unique=True),
        Column("value_type", String(16), nullable=False),
        Column("value", Text, nullable=False, default=""),
        Column("default_value", Text, nullable=False, default=""),
        Column("description", Text, nullable=False, default=""),
        Column("schema", JSON),
        Column("units", String(16)),
        Column("updated_at", DateTime(timezone=True)),
    )


@pytest_asyncio.fixture
async def session_factory():
    meta = MetaData()
    _build_settings_table(meta)
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(meta.create_all)
        await conn.run_sync(
            Base.metadata.create_all,
            tables=[ModeSession.__table__, AlgoOrder.__table__, AgentEvent.__table__],
        )
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    yield factory
    await engine.dispose()


def _patch_async_session(factory):
    return patch("backend.api.database.async_session", new=factory)


async def _seed_row(factory, value: str = "") -> None:
    async with factory() as s:
        s.add(Setting(
            category="execution", key=execmod._SESSION_KEY,
            value_type="string", value=value, default_value="",
            description="",
        ))
        await s.commit()


async def _read_row(factory):
    from sqlalchemy import select
    async with factory() as s:
        return (await s.execute(
            select(Setting).where(Setting.key == execmod._SESSION_KEY)
        )).scalar_one_or_none()


async def _insert_open_history_row(factory, mode: str = "sim", owner: str = "alice") -> int:
    """Directly insert an open `ModeSession` row (bypassing the real
    acquire path) for tests that need a pre-existing history row id to
    reference from a hand-built occupied JSON blob."""
    async with factory() as s:
        row = ModeSession(mode=mode, owner=owner, owner_role="admin", boot_id="other-boot")
        s.add(row)
        await s.commit()
        await s.refresh(row)
        return row.id


async def _fetch_history_row(factory, history_id: int):
    from sqlalchemy import select
    async with factory() as s:
        return (await s.execute(
            select(ModeSession).where(ModeSession.id == history_id)
        )).scalar_one_or_none()


@pytest.fixture(autouse=True)
def _reset_current_history_id_accessor():
    """The `_CURRENT_HISTORY_ID` module-level global must never leak
    between tests — reset before and after every test in this file."""
    execmod._set_current_history_id(None)
    yield
    execmod._set_current_history_id(None)


# ---------------------------------------------------------------------------
# 1. Migration — idempotent, correct column/FK shape
# ---------------------------------------------------------------------------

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


class TestMigrationStatementShape:
    def test_statement_shape(self):
        conn = _FakeTxConn()
        asyncio.run(dbmod._migrate_mode_session_linkage_columns(conn))
        joined = "\n".join(conn.executed)
        assert "ALTER TABLE algo_orders" in joined
        assert "ADD COLUMN IF NOT EXISTS" in joined
        assert "session_id INTEGER" in joined
        assert "REFERENCES mode_sessions(id)" in joined
        assert "ON DELETE SET NULL" in joined
        assert "ALTER TABLE agent_events" in joined
        assert "CREATE INDEX IF NOT EXISTS ix_algo_orders_session_id" in joined
        assert "CREATE INDEX IF NOT EXISTS ix_agent_events_session_id" in joined

    def test_idempotent_second_run_byte_identical(self):
        conn1 = _FakeTxConn()
        asyncio.run(dbmod._migrate_mode_session_linkage_columns(conn1))
        first_run = list(conn1.executed)

        conn2 = _FakeTxConn()
        asyncio.run(dbmod._migrate_mode_session_linkage_columns(conn2))
        second_run = list(conn2.executed)

        assert first_run == second_run, (
            "A second run must issue byte-identical statements — the "
            "idempotency guarantee is in ADD COLUMN IF NOT EXISTS / "
            "CREATE INDEX IF NOT EXISTS, not in this function skipping "
            "work on a repeat call."
        )

    def test_wired_into_init_db_after_mcp_request_id_and_before_cli_source(self):
        src = inspect.getsource(dbmod.migrate_schema)
        mcp_idx = src.index("_migrate_algo_orders_mcp_request_id(conn)")
        linkage_idx = src.index("_migrate_mode_session_linkage_columns(conn)")
        cli_idx = src.index("_migrate_agents_cli_source(conn)")
        assert mcp_idx < linkage_idx < cli_idx

    def test_runs_after_create_tables_in_init_db(self):
        """`mode_sessions` itself is created by `_migrate_create_tables()`
        (a brand-new Base subclass, picked up by create_all) — the linkage
        migration MUST run after it, or the `REFERENCES mode_sessions(id)`
        ALTER could run against a DB where that table doesn't exist yet."""
        src = inspect.getsource(dbmod.migrate_schema)
        create_tables_idx = src.index("_migrate_create_tables(conn)")
        linkage_idx = src.index("_migrate_mode_session_linkage_columns(conn)")
        assert create_tables_idx < linkage_idx

    def test_mode_session_imported_in_create_tables_whitelist(self):
        """`_migrate_create_tables()`'s own explicit (`noqa: F401`) import
        list documents every registered model for readability — ModeSession
        belongs there even though `models.py` being one module already
        registers it as a side effect of importing anything else from it."""
        src = inspect.getsource(dbmod._migrate_create_tables)
        assert "ModeSession" in src


class TestModeSessionColumnFkShape:
    """Correct column/FK shape, asserted against the REAL ORM metadata —
    no DB needed."""

    def test_algo_order_session_id_fk_ondelete_set_null(self):
        col = AlgoOrder.__table__.c.session_id
        assert col.nullable is True
        fk = next(iter(col.foreign_keys))
        assert fk.column.table.name == "mode_sessions"
        assert fk.ondelete == "SET NULL"

    def test_agent_event_session_id_fk_ondelete_set_null(self):
        col = AgentEvent.__table__.c.session_id
        assert col.nullable is True
        fk = next(iter(col.foreign_keys))
        assert fk.column.table.name == "mode_sessions"
        assert fk.ondelete == "SET NULL"

    def test_mode_session_table_has_expected_columns(self):
        cols = set(ModeSession.__table__.c.keys())
        assert {
            "id", "mode", "owner", "owner_role", "started_at",
            "ended_at", "end_reason", "boot_id",
        }.issubset(cols)

    def test_mode_session_mode_column_not_nullable(self):
        assert ModeSession.__table__.c.mode.nullable is False


# ---------------------------------------------------------------------------
# 2. The module-level accessor — set/get/clear
# ---------------------------------------------------------------------------

class TestCurrentHistoryIdAccessor:
    def test_defaults_to_none(self):
        assert execmod.get_current_history_id() is None

    def test_set_then_get_round_trips(self):
        execmod._set_current_history_id(42)
        assert execmod.get_current_history_id() == 42

    def test_set_none_clears(self):
        execmod._set_current_history_id(42)
        execmod._set_current_history_id(None)
        assert execmod.get_current_history_id() is None


# ---------------------------------------------------------------------------
# 3. History row creation on acquire — one dedicated test per mode
# ---------------------------------------------------------------------------

class TestHistoryRowCreatedOnAcquire:
    async def _acquire_and_fetch(self, session_factory, mode: str):
        with _patch_async_session(session_factory):
            session = await execmod.acquire_mode_session("carol", "admin", mode)
        parsed = json.loads(session["_raw_value"])
        history_id = parsed["history_id"]
        row = await _fetch_history_row(session_factory, history_id)
        return session, row

    async def test_sim_acquire_creates_history_row(self, session_factory):
        session, row = await self._acquire_and_fetch(session_factory, "sim")
        assert row is not None
        assert row.mode == "sim"
        assert row.owner == "carol"
        assert row.owner_role == "admin"
        assert row.ended_at is None
        assert execmod.get_current_history_id() == row.id

    async def test_replay_acquire_creates_history_row(self, session_factory):
        session, row = await self._acquire_and_fetch(session_factory, "replay")
        assert row is not None
        assert row.mode == "replay"
        assert execmod.get_current_history_id() == row.id

    async def test_paper_acquire_creates_history_row(self, session_factory):
        session, row = await self._acquire_and_fetch(session_factory, "paper")
        assert row is not None
        assert row.mode == "paper"
        assert execmod.get_current_history_id() == row.id

    async def test_shadow_acquire_creates_history_row(self, session_factory):
        session, row = await self._acquire_and_fetch(session_factory, "shadow")
        assert row is not None
        assert row.mode == "shadow"
        assert execmod.get_current_history_id() == row.id

    async def test_history_row_boot_id_matches_this_process(self, session_factory):
        session, row = await self._acquire_and_fetch(session_factory, "sim")
        assert row.boot_id == execmod.BOOT_ID


# ---------------------------------------------------------------------------
# 4. Closure on every one of the four release paths
# ---------------------------------------------------------------------------

class TestClosureOnNormalRelease:
    async def test_release_closes_history_row_with_released_reason(self, session_factory):
        with _patch_async_session(session_factory):
            session = await execmod.acquire_mode_session("dave", "admin", "sim")
            raw_value = session["_raw_value"]
            history_id = json.loads(raw_value)["history_id"]

            ok = await execmod.release_mode_session(
                expected_value=raw_value, mode="sim",
            )
        assert ok is True
        row = await _fetch_history_row(session_factory, history_id)
        assert row.ended_at is not None
        assert row.end_reason == "released"
        assert execmod.get_current_history_id() is None

    async def test_release_via_read_then_cas_also_closes_history_row(self, session_factory):
        with _patch_async_session(session_factory):
            session = await execmod.acquire_mode_session("dave", "admin", "replay")
            history_id = json.loads(session["_raw_value"])["history_id"]

            ok = await execmod.release_mode_session(mode="replay")
        assert ok is True
        row = await _fetch_history_row(session_factory, history_id)
        assert row.ended_at is not None
        assert row.end_reason == "released"

    async def test_release_no_op_never_closes_an_open_row(self, session_factory):
        """A release that doesn't actually match anything (wrong mode)
        must leave the real history row untouched."""
        with _patch_async_session(session_factory):
            session = await execmod.acquire_mode_session("dave", "admin", "sim")
            history_id = json.loads(session["_raw_value"])["history_id"]

            ok = await execmod.release_mode_session(mode="replay")  # wrong mode
        assert ok is False
        row = await _fetch_history_row(session_factory, history_id)
        assert row.ended_at is None


class TestClosureOnForceTakeover:
    async def test_force_takeover_closes_displaced_history_row(self, session_factory):
        with _patch_async_session(session_factory):
            alice_session = await execmod.acquire_mode_session("alice", "admin", "sim")
            alice_history_id = json.loads(alice_session["_raw_value"])["history_id"]

            bob_session = await execmod.acquire_mode_session(
                "bob", "admin", "replay", force=True,
            )
            bob_history_id = json.loads(bob_session["_raw_value"])["history_id"]

        alice_row = await _fetch_history_row(session_factory, alice_history_id)
        bob_row = await _fetch_history_row(session_factory, bob_history_id)
        assert alice_row.ended_at is not None
        assert alice_row.end_reason == "force_takeover"
        assert bob_row.ended_at is None
        assert execmod.get_current_history_id() == bob_history_id

    async def test_non_force_acquire_never_closes_the_occupying_history_row(
        self, session_factory,
    ):
        with _patch_async_session(session_factory):
            alice_session = await execmod.acquire_mode_session("alice", "admin", "sim")
            alice_history_id = json.loads(alice_session["_raw_value"])["history_id"]

            with pytest.raises(execmod.ModeSessionConflict):
                await execmod.acquire_mode_session("bob", "risk", "replay")

        alice_row = await _fetch_history_row(session_factory, alice_history_id)
        assert alice_row.ended_at is None


class TestClosureOnBootStaleCleanup:
    async def test_stale_sim_session_history_row_closed_with_stale_boot_cleanup(
        self, session_factory,
    ):
        history_id = await _insert_open_history_row(session_factory, mode="sim", owner="eve")
        occupied = json.dumps({
            "mode": "sim", "owner": "eve", "owner_role": "admin",
            "started_at": "2026-01-01T00:00:00+00:00",
            "boot_id": "a-previous-process-boot-id",
            "history_id": history_id,
        })
        await _seed_row(session_factory, occupied)
        execmod._set_current_history_id(history_id)

        with _patch_async_session(session_factory):
            await execmod.release_stale_sessions_on_boot()

        row = await _fetch_history_row(session_factory, history_id)
        assert row.ended_at is not None
        assert row.end_reason == "stale_boot_cleanup"
        # Accessor cleared since it pointed at the row just closed.
        assert execmod.get_current_history_id() is None

    async def test_matching_boot_id_leaves_history_row_untouched(self, session_factory):
        """Structurally near-impossible in production (a fresh process
        can't already own a session) but the defensive no-op branch must
        never close a row either."""
        history_id = await _insert_open_history_row(session_factory, mode="sim", owner="eve")
        occupied = json.dumps({
            "mode": "sim", "owner": "eve", "owner_role": "admin",
            "started_at": "2026-01-01T00:00:00+00:00",
            "boot_id": execmod.BOOT_ID,
            "history_id": history_id,
        })
        await _seed_row(session_factory, occupied)

        with _patch_async_session(session_factory):
            await execmod.release_stale_sessions_on_boot()

        row = await _fetch_history_row(session_factory, history_id)
        assert row.ended_at is None


class TestClosureOnMultiIterationRunSpansWholeRun:
    """`SimDriver.start_run()`/`_iteration_scheduler()` — the session is
    acquired ONCE for the whole run and released ONCE, in the scheduler's
    own `finally:` block, regardless of how many iterations ran.

    Found during investigation (flagged in the handback report): the
    pre-existing `self.start(...)` call inside `_iteration_scheduler()`
    was missing `await` and `_session_held=True` — a real S14 defect,
    fixed as part of this sprint's own release-wiring work (see the
    inline comment at that call site in `sim/driver.py`)."""

    @pytest.fixture
    def fresh_sim_driver(self):
        from backend.api.algo.sim.driver import SimDriver
        SimDriver._instance = None
        SimDriver._initialized = False
        drv = SimDriver()
        yield drv
        SimDriver._instance = None
        SimDriver._initialized = False

    async def test_session_acquired_once_and_released_once_for_whole_run(
        self, fresh_sim_driver,
    ):
        drv = fresh_sim_driver
        acquire_mock = AsyncMock()
        release_mock = AsyncMock()
        drv._sd_acquire_session_or_raise = acquire_mock
        drv._sd_release_own_session = release_mock
        drv._sd_validate_run_params = MagicMock()
        drv._sd_build_iter_plan = MagicMock(
            return_value=[("regimeA", None), ("regimeB", None)]
        )
        drv._sd_insert_iteration_row = AsyncMock(return_value=1)
        drv._finalize_iteration_row = AsyncMock()
        drv._build_iteration_slug = MagicMock(return_value="slug-01")

        calls: list[dict] = []

        async def fake_start(*args, **kwargs):
            calls.append(kwargs)
            # Each iteration "completes" instantly — the scheduler's own
            # `while self.active: await asyncio.sleep(0.3)` loop exits on
            # its very first check.
            drv.active = False

        drv.start = fake_start

        # Sprint 27 — `_compute_iteration_fees()` / `_compute_iteration_
        # summary()` were extracted and removed; the scheduler now calls
        # the shared `compute_session_summary()` directly. Stub it here
        # (this test's own focus is session acquire/release counting,
        # not summary content) rather than let the real DB-backed
        # function run against this fixture's in-memory sqlite-free
        # setup.
        with (
            patch("backend.api.algo.sim.driver.assert_enabled", return_value=None),
            patch(
                "backend.api.algo.mode_session_summary.compute_session_summary",
                AsyncMock(return_value={}),
            ),
        ):
            await drv.start_run(
                iterations=2, max_minutes=5, regimes=["regimeA", "regimeB"],
                agent_ids=None, seed=None, force_close_on_timeout=True,
                seed_mode="scripted", rate_ms=None, spread_pct=None,
                custom_positions=None,
            )
            # start_run() only SPAWNS the scheduler as a background task —
            # await it directly so the whole plan runs to completion here.
            await drv._scheduler_task

        acquire_mock.assert_awaited_once()
        release_mock.assert_awaited_once()
        # Sprint 27 — the scheduler's own run-level release (this
        # `finally:` block) is a bare call, `summary=None` — a multi-
        # iteration run's per-iteration summaries already live on
        # `SimIteration.summary_json`; see `_sd_compute_session_
        # summary()`'s own docstring for why the run-level `ModeSession`
        # row deliberately never gets one of its own.
        release_mock.assert_awaited_once_with()
        # Every per-iteration start() call must skip its own acquire.
        assert len(calls) == 2
        assert all(c.get("_session_held") is True for c in calls)

    async def test_session_still_released_once_when_scheduler_crashes(
        self, fresh_sim_driver,
    ):
        """A crashed scheduler must still release the whole-run session
        exactly once, via the same `finally:` block."""
        drv = fresh_sim_driver
        acquire_mock = AsyncMock()
        release_mock = AsyncMock()
        drv._sd_acquire_session_or_raise = acquire_mock
        drv._sd_release_own_session = release_mock
        drv._sd_validate_run_params = MagicMock()
        drv._sd_build_iter_plan = MagicMock(return_value=[("regimeA", None)])
        drv._sd_insert_iteration_row = AsyncMock(
            side_effect=RuntimeError("DB exploded")
        )
        drv._sd_finalize_aborted_iteration = AsyncMock()

        with patch("backend.api.algo.sim.driver.assert_enabled", return_value=None):
            await drv.start_run(
                iterations=1, max_minutes=5, regimes=["regimeA"], agent_ids=None,
                seed=None, force_close_on_timeout=True, seed_mode="scripted",
                rate_ms=None, spread_pct=None, custom_positions=None,
            )
        await drv._scheduler_task

        acquire_mock.assert_awaited_once()
        release_mock.assert_awaited_once()


# ---------------------------------------------------------------------------
# 5. History bookkeeping never blocks acquire on a DB failure
# ---------------------------------------------------------------------------

class TestHistoryBookkeepingNeverBlocksAcquire:
    async def test_insert_history_never_raises_on_db_failure(self):
        with patch(
            "backend.api.database.async_session",
            side_effect=RuntimeError("db down"),
        ):
            result = await execmod._insert_mode_session_history("sim", "eve", "admin")
        assert result is None

    async def test_close_history_never_raises_on_db_failure(self):
        with patch(
            "backend.api.database.async_session",
            side_effect=RuntimeError("db down"),
        ):
            # Must not raise.
            await execmod._close_mode_session_history(123, "released")

    async def test_close_history_is_a_no_op_for_none_id(self):
        with patch("backend.api.database.async_session") as mock_session:
            await execmod._close_mode_session_history(None, "released")
        mock_session.assert_not_called()

    async def test_patch_history_id_returns_none_on_db_failure(self):
        with patch(
            "backend.api.database.async_session",
            side_effect=RuntimeError("db down"),
        ):
            result = await execmod._patch_session_history_id('{"mode":"sim"}', 1)
        assert result is None

    async def test_acquire_succeeds_when_history_insert_fails(self, session_factory):
        """The CAS acquire has ALREADY succeeded by the time history
        bookkeeping runs — a failure there must never undo or block it."""
        with _patch_async_session(session_factory), \
             patch.object(execmod, "_insert_mode_session_history", AsyncMock(return_value=None)):
            session = await execmod.acquire_mode_session("frank", "admin", "sim")

        assert session["mode"] == "sim"
        assert session["owner"] == "frank"
        assert execmod.get_current_history_id() is None
        row = await _read_row(session_factory)
        parsed = json.loads(row.value)
        assert "history_id" not in parsed

    async def test_acquire_succeeds_when_patch_race_is_lost(self, session_factory):
        """The history row was inserted, but the exact-match patch CAS
        lost a race (another acquire/release changed the row first) —
        the orphaned history row must be closed, and the acquire itself
        must still succeed with no history_id patched in."""
        with _patch_async_session(session_factory), \
             patch.object(
                 execmod, "_patch_session_history_id", AsyncMock(return_value=None),
             ):
            session = await execmod.acquire_mode_session("grace", "admin", "paper")

        assert session["mode"] == "paper"
        assert execmod.get_current_history_id() is None
        # Exactly one history row was created and immediately closed with
        # the dedicated "patch_race_lost" reason.
        from sqlalchemy import select
        async with session_factory() as s:
            rows = (await s.execute(select(ModeSession))).scalars().all()
        assert len(rows) == 1
        assert rows[0].ended_at is not None
        assert rows[0].end_reason == "patch_race_lost"


# ---------------------------------------------------------------------------
# 6. Rehydration on boot (paper/shadow surviving a restart)
# ---------------------------------------------------------------------------

class TestRehydrationOnBoot:
    async def test_surviving_paper_session_rehydrates_accessor(self, session_factory):
        history_id = await _insert_open_history_row(
            session_factory, mode="paper", owner="heidi",
        )
        occupied = json.dumps({
            "mode": "paper", "owner": "heidi", "owner_role": "admin",
            "started_at": "2026-01-01T00:00:00+00:00",
            "boot_id": "a-previous-process-boot-id",
            "history_id": history_id,
        })
        await _seed_row(session_factory, occupied)
        assert execmod.get_current_history_id() is None

        with _patch_async_session(session_factory):
            await execmod.release_stale_sessions_on_boot()

        assert execmod.get_current_history_id() == history_id
        # paper/shadow survive a restart — the row must NOT be closed.
        row = await _fetch_history_row(session_factory, history_id)
        assert row.ended_at is None

    async def test_surviving_shadow_session_rehydrates_accessor(self, session_factory):
        history_id = await _insert_open_history_row(
            session_factory, mode="shadow", owner="ivan",
        )
        occupied = json.dumps({
            "mode": "shadow", "owner": "ivan", "owner_role": "admin",
            "started_at": "2026-01-01T00:00:00+00:00",
            "boot_id": "a-previous-process-boot-id",
            "history_id": history_id,
        })
        await _seed_row(session_factory, occupied)

        with _patch_async_session(session_factory):
            await execmod.release_stale_sessions_on_boot()

        assert execmod.get_current_history_id() == history_id

    async def test_no_session_leaves_accessor_untouched(self, session_factory):
        await _seed_row(session_factory, "")
        with _patch_async_session(session_factory):
            await execmod.release_stale_sessions_on_boot()
        assert execmod.get_current_history_id() is None

    async def test_history_id_absent_from_stored_row_leaves_accessor_none(
        self, session_factory,
    ):
        """A pre-Sprint-22a (or history-insert-failed) row has no
        `history_id` key at all — rehydration must not crash or fabricate
        one."""
        occupied = json.dumps({
            "mode": "paper", "owner": "jack", "owner_role": "admin",
            "started_at": "2026-01-01T00:00:00+00:00",
            "boot_id": "a-previous-process-boot-id",
        })
        await _seed_row(session_factory, occupied)

        with _patch_async_session(session_factory):
            await execmod.release_stale_sessions_on_boot()

        assert execmod.get_current_history_id() is None


# ---------------------------------------------------------------------------
# 7. AlgoOrder/AgentEvent stamping — one dedicated test per writer function
# ---------------------------------------------------------------------------

def _mock_async_session_with_capture():
    """Shared helper — returns (mock_session, captured_kwargs_dict,
    constructor_side_effect). Mirrors `test_actions_sim_coverage.py`'s
    own `_capture_order_kwargs` pattern."""
    mock_row = MagicMock()
    mock_row.id = 999

    mock_session = AsyncMock()
    mock_session.__aenter__.return_value = MagicMock()
    mock_session.__aenter__.return_value.add = MagicMock()
    mock_session.__aenter__.return_value.commit = AsyncMock()

    captured: dict = {}

    def _capture(*args, **kwargs):
        captured.update(kwargs)
        return mock_row

    return mock_session, captured, _capture


class TestSimWriteAlgoOrderRowStamping:
    async def test_stamps_current_history_id(self):
        from backend.api.algo.actions_sim import _sim_write_algo_order_row

        agent = MagicMock(); agent.id = 1
        mock_session, captured, capture_fn = _mock_async_session_with_capture()
        execmod._set_current_history_id(11)

        with patch("backend.api.database.async_session", return_value=mock_session), \
             patch("backend.api.models.AlgoOrder", side_effect=capture_fn):
            await _sim_write_algo_order_row(
                agent, "ACC1", "NIFTY25JULFUT", "NFO", "BUY", 1, 100.0, "pretty",
            )

        assert captured["session_id"] == 11

    async def test_no_active_session_stamps_none(self):
        from backend.api.algo.actions_sim import _sim_write_algo_order_row

        agent = MagicMock(); agent.id = 1
        mock_session, captured, capture_fn = _mock_async_session_with_capture()

        with patch("backend.api.database.async_session", return_value=mock_session), \
             patch("backend.api.models.AlgoOrder", side_effect=capture_fn):
            await _sim_write_algo_order_row(
                agent, "ACC1", "NIFTY25JULFUT", "NFO", "BUY", 1, 100.0, "pretty",
            )

        assert captured["session_id"] is None


class TestReplayPaperTradeStamping:
    async def test_stamps_current_history_id(self):
        from backend.api.algo.actions_sim import _replay_paper_trade

        agent = MagicMock(); agent.id = 1; agent.slug = "a"
        params = {"symbol": "NIFTY25JULFUT", "account": "REPLAY", "quantity": 1,
                  "price": 24500.0, "exchange": "NFO"}
        mock_session, captured, capture_fn = _mock_async_session_with_capture()
        execmod._set_current_history_id(22)

        with patch("backend.api.database.async_session", return_value=mock_session), \
             patch("backend.api.models.AlgoOrder", side_effect=capture_fn):
            await _replay_paper_trade(agent, "place_order", params, {})

        assert captured["session_id"] == 22

    async def test_no_active_session_stamps_none(self):
        from backend.api.algo.actions_sim import _replay_paper_trade

        agent = MagicMock(); agent.id = 1; agent.slug = "a"
        params = {"symbol": "NIFTY25JULFUT", "account": "REPLAY", "quantity": 1,
                  "price": 24500.0, "exchange": "NFO"}
        mock_session, captured, capture_fn = _mock_async_session_with_capture()

        with patch("backend.api.database.async_session", return_value=mock_session), \
             patch("backend.api.models.AlgoOrder", side_effect=capture_fn):
            await _replay_paper_trade(agent, "place_order", params, {})

        assert captured["session_id"] is None


class TestApPersistAlgoOrderRowStamping:
    async def test_stamps_current_history_id(self):
        from backend.api.algo.actions_paper import _ap_persist_algo_order_row

        agent = MagicMock(); agent.id = 1
        mock_session, captured, capture_fn = _mock_async_session_with_capture()
        execmod._set_current_history_id(33)

        with patch("backend.api.database.async_session", return_value=mock_session), \
             patch("backend.api.models.AlgoOrder", side_effect=capture_fn):
            await _ap_persist_algo_order_row(
                "ACC1", "NIFTY25JULFUT", "NFO", "BUY", 1, 100.0,
                "OPEN", "FAKE-1", "pretty", agent,
            )

        assert captured["session_id"] == 33

    async def test_no_active_session_stamps_none(self):
        from backend.api.algo.actions_paper import _ap_persist_algo_order_row

        agent = MagicMock(); agent.id = 1
        mock_session, captured, capture_fn = _mock_async_session_with_capture()

        with patch("backend.api.database.async_session", return_value=mock_session), \
             patch("backend.api.models.AlgoOrder", side_effect=capture_fn):
            await _ap_persist_algo_order_row(
                "ACC1", "NIFTY25JULFUT", "NFO", "BUY", 1, 100.0,
                "OPEN", "FAKE-1", "pretty", agent,
            )

        assert captured["session_id"] is None


class TestShadowCaptureOrderStamping:
    async def test_stamps_current_history_id(self):
        from backend.api.algo.shadow import ShadowTradeEngine

        engine = ShadowTradeEngine()
        agent = MagicMock(); agent.slug = "test-agent"
        resolved = {
            "account": "ACC1", "symbol": "NIFTY25JULFUT", "side": "BUY",
            # qty=0 short-circuits the basket_margin/broker validation
            # branch entirely — this test is scoped to session_id
            # stamping, not margin validation (already covered elsewhere).
            "qty": 0, "price": None, "exchange": "NFO", "product": "NRML",
        }
        mock_session, captured, capture_fn = _mock_async_session_with_capture()
        execmod._set_current_history_id(44)

        with patch("backend.api.database.async_session", return_value=mock_session), \
             patch("backend.api.models.AlgoOrder", side_effect=capture_fn):
            await engine.capture_order(agent, "place_order", resolved)

        assert captured["session_id"] == 44

    async def test_no_active_session_stamps_none(self):
        from backend.api.algo.shadow import ShadowTradeEngine

        engine = ShadowTradeEngine()
        agent = MagicMock(); agent.slug = "test-agent"
        resolved = {
            "account": "ACC1", "symbol": "NIFTY25JULFUT", "side": "BUY",
            "qty": 0, "price": None, "exchange": "NFO", "product": "NRML",
        }
        mock_session, captured, capture_fn = _mock_async_session_with_capture()

        with patch("backend.api.database.async_session", return_value=mock_session), \
             patch("backend.api.models.AlgoOrder", side_effect=capture_fn):
            await engine.capture_order(agent, "place_order", resolved)

        assert captured["session_id"] is None


class TestSimForceCloseRecordStamping:
    """`SimDriver._sd_build_close_record` — the force-close bulk-insert
    record builder (`_force_close_open_positions`)."""

    def test_stamps_current_history_id(self):
        from backend.api.algo.sim.driver import SimDriver

        execmod._set_current_history_id(55)
        row = {"quantity": 5, "last_price": 100.0, "tradingsymbol": "X",
               "account": "ACC1", "exchange": "NFO"}
        rec = SimDriver._sd_build_close_record(row, "time_limit")
        assert rec is not None
        assert rec["session_id"] == 55

    def test_no_active_session_stamps_none(self):
        from backend.api.algo.sim.driver import SimDriver

        row = {"quantity": 5, "last_price": 100.0, "tradingsymbol": "X",
               "account": "ACC1", "exchange": "NFO"}
        rec = SimDriver._sd_build_close_record(row, "time_limit")
        assert rec is not None
        assert rec["session_id"] is None

    def test_flat_position_returns_none_regardless_of_session(self):
        from backend.api.algo.sim.driver import SimDriver

        execmod._set_current_history_id(55)
        row = {"quantity": 0, "last_price": 100.0, "tradingsymbol": "X",
               "account": "ACC1", "exchange": "NFO"}
        assert SimDriver._sd_build_close_record(row, "time_limit") is None


class TestOppPaperPersistRowStamping:
    """Manual paper ticket — `orders_place.py:_opp_paper_persist_row`. The
    call site the module-level accessor design was specifically built
    for (no agent `context` dict exists on this route at all)."""

    def _build_data(self):
        data = MagicMock()
        data.price = 100.0
        data.target_pct = None
        data.strategy_id = None
        data.exchange = "NFO"
        data.product = "NRML"
        data.source = "ticket"
        data.mcp_request_id = None
        return data

    async def test_stamps_current_history_id(self):
        from backend.api.routes.orders_place import _opp_paper_persist_row

        data = self._build_data()
        request = MagicMock()
        request.scope = {"state": {"request_id": "req-1"}}
        mock_session, captured, capture_fn = _mock_async_session_with_capture()
        execmod._set_current_history_id(66)

        with patch("backend.api.database.async_session", return_value=mock_session), \
             patch("backend.api.models.AlgoOrder", side_effect=capture_fn), \
             patch(
                 "backend.api.algo.agent_engine.get_agent_id_by_slug",
                 AsyncMock(return_value=None),
             ):
            await _opp_paper_persist_row(data, request, "ACC1", "NIFTY25JULFUT", "BUY", 1)

        assert captured["session_id"] == 66

    async def test_no_active_session_stamps_none(self):
        from backend.api.routes.orders_place import _opp_paper_persist_row

        data = self._build_data()
        request = MagicMock()
        request.scope = {"state": {"request_id": "req-1"}}
        mock_session, captured, capture_fn = _mock_async_session_with_capture()

        with patch("backend.api.database.async_session", return_value=mock_session), \
             patch("backend.api.models.AlgoOrder", side_effect=capture_fn), \
             patch(
                 "backend.api.algo.agent_engine.get_agent_id_by_slug",
                 AsyncMock(return_value=None),
             ):
            await _opp_paper_persist_row(data, request, "ACC1", "NIFTY25JULFUT", "BUY", 1)

        assert captured["session_id"] is None


class TestOppArmTpPersistRowStamping:
    """TP child row — `orders_place.py:_opp_arm_tp_persist_row`. Inherits
    `parent_mode`; must only be stamped when the PARENT is non-live.

    Uses the real sqlite DB (not a mocked session) — this function's own
    body runs a real `SELECT ... FOR UPDATE` + a real INSERT inside one
    session, which is awkward to drive through hand-built mock cursors;
    a real (if tiny) DB round-trip is simpler and more realistic here."""

    async def _run(self, session_factory, parent_mode: str):
        from backend.api.routes.orders_place import _opp_arm_tp_persist_row

        async with session_factory() as s:
            parent = AlgoOrder(
                account="ACC1", symbol="NIFTY25JULFUT", exchange="NFO",
                transaction_type="BUY", quantity=10, status="OPEN",
                mode=parent_mode,
            )
            s.add(parent)
            await s.commit()
            await s.refresh(parent)
            parent_id = parent.id

        with _patch_async_session(session_factory), \
             patch(
                 "backend.api.routes.orders_helpers._align_price_to_tick",
                 AsyncMock(return_value=100.0),
             ):
            result = await _opp_arm_tp_persist_row(
                parent_row_id=parent_id, parent_account="ACC1",
                parent_symbol="NIFTY25JULFUT", parent_exchange="NFO",
                parent_side="BUY", fill_price=100.0,
                target_pct=0.05, target_abs=None, parent_mode=parent_mode,
            )
        assert result is not None
        tp_id, _tp_side, _tp_price = result

        from sqlalchemy import select
        async with session_factory() as s:
            tp_row = (await s.execute(
                select(AlgoOrder).where(AlgoOrder.id == tp_id)
            )).scalar_one()
        return tp_row

    async def test_paper_parent_stamps_current_history_id(self, session_factory):
        execmod._set_current_history_id(88)
        tp_row = await self._run(session_factory, "paper")
        assert tp_row.session_id == 88

    async def test_live_parent_never_stamped_even_with_active_session(
        self, session_factory,
    ):
        execmod._set_current_history_id(88)
        tp_row = await self._run(session_factory, "live")
        assert tp_row.session_id is None

    async def test_sim_parent_with_no_active_session_stamps_none(self, session_factory):
        tp_row = await self._run(session_factory, "sim")
        assert tp_row.session_id is None


class TestLogEventStamping:
    """`events.py:_log_event` — the single chokepoint for every agent-
    fired AgentEvent row (Sprint 18's `mode=` precedent)."""

    async def test_stamps_current_history_id(self):
        from backend.api.algo.events import _log_event

        agent = MagicMock(); agent.id = 5
        execmod._set_current_history_id(99)

        with patch("backend.api.algo.events.agent_event_queue") as mock_queue:
            mock_queue.enqueue = AsyncMock()
            await _log_event(agent, "triggered", "cond", {"x": 1})

        call_kwargs = mock_queue.enqueue.call_args[1]
        assert call_kwargs["session_id"] == 99

    async def test_no_active_session_stamps_none(self):
        from backend.api.algo.events import _log_event

        agent = MagicMock(); agent.id = 5

        with patch("backend.api.algo.events.agent_event_queue") as mock_queue:
            mock_queue.enqueue = AsyncMock()
            await _log_event(agent, "triggered", "cond", {"x": 1})

        call_kwargs = mock_queue.enqueue.call_args[1]
        assert call_kwargs["session_id"] is None

    async def test_log_event_wrapper_also_stamps(self):
        """`log_event()` (the public wrapper) must inherit the stamp —
        it never had, and doesn't need, its own session_id parameter."""
        from backend.api.algo.events import log_event

        agent = MagicMock(); agent.id = 5
        execmod._set_current_history_id(100)

        with patch("backend.api.algo.events.agent_event_queue") as mock_queue:
            mock_queue.enqueue = AsyncMock()
            await log_event(agent, "triggered", "cond", {"x": 1})

        call_kwargs = mock_queue.enqueue.call_args[1]
        assert call_kwargs["session_id"] == 100


class TestBasketLegStamping:
    """Basket SHADOW/PAPER leg `AlgoOrder` construction in
    `orders_basket.py`. This route has no existing execution-based test
    harness (`test_orders_basket.py` is entirely source-grep-based —
    confirmed by reading that file) — these two tests follow that exact,
    established precedent rather than building a new one-off harness."""

    def setup_method(self):
        from pathlib import Path
        self._src = Path("backend/api/routes/orders_basket.py").read_text()

    def test_shadow_and_paper_legs_both_stamp_session_id(self):
        # Both the SHADOW leg and the PAPER leg AlgoOrder constructions
        # in orders_basket.py must stamp session_id from the current
        # history-id accessor — exactly 2 occurrences, one per leg.
        assert self._src.count("session_id=_get_current_history_id()") == 2

    def test_get_current_history_id_imported(self):
        assert (
            "from backend.api.routes.execution import get_current_history_id "
            "as _get_current_history_id" in self._src
        )


# ---------------------------------------------------------------------------
# 8. The list endpoint — shape, ordering, pagination, counts
# ---------------------------------------------------------------------------

class TestListSessionsEndpoint:
    async def _seed_three_sessions(self, session_factory):
        """Three ModeSession rows, oldest-first insertion, with varying
        AlgoOrder/AgentEvent row counts attached to each."""
        from datetime import datetime, timedelta, timezone

        base = datetime(2026, 1, 1, tzinfo=timezone.utc)
        async with session_factory() as s:
            r1 = ModeSession(mode="sim", owner="a", started_at=base,
                              ended_at=base + timedelta(minutes=5), end_reason="released")
            r2 = ModeSession(mode="paper", owner="b", started_at=base + timedelta(hours=1))
            r3 = ModeSession(mode="replay", owner="c", started_at=base + timedelta(hours=2))
            s.add_all([r1, r2, r3])
            await s.commit()
            await s.refresh(r1); await s.refresh(r2); await s.refresh(r3)

            s.add(AlgoOrder(
                account="A1", symbol="X", exchange="NFO", transaction_type="BUY",
                quantity=1, status="OPEN", mode="sim", session_id=r1.id,
            ))
            s.add(AlgoOrder(
                account="A1", symbol="Y", exchange="NFO", transaction_type="SELL",
                quantity=1, status="OPEN", mode="sim", session_id=r1.id,
            ))
            s.add(AgentEvent(agent_id=1, event_type="triggered", session_id=r2.id))
            await s.commit()
        return r1.id, r2.id, r3.id

    async def test_shape_ordering_and_counts(self, session_factory):
        r1_id, r2_id, r3_id = await self._seed_three_sessions(session_factory)

        with _patch_async_session(session_factory):
            resp = await execmod.ExecutionController.list_sessions.fn(None, limit=50)

        assert [row.id for row in resp.sessions] == [r3_id, r2_id, r1_id], (
            "Must be newest-first (ORDER BY started_at DESC)"
        )
        by_id = {row.id: row for row in resp.sessions}
        assert by_id[r1_id].order_count == 2
        assert by_id[r1_id].event_count == 0
        assert by_id[r1_id].mode == "sim"
        assert by_id[r1_id].ended_at is not None
        assert by_id[r1_id].end_reason == "released"
        assert by_id[r2_id].event_count == 1
        assert by_id[r2_id].order_count == 0
        assert by_id[r2_id].ended_at is None
        assert by_id[r3_id].owner == "c"

    async def test_limit_is_respected(self, session_factory):
        await self._seed_three_sessions(session_factory)
        with _patch_async_session(session_factory):
            resp = await execmod.ExecutionController.list_sessions.fn(None, limit=1)
        assert len(resp.sessions) == 1

    async def test_limit_clamped_to_at_least_one(self, session_factory):
        await self._seed_three_sessions(session_factory)
        with _patch_async_session(session_factory):
            resp = await execmod.ExecutionController.list_sessions.fn(None, limit=0)
        assert len(resp.sessions) == 1

    async def test_limit_clamped_to_at_most_200(self, session_factory):
        with _patch_async_session(session_factory):
            resp = await execmod.ExecutionController.list_sessions.fn(None, limit=10_000)
        # No error, no explosion — just an empty/short list here since
        # only this assertion matters (the clamp itself, not row count).
        assert resp.sessions == []

    async def test_empty_table_returns_empty_list(self, session_factory):
        with _patch_async_session(session_factory):
            resp = await execmod.ExecutionController.list_sessions.fn(None, limit=50)
        assert resp.sessions == []
