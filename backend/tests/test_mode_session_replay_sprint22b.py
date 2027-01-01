"""
Tests for Sprint 22b — `ModeSession.start_params` + replay-from-session.

Builds on Sprint 22a's `mode_sessions` history table
(`test_mode_session_history_sprint22a.py`). This sprint adds:

  1. `mode_sessions.start_params` (JSON, Postgres-variant JSONB) — the
     full `SimDriver.start()` / `ReplayDriver.start()` kwargs a session
     was launched with.
  2. `acquire_mode_session(..., params=...)` threading that value onto
     the new column, via `_ims_safe_start_params()`'s pre-insert
     JSON-safety check.
  3. `SimDriver.start()` / `ReplayDriver.start()` building that `params`
     dict from their own bound arguments before acquiring.
  4. `POST /api/admin/execution/sessions/{id}/replay` — re-runs a past
     sim/replay session from its own stored `start_params`, under the
     CURRENT caller's identity (a fresh acquire, never a resurrection of
     the old session).
  5. `ModeSessionInfo.has_start_params` — additive field on the Sprint
     22a list endpoint.

DB tests use a real in-memory SQLite engine against the REAL
`ModeSession` ORM table — same precedent as
`test_mode_session_history_sprint22a.py`'s own `session_factory`
fixture. `settings` is hand-rolled sqlite-compatible (its real `schema`
column is JSONB-only, same reason `test_mode_session_ownership.py`'s own
`_build_settings_table` exists). `ModeSession.start_params` itself is
`JSON().with_variant(JSONB(), "postgresql")` specifically so the REAL
column (not a hand-rolled substitute) compiles on sqlite — see that
column's own comment in `models.py` for why a bare `postgresql.JSONB`
does not.

Migration statement-shape tests use the `_FakeTxConn` convention from
`test_migrate_agent_events_mode.py` / the Sprint 22a file's own
`TestMigrationStatementShape` — assert on SQL text, never against a real
Postgres connection (`ADD COLUMN IF NOT EXISTS` is Postgres-only syntax).
"""

from __future__ import annotations

import asyncio
import inspect
import json
from datetime import date
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import pytest_asyncio
from sqlalchemy import JSON, Column, DateTime, Integer, MetaData, String, Table, Text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

import backend.api.database as dbmod
from backend.api.models import AgentEvent, AlgoOrder, Base, ModeSession, Setting
from backend.api.routes import execution as execmod

# No module-level `pytestmark` — `asyncio_mode=auto` (pyproject.toml)
# auto-detects every `async def test_*`; several tests here are plain
# sync functions (migration-shape / column-shape checks).


# ---------------------------------------------------------------------------
# Shared in-memory SQLite fixture — identical shape to the Sprint 22a
# file's own `session_factory`.
# ---------------------------------------------------------------------------

def _build_settings_table(meta: MetaData) -> Table:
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


async def _seed_free_row(factory) -> None:
    async with factory() as s:
        s.add(Setting(
            category="execution", key=execmod._SESSION_KEY,
            value_type="string", value="", default_value="",
            description="",
        ))
        await s.commit()


async def _seed_occupied_row(factory, mode="sim", owner="bob") -> None:
    value = json.dumps({
        "mode": mode, "owner": owner, "owner_role": "admin",
        "started_at": "2026-01-01T00:00:00+00:00", "boot_id": "other-boot",
    })
    async with factory() as s:
        s.add(Setting(
            category="execution", key=execmod._SESSION_KEY,
            value_type="string", value=value, default_value="",
            description="",
        ))
        await s.commit()


async def _insert_session_row(
    factory, *, mode: str = "sim", start_params=None, ended: bool = True,
) -> int:
    """Directly insert a `ModeSession` row for the replay-endpoint tests
    — bypassing the real acquire path, since those tests exercise
    `replay_session()` itself, not acquire/insert (covered separately
    below)."""
    from datetime import datetime, timezone

    async with factory() as s:
        row = ModeSession(
            mode=mode, owner="alice", owner_role="admin", boot_id="boot-a",
            start_params=start_params,
            ended_at=datetime.now(timezone.utc) if ended else None,
            end_reason="released" if ended else None,
        )
        s.add(row)
        await s.commit()
        await s.refresh(row)
        return row.id


async def _fetch_row(factory, session_id: int):
    from sqlalchemy import select
    async with factory() as s:
        return (await s.execute(
            select(ModeSession).where(ModeSession.id == session_id)
        )).scalar_one_or_none()


@pytest.fixture(autouse=True)
def _reset_current_history_id_accessor():
    execmod._set_current_history_id(None)
    yield
    execmod._set_current_history_id(None)


# ---------------------------------------------------------------------------
# 1. Migration — idempotent, correct, wired into init_db at the right spot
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
        asyncio.run(dbmod._migrate_mode_sessions_start_params(conn))
        joined = "\n".join(conn.executed)
        assert "ALTER TABLE mode_sessions" in joined
        assert "ADD COLUMN IF NOT EXISTS" in joined
        assert "start_params JSONB" in joined

    def test_idempotent_second_run_byte_identical(self):
        conn1 = _FakeTxConn()
        asyncio.run(dbmod._migrate_mode_sessions_start_params(conn1))
        first_run = list(conn1.executed)

        conn2 = _FakeTxConn()
        asyncio.run(dbmod._migrate_mode_sessions_start_params(conn2))
        second_run = list(conn2.executed)

        assert first_run == second_run

    def test_wired_into_init_db_after_linkage_and_before_cli_source(self):
        src = inspect.getsource(dbmod.migrate_schema)
        linkage_idx = src.index("_migrate_mode_session_linkage_columns(conn)")
        start_params_idx = src.index("_migrate_mode_sessions_start_params(conn)")
        cli_idx = src.index("_migrate_agents_cli_source(conn)")
        assert linkage_idx < start_params_idx < cli_idx


class TestModeSessionStartParamsColumnShape:
    def test_column_exists_and_nullable(self):
        col = ModeSession.__table__.c.start_params
        assert col.nullable is True

    def test_real_table_compiles_and_round_trips_on_sqlite(self, session_factory):
        """The real regression this column could have caused — a bare
        `postgresql.JSONB` does not compile on sqlite at all (see the
        column's own comment in `models.py`). This fixture building
        successfully (no `CompileError`/`UnsupportedCompilationError`)
        IS the test; a round-trip write/read on top confirms the value
        actually persists, not just that the DDL compiles."""
        async def _run():
            async with session_factory() as s:
                row = ModeSession(mode="sim", start_params={"a": 1, "b": [1, 2]})
                s.add(row)
                await s.commit()
                await s.refresh(row)
                return row.id
        row_id = asyncio.run(_run())

        async def _read():
            return await _fetch_row(session_factory, row_id)
        fetched = asyncio.run(_read())
        assert fetched.start_params == {"a": 1, "b": [1, 2]}


# ---------------------------------------------------------------------------
# 2. `_ims_safe_start_params()` — the pre-insert JSON-safety check
# ---------------------------------------------------------------------------

class TestImsSafeStartParams:
    def test_none_passes_through_as_none(self):
        assert execmod._ims_safe_start_params("sim", None) is None

    def test_plain_dict_round_trips_unchanged(self):
        d = {"scenario_slug": "x", "rate_ms": 2000, "accounts": ["A1"]}
        assert execmod._ims_safe_start_params("sim", d) == d

    def test_non_json_safe_date_value_is_stringified_not_dropped(self):
        """`default=str` makes a `date` value survive the round-trip as
        a string, rather than raising — proves a borderline case (a
        caller who forgot to pre-serialize a date) degrades gracefully
        rather than losing the whole row (see the circular-reference
        case below for a value that genuinely CAN'T survive)."""
        d = {"date_from": date(2026, 1, 1)}
        result = execmod._ims_safe_start_params("sim", d)
        assert result == {"date_from": "2026-01-01"}

    def test_circular_reference_degrades_to_none_and_logs_warning(self):
        """A genuinely unserializable value (even with `default=str` —
        `json.dumps` detects the cycle before `default` is ever
        consulted) must degrade to `None`, never raise and never lose
        the whole acquire that's already succeeded by the time this
        runs."""
        d: dict = {}
        d["self"] = d
        with patch.object(execmod.logger, "warning") as warn_mock:
            result = execmod._ims_safe_start_params("sim", d)
        assert result is None
        warn_mock.assert_called_once()
        assert "not JSON-safe" in warn_mock.call_args[0][0]


# ---------------------------------------------------------------------------
# 3. `acquire_mode_session(..., params=...)` — storage + omission regression
# ---------------------------------------------------------------------------

class TestAcquireModeSessionParamsThreading:
    async def test_params_stored_on_new_column(self, session_factory):
        await _seed_free_row(session_factory)
        params = {"scenario_slug": "demo", "rate_ms": 500}
        with _patch_async_session(session_factory):
            session = await execmod.acquire_mode_session(
                "carol", "admin", "sim", params=params,
            )
        parsed = json.loads(session["_raw_value"])
        row = await _fetch_row(session_factory, parsed["history_id"])
        assert row.start_params == params

    async def test_omitting_params_stays_none_regression(self, session_factory):
        """Every pre-Sprint-22b caller (paper/shadow's `_sm_apply_target`,
        and any direct test call) omits `params` entirely — this must
        be a fully additive, backward-compatible signature change."""
        await _seed_free_row(session_factory)
        with _patch_async_session(session_factory):
            session = await execmod.acquire_mode_session("dave", "admin", "paper")
        parsed = json.loads(session["_raw_value"])
        row = await _fetch_row(session_factory, parsed["history_id"])
        assert row.start_params is None

    async def test_explicit_none_also_stays_none(self, session_factory):
        await _seed_free_row(session_factory)
        with _patch_async_session(session_factory):
            session = await execmod.acquire_mode_session(
                "erin", "admin", "shadow", params=None,
            )
        parsed = json.loads(session["_raw_value"])
        row = await _fetch_row(session_factory, parsed["history_id"])
        assert row.start_params is None


# ---------------------------------------------------------------------------
# 4. `SimDriver.start()` / `ReplayDriver.start()` build + pass the right
#    params dict — real end-to-end: start, read back `start_params`.
# ---------------------------------------------------------------------------

class TestSimDriverBuildsStartParams:
    async def test_start_params_match_what_was_actually_passed(self, session_factory):
        """Uses an unknown scenario slug so `start()` fails AFTER the
        acquire (same precedent as `test_mode_session_ownership.py`'s
        own `test_sim_start_failure_after_acquire_releases_the_session`)
        — cheap, no scenario YAML / PaperTradeEngine setup needed, and
        the acquire (and its `start_params` write) has already
        committed by the time the failure fires."""
        from backend.api.algo.sim.driver import SimDriver, SimGuardError

        await _seed_free_row(session_factory)
        sim = SimDriver.instance()
        sim.active = False
        sim._session_value = None
        with _patch_async_session(session_factory), \
             patch("backend.api.algo.sim.driver.assert_enabled", return_value=None):
            with pytest.raises(SimGuardError):
                await sim.start(
                    "totally-unknown-scenario-slug-22b",
                    rate_ms=777,
                    only_agent_ids=[1, 2],
                    symbol_filter=["NIFTY"],
                    spread_pct=0.05,
                    walk_drift=0.1,
                    walk_vol=0.2,
                    walk_seed=42,
                    chase_max_attempts=3,
                    accounts=["A1"],
                    user="frank",
                    role="admin",
                )

        async def _latest():
            from sqlalchemy import select, desc
            async with session_factory() as s:
                return (await s.execute(
                    select(ModeSession).order_by(desc(ModeSession.id)).limit(1)
                )).scalar_one_or_none()
        row = await _latest()
        assert row.start_params == {
            "scenario_slug": "totally-unknown-scenario-slug-22b",
            "rate_ms": 777,
            "seed_mode": "scripted",
            "only_agent_ids": [1, 2],
            "positions_every_n_ticks": None,
            "market_state_override": None,
            "inline_scenario": None,
            "pct_overrides": None,
            "symbol_filter": ["NIFTY"],
            "spread_pct": 0.05,
            "custom_positions": None,
            "walk_drift": 0.1,
            "walk_vol": 0.2,
            "walk_seed": 42,
            "chase_max_attempts": 3,
            "inputs": None,
            "accounts": ["A1"],
        }
        # Acquisition-only / recording-bookkeeping keys must never leak
        # into the stored scenario params.
        for leaked in ("force", "user", "role", "_session_held",
                       "record_mode", "recording_label",
                       "recording_owner_user_id"):
            assert leaked not in row.start_params

    async def test_session_held_true_skips_acquire_and_stores_nothing(
        self, session_factory,
    ):
        """`start_run()`'s per-iteration calls (`_session_held=True`)
        must never acquire a second time or write a second history row
        — covered at the unit level here via a direct `_session_held`
        call; `start_run()`'s own once-per-run acquire (anonymous,
        `params=None` by design) is unit-covered separately below."""
        from backend.api.algo.sim.driver import SimDriver

        sim = SimDriver.instance()
        sim.active = False
        sim._session_value = "sentinel-untouched"
        with patch.object(
            sim, "_sd_acquire_session_or_raise", new=AsyncMock(),
        ) as acquire_mock:
            with pytest.raises(Exception):
                # Will fail later in start() (unknown scenario) but the
                # assertion we care about is BEFORE that: acquire must
                # not have been called at all.
                await sim.start("unknown-slug-held", _session_held=True)
        acquire_mock.assert_not_awaited()
        sim._session_value = None


class TestStartRunOmitsStartParams:
    async def test_start_run_anonymous_acquire_passes_no_params(self, session_factory):
        """`start_run()`'s own once-per-run acquire (line ~1761 in
        `sim/driver.py` as of this sprint) must keep passing no
        `params` — a multi-iteration run already has its own, separate
        replay mechanism (`SimIteration.params_json`); this column must
        stay `None` for that session row, never a duplicate store."""
        from backend.api.algo.sim.driver import SimDriver

        sim = SimDriver.instance()
        sim.active = False
        sim._run_active = False
        sim._session_value = None
        acquire_mock = AsyncMock()
        with patch.object(sim, "_sd_acquire_session_or_raise", acquire_mock), \
             patch("backend.api.algo.sim.driver.assert_enabled", return_value=None), \
             patch("backend.api.algo.sim.driver.get_scenario",
                   return_value={"slug": "fake-regime"}), \
             patch.object(sim, "_iteration_scheduler", new=AsyncMock()):
            await sim.start_run(
                iterations=1, max_minutes=1, regimes=["fake-regime"],
                agent_ids=None, seed=None, force_close_on_timeout=False,
                seed_mode="scripted", rate_ms=None, spread_pct=None,
                custom_positions=None,
            )
            await asyncio.sleep(0)  # let the mocked scheduler task settle
        acquire_mock.assert_awaited_once()
        _, kwargs = acquire_mock.call_args
        assert kwargs.get("params") is None
        sim._run_active = False
        sim._session_value = None


class TestReplayDriverBuildsStartParams:
    async def test_start_params_match_what_was_actually_passed(self, session_factory):
        """Uses a mocked `_fetch_all_history` that leaves `_candles`
        empty, forcing the post-acquire "no historical data" failure —
        same precedent as `test_mode_session_ownership.py`'s own
        `test_replay_start_failure_after_acquire_releases_the_session`."""
        from backend.api.algo.replay.driver import ReplayDriver

        await _seed_free_row(session_factory)
        drv = ReplayDriver()
        drv.active = False
        drv._session_value = None
        with _patch_async_session(session_factory), \
             patch("backend.shared.helpers.utils.is_prod_branch", return_value=False), \
             patch("backend.shared.helpers.utils.is_enabled", return_value=True), \
             patch.object(drv, "_fetch_all_history", return_value=None):
            with pytest.raises(RuntimeError, match="No historical data"):
                await drv.start(
                    symbols=["NIFTY", "BANKNIFTY"],
                    date_from=date(2026, 1, 1),
                    date_to=date(2026, 1, 10),
                    interval="15minute",
                    rate_ms=250,
                    agent_ids=[7],
                    spread_pct=0.15,
                    user="grace",
                    role="admin",
                )

        async def _latest():
            from sqlalchemy import select, desc
            async with session_factory() as s:
                return (await s.execute(
                    select(ModeSession).order_by(desc(ModeSession.id)).limit(1)
                )).scalar_one_or_none()
        row = await _latest()
        assert row.start_params == {
            "symbols": ["NIFTY", "BANKNIFTY"],
            "date_from": "2026-01-01",
            "date_to": "2026-01-10",
            "interval": "15minute",
            "rate_ms": 250,
            "agent_ids": [7],
            "spread_pct": 0.15,
        }
        # `spread_pct` must be stored EXACTLY as passed to `start()` —
        # the route layer (`/api/replay/start`) never converts percent
        # to fraction for replay (unlike `/api/simulator/start`'s own
        # `spread_fraction` conversion), so there is nothing to
        # re-convert here.
        assert row.start_params["spread_pct"] == 0.15


# ---------------------------------------------------------------------------
# 5. `POST /sessions/{id}/replay` — the new endpoint
# ---------------------------------------------------------------------------

class TestReplaySessionEndpoint:
    async def test_404_unknown_session(self, session_factory):
        with _patch_async_session(session_factory):
            with pytest.raises(Exception) as exc_info:
                await execmod.ExecutionController.replay_session.fn(
                    None, 999999, execmod.SessionReplayRequest(), None,
                )
        assert getattr(exc_info.value, "status_code", None) == 404

    async def test_400_for_paper_mode(self, session_factory):
        sid = await _insert_session_row(session_factory, mode="paper", start_params=None)
        with _patch_async_session(session_factory):
            with pytest.raises(Exception) as exc_info:
                await execmod.ExecutionController.replay_session.fn(
                    None, sid, execmod.SessionReplayRequest(), None,
                )
        assert exc_info.value.status_code == 400
        assert "paper/shadow" in exc_info.value.detail

    async def test_400_for_shadow_mode(self, session_factory):
        sid = await _insert_session_row(session_factory, mode="shadow", start_params=None)
        with _patch_async_session(session_factory):
            with pytest.raises(Exception) as exc_info:
                await execmod.ExecutionController.replay_session.fn(
                    None, sid, execmod.SessionReplayRequest(), None,
                )
        assert exc_info.value.status_code == 400

    async def test_400_for_null_start_params_sim(self, session_factory):
        sid = await _insert_session_row(session_factory, mode="sim", start_params=None)
        with _patch_async_session(session_factory):
            with pytest.raises(Exception) as exc_info:
                await execmod.ExecutionController.replay_session.fn(
                    None, sid, execmod.SessionReplayRequest(), None,
                )
        assert exc_info.value.status_code == 400
        assert "Nothing to replay" in exc_info.value.detail

    async def test_sim_success_forwards_params_to_driver(self, session_factory):
        params = {
            "scenario_slug": "demo-scenario", "rate_ms": 1000,
            "seed_mode": "live", "only_agent_ids": None,
            "positions_every_n_ticks": None, "market_state_override": None,
            "inline_scenario": None, "pct_overrides": None,
            "symbol_filter": None, "spread_pct": 0.1,
            "custom_positions": None, "walk_drift": None,
            "walk_vol": None, "walk_seed": None,
            "chase_max_attempts": None, "inputs": None, "accounts": None,
        }
        sid = await _insert_session_row(session_factory, mode="sim", start_params=params)
        fake_driver = MagicMock()
        fake_driver.start = AsyncMock(return_value={"active": True})
        with _patch_async_session(session_factory), \
             patch("backend.api.algo.sim.driver.get_driver", return_value=fake_driver), \
             patch("backend.api.routes.simulator._sim_prewarm_special_sessions",
                   new=AsyncMock()), \
             patch("backend.api.routes.simulator._market_hours_block_check",
                   return_value=None):
            result = await execmod.ExecutionController.replay_session.fn(
                None, sid, execmod.SessionReplayRequest(force=True), None,
            )
        assert result == {"active": True}
        fake_driver.start.assert_awaited_once()
        _, kwargs = fake_driver.start.call_args
        assert kwargs["scenario_slug"] == "demo-scenario"
        assert kwargs["rate_ms"] == 1000
        assert kwargs["force"] is True
        # Anonymous caller (request=None) resolves to (None, None).
        assert kwargs["user"] is None
        assert kwargs["role"] is None

    async def test_replay_success_forwards_params_and_reconstructs_dates(
        self, session_factory,
    ):
        params = {
            "symbols": ["NIFTY"], "date_from": "2026-02-01",
            "date_to": "2026-02-05", "interval": "5minute",
            "rate_ms": 100, "agent_ids": None, "spread_pct": 0.1,
        }
        sid = await _insert_session_row(session_factory, mode="replay", start_params=params)
        fake_driver = MagicMock()
        fake_driver.start = AsyncMock(return_value={"active": True})
        with _patch_async_session(session_factory), \
             patch("backend.api.algo.replay.driver.get_replay_driver",
                   return_value=fake_driver):
            result = await execmod.ExecutionController.replay_session.fn(
                None, sid, execmod.SessionReplayRequest(), None,
            )
        assert result == {"active": True}
        fake_driver.start.assert_awaited_once()
        _, kwargs = fake_driver.start.call_args
        assert kwargs["date_from"] == date(2026, 2, 1)
        assert kwargs["date_to"] == date(2026, 2, 5)
        assert kwargs["symbols"] == ["NIFTY"]
        assert kwargs["spread_pct"] == 0.1
        assert kwargs["force"] is False

    async def test_409_genuine_conflict_from_real_acquire(self, session_factory):
        """Real conflict, not a mocked exception — seeds a genuinely
        occupied `execution.active_session` row, then lets `SimDriver.
        start()`'s own real `_sd_acquire_session_or_raise()` hit the
        real CAS and raise `ModeSessionConflict` for real."""
        from backend.api.algo.sim.driver import SimDriver

        await _seed_occupied_row(session_factory, mode="sim", owner="bob")
        params = {
            "scenario_slug": "demo-scenario", "rate_ms": 1000,
            "seed_mode": "scripted", "only_agent_ids": None,
            "positions_every_n_ticks": None, "market_state_override": None,
            "inline_scenario": None, "pct_overrides": None,
            "symbol_filter": None, "spread_pct": None,
            "custom_positions": None, "walk_drift": None,
            "walk_vol": None, "walk_seed": None,
            "chase_max_attempts": None, "inputs": None, "accounts": None,
        }
        sid = await _insert_session_row(session_factory, mode="sim", start_params=params)

        real_sim = SimDriver.instance()
        real_sim.active = False
        real_sim._session_value = None
        with _patch_async_session(session_factory), \
             patch("backend.api.algo.sim.driver.get_driver", return_value=real_sim), \
             patch("backend.api.algo.sim.driver.assert_enabled", return_value=None), \
             patch("backend.api.routes.simulator._sim_prewarm_special_sessions",
                   new=AsyncMock()), \
             patch("backend.api.routes.simulator._market_hours_block_check",
                   return_value=None):
            with pytest.raises(Exception) as exc_info:
                await execmod.ExecutionController.replay_session.fn(
                    None, sid, execmod.SessionReplayRequest(force=False), None,
                )
        assert exc_info.value.status_code == 409
        assert "bob" in exc_info.value.detail
        real_sim.active = False
        real_sim._session_value = None

    async def test_type_error_from_stale_params_shape_maps_to_400(self, session_factory):
        """A stored params shape that no longer matches the CURRENT
        driver signature (e.g. a future kwarg rename) must map to 400,
        never a bare 500."""
        params = {"scenario_slug": "x", "some_retired_kwarg": "boom"}
        sid = await _insert_session_row(session_factory, mode="sim", start_params=params)
        fake_driver = MagicMock()
        fake_driver.start = AsyncMock(
            side_effect=TypeError("start() got an unexpected keyword argument 'some_retired_kwarg'")
        )
        with _patch_async_session(session_factory), \
             patch("backend.api.algo.sim.driver.get_driver", return_value=fake_driver), \
             patch("backend.api.routes.simulator._sim_prewarm_special_sessions",
                   new=AsyncMock()), \
             patch("backend.api.routes.simulator._market_hours_block_check",
                   return_value=None):
            with pytest.raises(Exception) as exc_info:
                await execmod.ExecutionController.replay_session.fn(
                    None, sid, execmod.SessionReplayRequest(), None,
                )
        assert exc_info.value.status_code == 400
        assert "incompatible with current driver signature" in exc_info.value.detail

    async def test_simguarderror_runtimeerror_subclass_maps_to_400(self, session_factory):
        """`SimGuardError` IS a `RuntimeError` subclass — must be caught
        by the generic `(RuntimeError, ValueError)` branch, never
        unhandled."""
        from backend.api.algo.sim.driver import SimGuardError

        params = {"scenario_slug": "x"}
        sid = await _insert_session_row(session_factory, mode="sim", start_params=params)
        fake_driver = MagicMock()
        fake_driver.start = AsyncMock(side_effect=SimGuardError("Sim is already running."))
        with _patch_async_session(session_factory), \
             patch("backend.api.algo.sim.driver.get_driver", return_value=fake_driver), \
             patch("backend.api.routes.simulator._sim_prewarm_special_sessions",
                   new=AsyncMock()), \
             patch("backend.api.routes.simulator._market_hours_block_check",
                   return_value=None):
            with pytest.raises(Exception) as exc_info:
                await execmod.ExecutionController.replay_session.fn(
                    None, sid, execmod.SessionReplayRequest(), None,
                )
        assert exc_info.value.status_code == 400


# ---------------------------------------------------------------------------
# 6. `ModeSessionInfo.has_start_params` — additive list-endpoint field
# ---------------------------------------------------------------------------

class TestHasStartParamsListField:
    async def test_true_when_present_false_when_absent(self, session_factory):
        sid_with = await _insert_session_row(
            session_factory, mode="sim", start_params={"scenario_slug": "x"},
        )
        sid_without = await _insert_session_row(
            session_factory, mode="paper", start_params=None,
        )
        with _patch_async_session(session_factory):
            resp = await execmod.ExecutionController.list_sessions.fn(None, limit=50)
        by_id = {row.id: row for row in resp.sessions}
        assert by_id[sid_with].has_start_params is True
        assert by_id[sid_without].has_start_params is False
