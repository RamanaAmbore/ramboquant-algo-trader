"""
Tests for Sprint 14 (D3) — system-wide sim/replay session ownership.

Only ONE non-live session (sim OR replay) may be active system-wide at a
time. This file covers `backend/api/routes/execution.py`'s
`acquire_mode_session()` / `release_mode_session()` / `_cas_acquire()` /
`current_mode_session()` / `release_stale_sessions_on_boot()`, the
cross-driver mutual-exclusion wiring in `SimDriver.start()` /
`ReplayDriver.start()`, the `/api/admin/settings/{key}` PATCH/reset
denylist, and the route-layer 409 mapping.

DB tests use a real, FILE-BACKED SQLite engine (not `:memory:`) so
genuinely concurrent asyncio tasks each get their own real connection to
the SAME on-disk database. A `StaticPool`-backed `:memory:` engine would
instead hand every connection checkout the IDENTICAL connection object,
which would prove nothing about the real `UPDATE ... WHERE value=''`
atomicity this module relies on — see `TestRealConcurrencyProof`'s own
docstring for why that distinction matters here specifically.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import pytest_asyncio
from sqlalchemy import JSON, Column, DateTime, Integer, MetaData, String, Table, Text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from backend.api.models import Setting
from backend.api.routes import execution as execmod
from backend.api.routes.settings import _EXECUTION_OWNED_KEYS

pytestmark = pytest.mark.asyncio


# ---------------------------------------------------------------------------
# Shared file-backed SQLite fixture
# ---------------------------------------------------------------------------

def _build_settings_table(meta: MetaData) -> Table:
    """SQLite-compatible substitute for `Setting.__table__` — `schema`
    is Postgres-only JSONB, same precedent as
    `test_entry_baseline_reconcile.py`'s own `_build_settings_table`.
    `select(Setting)`/`update(Setting)` against this table work because
    SQLAlchemy compiles by table/column NAME at execution time, not by
    Python object identity — the full real column set is present here."""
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
async def session_factory(tmp_path):
    meta = MetaData()
    _build_settings_table(meta)
    db_path = tmp_path / "session_ownership.sqlite3"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_path}")
    async with engine.begin() as conn:
        await conn.run_sync(meta.create_all)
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


async def _read_row(factory) -> "Setting | None":
    from sqlalchemy import select
    async with factory() as s:
        return (await s.execute(
            select(Setting).where(Setting.key == execmod._SESSION_KEY)
        )).scalar_one_or_none()


def _occupied(mode="sim", owner="alice", role="admin", boot_id="boot-a",
              started_at="2026-01-01T00:00:00+00:00") -> str:
    return json.dumps({
        "mode": mode, "owner": owner, "owner_role": role,
        "started_at": started_at, "boot_id": boot_id,
    })


# ---------------------------------------------------------------------------
# acquire_mode_session / release_mode_session / current_mode_session
# ---------------------------------------------------------------------------

class TestAcquireWhenFree:
    async def test_acquire_when_free_succeeds(self, session_factory):
        await _seed_row(session_factory, "")
        with _patch_async_session(session_factory):
            session = await execmod.acquire_mode_session("bob", "admin", "sim")
        assert session["mode"] == "sim"
        assert session["owner"] == "bob"
        assert session["owner_role"] == "admin"
        assert session["_raw_value"]
        row = await _read_row(session_factory)
        assert json.loads(row.value)["owner"] == "bob"

    async def test_acquire_when_row_absent_inserts_it(self, session_factory):
        # No _seed_row call — the row genuinely does not exist yet.
        with _patch_async_session(session_factory):
            session = await execmod.acquire_mode_session("carol", "admin", "replay")
        assert session["mode"] == "replay"
        row = await _read_row(session_factory)
        assert row is not None
        assert json.loads(row.value)["owner"] == "carol"


class TestAcquireWhenOccupied:
    async def test_acquire_when_occupied_raises_conflict_with_right_fields(
        self, session_factory,
    ):
        await _seed_row(session_factory, _occupied(
            mode="sim", owner="alice", role="admin",
            started_at="2026-05-01T10:00:00+00:00",
        ))
        with _patch_async_session(session_factory):
            with pytest.raises(execmod.ModeSessionConflict) as exc_info:
                await execmod.acquire_mode_session("bob", "admin", "replay")
        e = exc_info.value
        assert e.mode == "sim"
        assert e.owner == "alice"
        assert e.started_at == "2026-05-01T10:00:00+00:00"
        assert e.owner_role == "admin"
        # Occupying row must be left untouched by a failed acquire.
        row = await _read_row(session_factory)
        assert row.value == _occupied(
            mode="sim", owner="alice", role="admin",
            started_at="2026-05-01T10:00:00+00:00",
        )

    async def test_mode_session_conflict_is_a_plain_exception(self):
        """Must never subclass RuntimeError/ValueError/SimGuardError — a
        route that catches one of those to map it to HTTP 400 would
        otherwise silently swallow the 409 this exception is meant to
        produce."""
        assert execmod.ModeSessionConflict.__bases__ == (Exception,)

    async def test_acquire_force_admin_overwrites_and_logs_warning(
        self, session_factory,
    ):
        await _seed_row(session_factory, _occupied(owner="alice", role="admin"))
        with _patch_async_session(session_factory), \
             patch.object(execmod, "logger") as mock_logger:
            session = await execmod.acquire_mode_session(
                "bob", "admin", "replay", force=True,
            )
        assert session["owner"] == "bob"
        assert session["mode"] == "replay"
        warning_texts = [str(c.args[0]) for c in mock_logger.warning.call_args_list]
        assert any("FORCE takeover" in t for t in warning_texts)
        assert any("alice" in t and "bob" in t for t in warning_texts)

    async def test_acquire_force_non_admin_still_raises(self, session_factory):
        await _seed_row(session_factory, _occupied(owner="alice", role="admin"))
        with _patch_async_session(session_factory):
            with pytest.raises(execmod.ModeSessionConflict):
                await execmod.acquire_mode_session(
                    "bob", "risk", "replay", force=True,
                )
        row = await _read_row(session_factory)
        assert json.loads(row.value)["owner"] == "alice"


class TestRelease:
    async def test_release_when_occupied_succeeds(self, session_factory):
        raw = _occupied(owner="alice", mode="sim")
        await _seed_row(session_factory, raw)
        with _patch_async_session(session_factory):
            ok = await execmod.release_mode_session(expected_value=raw)
        assert ok is True
        row = await _read_row(session_factory)
        assert row.value == ""

    async def test_release_when_already_free_is_a_safe_noop(self, session_factory):
        await _seed_row(session_factory, "")
        with _patch_async_session(session_factory):
            ok = await execmod.release_mode_session(mode="sim")
        assert ok is False

    async def test_release_exact_value_mismatch_is_a_noop(self, session_factory):
        """A stop() racing a brand-new acquire from a different caller
        must never clear the WRONG session — exact-match CAS only
        releases when the stored value is byte-identical to what this
        caller's own acquire wrote."""
        current = _occupied(owner="someone-new", mode="replay")
        await _seed_row(session_factory, current)
        stale = _occupied(owner="alice", mode="sim")
        with _patch_async_session(session_factory):
            ok = await execmod.release_mode_session(expected_value=stale)
        assert ok is False
        row = await _read_row(session_factory)
        assert row.value == current

    async def test_release_with_mode_filter_mismatch_is_a_noop(self, session_factory):
        raw = _occupied(mode="replay", owner="alice")
        await _seed_row(session_factory, raw)
        with _patch_async_session(session_factory):
            ok = await execmod.release_mode_session(mode="sim")
        assert ok is False
        row = await _read_row(session_factory)
        assert row.value == raw

    async def test_release_with_matching_mode_filter_succeeds(self, session_factory):
        raw = _occupied(mode="sim", owner="alice")
        await _seed_row(session_factory, raw)
        with _patch_async_session(session_factory):
            ok = await execmod.release_mode_session(mode="sim")
        assert ok is True


class TestCurrentModeSession:
    async def test_current_mode_session_returns_parsed_dict(self, session_factory):
        await _seed_row(session_factory, _occupied(owner="alice"))
        with _patch_async_session(session_factory):
            session = await execmod.current_mode_session()
        assert session["owner"] == "alice"

    async def test_current_mode_session_empty_value_returns_none(self, session_factory):
        await _seed_row(session_factory, "")
        with _patch_async_session(session_factory):
            assert await execmod.current_mode_session() is None

    async def test_current_mode_session_absent_row_returns_none(self, session_factory):
        with _patch_async_session(session_factory):
            assert await execmod.current_mode_session() is None

    async def test_current_mode_session_malformed_json_returns_none(self, session_factory):
        await _seed_row(session_factory, "{not json")
        with _patch_async_session(session_factory):
            assert await execmod.current_mode_session() is None

    async def test_current_mode_session_non_dict_json_returns_none(self, session_factory):
        await _seed_row(session_factory, json.dumps([1, 2, 3]))
        with _patch_async_session(session_factory):
            assert await execmod.current_mode_session() is None


# ---------------------------------------------------------------------------
# Real cross-connection atomicity proof
# ---------------------------------------------------------------------------

class TestRealConcurrencyProof:
    """The sprint's own explicitly-named test case: ten concurrent
    acquires against the SAME real DB table must leave exactly one
    winner. Run twice:
      1. Directly against `_cas_acquire` (no `_SESSION_LOCK`) — the
         real proof. If `_cas_acquire`'s `UPDATE ... WHERE value=''`
         were not genuinely atomic (e.g. a naive SELECT-then-UPDATE),
         a file-backed SQLite DB with ten real concurrent connections
         racing on it would expose the race (two winners, or a
         crashed/corrupted write) — a `StaticPool`-backed `:memory:`
         engine would instead silently serialize everything through one
         shared connection object and could never catch this class of
         bug, which is why this fixture is deliberately file-backed.
      2. Through the public `acquire_mode_session` (with the module
         lock) — a sanity companion, not the real proof (the
         process-local lock alone would make this pass even with a
         non-atomic `_cas_acquire`).
    """

    async def test_ten_concurrent_cas_acquires_exactly_one_wins(self, session_factory):
        await _seed_row(session_factory, "")
        with _patch_async_session(session_factory):
            results = await asyncio.gather(
                *[
                    execmod._cas_acquire("sim", f"user-{i}", "admin")
                    for i in range(10)
                ],
                return_exceptions=True,
            )
        wins = [r for r in results if not isinstance(r, Exception)]
        conflicts = [r for r in results if isinstance(r, execmod.ModeSessionConflict)]
        other_errors = [
            r for r in results
            if isinstance(r, Exception) and not isinstance(r, execmod.ModeSessionConflict)
        ]
        assert other_errors == [], f"unexpected exception types: {other_errors}"
        assert len(wins) == 1, f"expected exactly one winner, got {len(wins)}: {wins}"
        assert len(conflicts) == 9

        row = await _read_row(session_factory)
        stored = json.loads(row.value)
        assert stored["owner"] == wins[0]["owner"]

    async def test_ten_concurrent_public_acquires_exactly_one_wins(self, session_factory):
        await _seed_row(session_factory, "")
        with _patch_async_session(session_factory):
            results = await asyncio.gather(
                *[
                    execmod.acquire_mode_session(f"user-{i}", "admin", "replay")
                    for i in range(10)
                ],
                return_exceptions=True,
            )
        wins = [r for r in results if not isinstance(r, Exception)]
        conflicts = [r for r in results if isinstance(r, execmod.ModeSessionConflict)]
        assert len(wins) == 1
        assert len(conflicts) == 9


# ---------------------------------------------------------------------------
# Boot-time stale-session recovery
# ---------------------------------------------------------------------------

class TestReleaseStaleSessionsOnBoot:
    async def test_stale_sim_row_with_foreign_boot_id_is_cleared(self, session_factory):
        await _seed_row(session_factory, _occupied(mode="sim", boot_id="some-other-boot"))
        with _patch_async_session(session_factory):
            await execmod.release_stale_sessions_on_boot()
        row = await _read_row(session_factory)
        assert row.value == ""

    async def test_stale_replay_row_with_foreign_boot_id_is_cleared(self, session_factory):
        await _seed_row(session_factory, _occupied(mode="replay", boot_id="some-other-boot"))
        with _patch_async_session(session_factory):
            await execmod.release_stale_sessions_on_boot()
        row = await _read_row(session_factory)
        assert row.value == ""

    async def test_paper_row_is_left_untouched(self, session_factory):
        raw = _occupied(mode="paper", boot_id="some-other-boot")
        await _seed_row(session_factory, raw)
        with _patch_async_session(session_factory):
            await execmod.release_stale_sessions_on_boot()
        row = await _read_row(session_factory)
        assert row.value == raw

    async def test_row_with_this_process_own_boot_id_is_left_untouched(self, session_factory):
        raw = _occupied(mode="sim", boot_id=execmod.BOOT_ID)
        await _seed_row(session_factory, raw)
        with _patch_async_session(session_factory):
            await execmod.release_stale_sessions_on_boot()
        row = await _read_row(session_factory)
        assert row.value == raw

    async def test_empty_row_is_a_noop(self, session_factory):
        await _seed_row(session_factory, "")
        with _patch_async_session(session_factory):
            await execmod.release_stale_sessions_on_boot()  # must not raise
        row = await _read_row(session_factory)
        assert row.value == ""

    async def test_absent_row_is_a_noop(self, session_factory):
        with _patch_async_session(session_factory):
            await execmod.release_stale_sessions_on_boot()  # must not raise
        assert await _read_row(session_factory) is None


# ---------------------------------------------------------------------------
# Cross-driver mutual exclusion — SimDriver vs ReplayDriver
# ---------------------------------------------------------------------------

class TestCrossDriverMutualExclusion:
    """The actual point of this sprint: SimDriver and ReplayDriver fight
    over the SAME session row."""

    async def test_sim_start_conflicts_while_replay_holds_the_session(
        self, session_factory,
    ):
        from backend.api.algo.sim.driver import SimDriver

        await _seed_row(session_factory, _occupied(mode="replay", owner="alice"))
        sim = SimDriver.instance()
        sim.active = False
        sim._session_value = None
        with _patch_async_session(session_factory), \
             patch("backend.api.algo.sim.driver.assert_enabled", return_value=None):
            with pytest.raises(execmod.ModeSessionConflict) as exc_info:
                await sim.start("nonexistent-scenario-slug")
        assert exc_info.value.mode == "replay"
        assert exc_info.value.owner == "alice"
        # The failed acquire attempt must not have flipped `active`.
        assert sim.active is False
        assert sim._session_value is None

    async def test_replay_start_conflicts_while_sim_holds_the_session(
        self, session_factory,
    ):
        from datetime import date
        from backend.api.algo.replay.driver import ReplayDriver

        await _seed_row(session_factory, _occupied(mode="sim", owner="bob"))
        drv = ReplayDriver()
        with _patch_async_session(session_factory), \
             patch("backend.shared.helpers.utils.is_prod_branch", return_value=False), \
             patch("backend.shared.helpers.utils.is_enabled", return_value=True):
            with pytest.raises(execmod.ModeSessionConflict) as exc_info:
                await drv.start(
                    symbols=["NIFTY"], date_from=date(2024, 1, 1), date_to=date(2024, 1, 2),
                )
        assert exc_info.value.mode == "sim"
        assert exc_info.value.owner == "bob"
        assert drv.active is False
        assert drv._session_value is None

    async def test_sim_start_failure_after_acquire_releases_the_session(
        self, session_factory,
    ):
        """A start() that acquires the session and then fails for an
        unrelated reason (here: an unknown scenario slug) must not leave
        the system-wide lock held by a run that never actually
        started."""
        from backend.api.algo.sim.driver import SimDriver, SimGuardError

        await _seed_row(session_factory, "")
        sim = SimDriver.instance()
        sim.active = False
        sim._session_value = None
        with _patch_async_session(session_factory), \
             patch("backend.api.algo.sim.driver.assert_enabled", return_value=None):
            with pytest.raises(SimGuardError):
                await sim.start("totally-unknown-scenario-slug-xyz")
        assert sim._session_value is None
        row = await _read_row(session_factory)
        assert row.value == "", "a failed start() must release what it acquired"

    async def test_replay_start_failure_after_acquire_releases_the_session(
        self, session_factory,
    ):
        """Same guarantee for ReplayDriver — `date_from > date_to`
        raises AFTER... no, actually raises BEFORE acquire (it's an
        input-validation guard). Use a genuinely post-acquire failure:
        no historical data found for the symbols/dates."""
        from backend.api.algo.replay.driver import ReplayDriver
        from datetime import date

        await _seed_row(session_factory, "")
        drv = ReplayDriver()
        with _patch_async_session(session_factory), \
             patch("backend.shared.helpers.utils.is_prod_branch", return_value=False), \
             patch("backend.shared.helpers.utils.is_enabled", return_value=True), \
             patch.object(drv, "_fetch_all_history", return_value=None):
            with pytest.raises(RuntimeError, match="No historical data"):
                await drv.start(
                    symbols=["NIFTY"], date_from=date(2024, 1, 1), date_to=date(2024, 1, 2),
                )
        assert drv._session_value is None
        row = await _read_row(session_factory)
        assert row.value == ""


# ---------------------------------------------------------------------------
# /api/admin/settings/{key} PATCH + reset denylist
# ---------------------------------------------------------------------------

class TestSettingsOwnedKeyDenylist:
    @pytest.mark.parametrize("key", sorted(_EXECUTION_OWNED_KEYS))
    async def test_patch_on_owned_key_is_refused(self, key):
        from litestar.exceptions import HTTPException
        from backend.api.routes.settings import SettingsController, SettingPatch

        controller = SettingsController.__new__(SettingsController)
        update_fn = SettingsController.update.fn
        with pytest.raises(HTTPException) as exc_info:
            await update_fn(controller, key, SettingPatch(value="true"))
        assert exc_info.value.status_code == 400

    @pytest.mark.parametrize("key", sorted(_EXECUTION_OWNED_KEYS))
    async def test_reset_on_owned_key_is_refused(self, key):
        from litestar.exceptions import HTTPException
        from backend.api.routes.settings import SettingsController

        controller = SettingsController.__new__(SettingsController)
        reset_fn = SettingsController.reset.fn
        with pytest.raises(HTTPException) as exc_info:
            await reset_fn(controller, key)
        assert exc_info.value.status_code == 400

    async def test_patch_on_unrelated_key_still_works(self, session_factory):
        """Regression — the denylist must not accidentally catch every
        key, only the five execution-owned ones."""
        from backend.api.routes.settings import SettingsController, SettingPatch

        async with session_factory() as s:
            s.add(Setting(
                category="simulator", key="simulator.default_spread_pct",
                value_type="float", value="0.1", default_value="0.1",
                description="",
            ))
            await s.commit()

        controller = SettingsController.__new__(SettingsController)
        update_fn = SettingsController.update.fn
        with patch("backend.api.routes.settings.async_session", new=session_factory), \
             patch("backend.api.routes.settings.invalidate_cache"):
            info = await update_fn(
                controller, "simulator.default_spread_pct", SettingPatch(value="0.2"),
            )
        assert info.value == "0.2"


# ---------------------------------------------------------------------------
# Route-layer 409 mapping + force=true end-to-end
# ---------------------------------------------------------------------------

def _fake_request(sub="alice", role="admin"):
    req = MagicMock()
    req.state.token_payload = {"sub": sub, "role": role}
    return req


class TestSimulatorRouteConflictMapping:
    async def test_start_maps_mode_session_conflict_to_409(self):
        from backend.api.routes.simulator import SimulatorController, SimStartRequest

        controller = SimulatorController.__new__(SimulatorController)
        start_fn = SimulatorController.start.fn
        conflict = execmod.ModeSessionConflict(
            owner="bob", mode="replay", started_at="2026-01-01T00:00:00+00:00",
        )
        mock_driver = MagicMock()
        mock_driver.start = AsyncMock(side_effect=conflict)

        with patch("backend.api.routes.simulator._sim_prewarm_special_sessions", AsyncMock()), \
             patch("backend.api.routes.simulator._market_hours_block_check"), \
             patch("backend.api.routes.simulator.get_driver", return_value=mock_driver):
            from litestar.exceptions import HTTPException
            with pytest.raises(HTTPException) as exc_info:
                await start_fn(
                    controller, SimStartRequest(scenario="crash"), _fake_request(),
                )
        assert exc_info.value.status_code == 409
        assert "replay session owned by bob" in exc_info.value.detail
        assert "force=true" in exc_info.value.detail

    async def test_start_threads_force_and_identity_through_to_driver(self):
        from backend.api.routes.simulator import SimulatorController, SimStartRequest

        controller = SimulatorController.__new__(SimulatorController)
        start_fn = SimulatorController.start.fn
        mock_driver = MagicMock()
        mock_driver.start = AsyncMock(return_value={"active": True})

        with patch("backend.api.routes.simulator._sim_prewarm_special_sessions", AsyncMock()), \
             patch("backend.api.routes.simulator._market_hours_block_check"), \
             patch("backend.api.routes.simulator.get_driver", return_value=mock_driver):
            await start_fn(
                controller,
                SimStartRequest(scenario="crash", force=True),
                _fake_request(sub="carol", role="admin"),
            )
        _, kwargs = mock_driver.start.call_args
        assert kwargs["force"] is True
        assert kwargs["user"] == "carol"
        assert kwargs["role"] == "admin"


class TestReplayRouteConflictMapping:
    async def test_start_maps_mode_session_conflict_to_409(self):
        from backend.api.routes.replay import ReplayController, ReplayStartRequest

        controller = ReplayController.__new__(ReplayController)
        start_fn = ReplayController.start.fn
        conflict = execmod.ModeSessionConflict(
            owner="alice", mode="sim", started_at="2026-02-01T00:00:00+00:00",
        )
        mock_driver = MagicMock()
        mock_driver.start = AsyncMock(side_effect=conflict)

        with patch("backend.api.routes.replay.get_replay_driver", return_value=mock_driver):
            from litestar.exceptions import HTTPException
            with pytest.raises(HTTPException) as exc_info:
                await start_fn(
                    controller,
                    ReplayStartRequest(
                        symbols=["NIFTY"], date_from="2024-01-01", date_to="2024-01-02",
                    ),
                    _fake_request(),
                )
        assert exc_info.value.status_code == 409
        assert "sim session owned by alice" in exc_info.value.detail

    async def test_start_threads_force_and_identity_through_to_driver(self):
        from backend.api.routes.replay import ReplayController, ReplayStartRequest

        controller = ReplayController.__new__(ReplayController)
        start_fn = ReplayController.start.fn
        mock_driver = MagicMock()
        mock_driver.start = AsyncMock(return_value={"active": True})

        with patch("backend.api.routes.replay.get_replay_driver", return_value=mock_driver):
            await start_fn(
                controller,
                ReplayStartRequest(
                    symbols=["NIFTY"], date_from="2024-01-01", date_to="2024-01-02",
                    force=True,
                ),
                _fake_request(sub="dave", role="admin"),
            )
        _, kwargs = mock_driver.start.call_args
        assert kwargs["force"] is True
        assert kwargs["user"] == "dave"
        assert kwargs["role"] == "admin"


# ---------------------------------------------------------------------------
# Sprint 15 — set_mode('paper'/'shadow') join the SAME unified exclusivity
# domain Sprint 14 built for sim/replay.
# ---------------------------------------------------------------------------

def _inactive_mock_driver():
    drv = MagicMock()
    drv.active = False
    return drv


@contextlib.contextmanager
def _dev_branch_patches():
    """Common dev-branch + settings-DB-bypass patches shared by every
    `set_mode('paper'/'shadow'/'idle')` test below, combined into ONE
    context manager (via `ExitStack`) so a call site can `with
    _patch_async_session(session_factory), _dev_branch_patches():` —
    `with` statements can't unpack a bare list of context managers with
    `*`, which is why this is a context manager itself rather than a
    plain list-returning helper."""
    with contextlib.ExitStack() as stack:
        stack.enter_context(patch("backend.shared.helpers.utils.config", {"deploy_branch": "dev"}))
        stack.enter_context(patch("backend.shared.helpers.utils._RESOLVED_DEPLOY_BRANCH", "dev"))
        stack.enter_context(patch("backend.shared.helpers.settings.set_bool", new=AsyncMock()))
        stack.enter_context(patch("backend.shared.helpers.settings.get_bool", return_value=False))
        stack.enter_context(patch("backend.shared.helpers.settings.reload_cache", new=AsyncMock()))
        stack.enter_context(
            patch("backend.api.routes.execution._maybe_rehydrate_ticker", new=AsyncMock())
        )
        stack.enter_context(patch(
            "backend.api.algo.replay.driver.get_replay_driver",
            return_value=_inactive_mock_driver(),
        ))
        stack.enter_context(patch(
            "backend.api.algo.sim.driver.get_driver",
            return_value=_inactive_mock_driver(),
        ))
        yield


class TestSetModePaperShadowAcquire:
    """`set_mode('paper')`/`set_mode('shadow')` acquire the SAME
    `execution.active_session` row `acquire_mode_session()` already
    guards for sim/replay — the unified-domain design decision (see
    `set_mode`'s own docstring in execution.py)."""

    async def test_set_mode_paper_acquires_session_with_caller_identity(
        self, session_factory,
    ):
        from backend.api.routes.execution import ExecutionController, ExecutionModeRequest

        await _seed_row(session_factory, "")
        controller = ExecutionController.__new__(ExecutionController)
        req = ExecutionModeRequest(mode="paper")
        set_mode_fn = ExecutionController.set_mode.fn

        with _patch_async_session(session_factory), \
             _dev_branch_patches():
            await set_mode_fn(controller, req, _fake_request(sub="alice", role="trader"))

        row = await _read_row(session_factory)
        stored = json.loads(row.value)
        assert stored["mode"] == "paper"
        assert stored["owner"] == "alice"
        assert stored["owner_role"] == "trader"

    async def test_set_mode_shadow_acquires_session_with_caller_identity(
        self, session_factory,
    ):
        from backend.api.routes.execution import ExecutionController, ExecutionModeRequest

        await _seed_row(session_factory, "")
        controller = ExecutionController.__new__(ExecutionController)
        req = ExecutionModeRequest(mode="shadow")
        set_mode_fn = ExecutionController.set_mode.fn

        with _patch_async_session(session_factory), \
             _dev_branch_patches():
            await set_mode_fn(controller, req, _fake_request(sub="carol", role="admin"))

        row = await _read_row(session_factory)
        stored = json.loads(row.value)
        assert stored["mode"] == "shadow"
        assert stored["owner"] == "carol"

    async def test_set_mode_paper_conflicts_while_shadow_already_held(
        self, session_factory,
    ):
        """A second operator picking PAPER while a DIFFERENT operator's
        SHADOW session is still active → HTTP 409, and the occupying row
        is left untouched (no partial/overwritten state)."""
        from litestar.exceptions import HTTPException
        from backend.api.routes.execution import ExecutionController, ExecutionModeRequest

        occupying = _occupied(mode="shadow", owner="alice", role="trader",
                               started_at="2026-05-01T10:00:00+00:00")
        await _seed_row(session_factory, occupying)
        controller = ExecutionController.__new__(ExecutionController)
        req = ExecutionModeRequest(mode="paper")
        set_mode_fn = ExecutionController.set_mode.fn

        with _patch_async_session(session_factory), \
             _dev_branch_patches():
            with pytest.raises(HTTPException) as exc_info:
                await set_mode_fn(controller, req, _fake_request(sub="bob", role="trader"))

        assert exc_info.value.status_code == 409
        assert "shadow session owned by alice" in exc_info.value.detail
        assert "force=true" in exc_info.value.detail

        row = await _read_row(session_factory)
        assert row.value == occupying

    async def test_set_mode_shadow_force_non_admin_still_conflicts(self, session_factory):
        from litestar.exceptions import HTTPException
        from backend.api.routes.execution import ExecutionController, ExecutionModeRequest

        await _seed_row(session_factory, _occupied(mode="paper", owner="alice", role="admin"))
        controller = ExecutionController.__new__(ExecutionController)
        req = ExecutionModeRequest(mode="shadow", force=True)
        set_mode_fn = ExecutionController.set_mode.fn

        with _patch_async_session(session_factory), \
             _dev_branch_patches():
            with pytest.raises(HTTPException) as exc_info:
                await set_mode_fn(controller, req, _fake_request(sub="bob", role="risk"))

        assert exc_info.value.status_code == 409
        row = await _read_row(session_factory)
        assert json.loads(row.value)["owner"] == "alice"

    async def test_set_mode_shadow_force_admin_takes_over_and_logs_warning(
        self, session_factory,
    ):
        """An admin passing `force=true` overwrites whoever currently
        holds the session and a WARNING names both parties — same
        `_cas_acquire()` behaviour Sprint 14 already proved, now reached
        via the navbar's own POST /mode."""
        from backend.api.routes.execution import ExecutionController, ExecutionModeRequest

        await _seed_row(session_factory, _occupied(mode="paper", owner="alice", role="trader"))
        controller = ExecutionController.__new__(ExecutionController)
        req = ExecutionModeRequest(mode="shadow", force=True)
        set_mode_fn = ExecutionController.set_mode.fn

        with _patch_async_session(session_factory), \
             patch.object(execmod, "logger") as mock_logger, \
             _dev_branch_patches():
            await set_mode_fn(controller, req, _fake_request(sub="bob", role="admin"))

        row = await _read_row(session_factory)
        stored = json.loads(row.value)
        assert stored["mode"] == "shadow"
        assert stored["owner"] == "bob"
        warning_texts = [str(c.args[0]) for c in mock_logger.warning.call_args_list]
        assert any("FORCE takeover" in t for t in warning_texts)
        assert any("alice" in t and "bob" in t for t in warning_texts)

    async def test_set_mode_paper_failure_after_acquire_releases_the_session(
        self, session_factory,
    ):
        """A `set_mode('paper')` that acquires the session and then fails
        for an unrelated reason must not leave the system-wide lock held
        by a mode switch that never actually completed — same release-
        on-failure safety net `SimDriver.start()` already uses."""
        from backend.api.routes.execution import ExecutionController, ExecutionModeRequest

        await _seed_row(session_factory, "")
        controller = ExecutionController.__new__(ExecutionController)
        req = ExecutionModeRequest(mode="paper")
        set_mode_fn = ExecutionController.set_mode.fn
        boom = AsyncMock(side_effect=RuntimeError("boom"))

        with _patch_async_session(session_factory), \
             patch("backend.shared.helpers.utils.config", {"deploy_branch": "dev"}), \
             patch("backend.shared.helpers.utils._RESOLVED_DEPLOY_BRANCH", "dev"), \
             patch("backend.api.routes.execution._stop_drivers", boom):
            with pytest.raises(RuntimeError, match="boom"):
                await set_mode_fn(controller, req)

        row = await _read_row(session_factory)
        assert row.value == "", "a failed set_mode('paper') must release what it acquired"


class TestSetModeIdleLiveHaltReleaseHeldSession:
    """`set_mode('idle'/'live'/'halt')` release whatever non-live session
    (paper/shadow — sim/replay are already released by `_stop_drivers()`
    itself) is currently held, matching the task's literal "Picking IDLE
    releases it" instruction extended symmetrically to LIVE/HALT (both
    already unconditionally stop any running sim/replay driver with no
    ownership check — see `_stop_drivers()`'s pre-existing callers)."""

    async def test_set_mode_idle_releases_held_paper_session(self, session_factory):
        from backend.api.routes.execution import ExecutionController, ExecutionModeRequest

        await _seed_row(session_factory, _occupied(mode="paper", owner="alice"))
        controller = ExecutionController.__new__(ExecutionController)
        req = ExecutionModeRequest(mode="idle")
        set_mode_fn = ExecutionController.set_mode.fn

        with _patch_async_session(session_factory), \
             patch("backend.api.routes.execution._stop_ticker_if_running"), \
             _dev_branch_patches():
            await set_mode_fn(controller, req)

        row = await _read_row(session_factory)
        assert row.value == ""

    async def test_set_mode_live_releases_held_shadow_session(self, session_factory):
        from backend.api.routes.execution import ExecutionController, ExecutionModeRequest

        await _seed_row(session_factory, _occupied(mode="shadow", owner="alice"))
        controller = ExecutionController.__new__(ExecutionController)
        req = ExecutionModeRequest(mode="live")
        set_mode_fn = ExecutionController.set_mode.fn

        with _patch_async_session(session_factory), \
             patch("backend.shared.helpers.utils.config", {"deploy_branch": "main"}), \
             patch("backend.shared.helpers.utils._RESOLVED_DEPLOY_BRANCH", "main"), \
             patch("backend.shared.helpers.settings.set_bool", new=AsyncMock()), \
             patch("backend.shared.helpers.settings.get_bool", return_value=False), \
             patch("backend.shared.helpers.settings.reload_cache", new=AsyncMock()), \
             patch("backend.api.routes.execution._stop_drivers", new=AsyncMock()):
            await set_mode_fn(controller, req)

        row = await _read_row(session_factory)
        assert row.value == ""

    async def test_set_mode_halt_releases_held_paper_session(self, session_factory):
        from backend.api.routes.execution import ExecutionController, ExecutionModeRequest

        await _seed_row(session_factory, _occupied(mode="paper", owner="alice"))
        controller = ExecutionController.__new__(ExecutionController)
        req = ExecutionModeRequest(mode="halt")
        set_mode_fn = ExecutionController.set_mode.fn

        with _patch_async_session(session_factory), \
             patch("backend.shared.helpers.utils.config", {"deploy_branch": "main"}), \
             patch("backend.shared.helpers.utils._RESOLVED_DEPLOY_BRANCH", "main"), \
             patch("backend.shared.helpers.settings.set_bool", new=AsyncMock()), \
             patch("backend.shared.helpers.settings.get_bool", return_value=False), \
             patch("backend.shared.helpers.settings.reload_cache", new=AsyncMock()), \
             patch("backend.api.routes.execution._stop_drivers", new=AsyncMock()):
            await set_mode_fn(controller, req)

        row = await _read_row(session_factory)
        assert row.value == ""

    async def test_set_mode_idle_on_a_free_session_is_a_safe_noop(self, session_factory):
        """Releasing when nothing is held must never raise."""
        from backend.api.routes.execution import ExecutionController, ExecutionModeRequest

        await _seed_row(session_factory, "")
        controller = ExecutionController.__new__(ExecutionController)
        req = ExecutionModeRequest(mode="idle")
        set_mode_fn = ExecutionController.set_mode.fn

        with _patch_async_session(session_factory), \
             patch("backend.api.routes.execution._stop_ticker_if_running"), \
             _dev_branch_patches():
            resp = await set_mode_fn(controller, req)  # must not raise

        row = await _read_row(session_factory)
        assert row.value == ""


class TestUnifiedDomainPaperVsLiveSimReplayDriver:
    """The sprint's own literal design-question scenario: picking PAPER
    from the navbar while a REAL `SimDriver` run is still active must now
    409 (previously a silent `_stop_drivers()` kill with zero ownership
    check) — proving paper/shadow and sim/replay share ONE exclusivity
    domain, not two separate ones."""

    async def test_set_mode_paper_conflicts_with_a_live_sim_run(self, session_factory):
        from litestar.exceptions import HTTPException
        from backend.api.algo.sim.driver import SimDriver
        from backend.api.routes.execution import ExecutionController, ExecutionModeRequest

        await _seed_row(session_factory, _occupied(mode="sim", owner="alice",
                                                     started_at="2026-06-01T09:00:00+00:00"))
        sim = SimDriver.instance()
        sim.active = True
        sim._session_value = _occupied(mode="sim", owner="alice")
        try:
            controller = ExecutionController.__new__(ExecutionController)
            req = ExecutionModeRequest(mode="paper")
            set_mode_fn = ExecutionController.set_mode.fn

            with _patch_async_session(session_factory), \
                 patch("backend.shared.helpers.utils.config", {"deploy_branch": "dev"}), \
                 patch("backend.shared.helpers.utils._RESOLVED_DEPLOY_BRANCH", "dev"), \
                 patch("backend.api.algo.replay.driver.get_replay_driver",
                       return_value=_inactive_mock_driver()), \
                 patch("backend.api.algo.sim.driver.get_driver", return_value=sim):
                with pytest.raises(HTTPException) as exc_info:
                    await set_mode_fn(controller, req, _fake_request(sub="bob", role="trader"))

            assert exc_info.value.status_code == 409
            assert "sim session owned by alice" in exc_info.value.detail
            # The conflicting acquire must never have touched the live
            # driver instance — it fails BEFORE `_stop_drivers()` runs.
            assert sim.active is True
        finally:
            sim.active = False
            sim._session_value = None

    async def test_set_mode_paper_force_admin_takeover_stops_the_live_sim_driver(
        self, session_factory,
    ):
        """A forced admin takeover doesn't just overwrite the settings
        row out from under a still-running driver — `_stop_drivers()`
        (unconditional in the `paper`/`shadow` branches, pre-existing
        behaviour) actually calls `.stop()` on the driver the force just
        took the session away from, in the SAME `set_mode` call."""
        from backend.api.algo.sim.driver import SimDriver
        from backend.api.routes.execution import ExecutionController, ExecutionModeRequest

        await _seed_row(session_factory, _occupied(mode="sim", owner="alice", role="admin"))
        sim = SimDriver.instance()
        sim.active = True
        sim._session_value = _occupied(mode="sim", owner="alice")
        stop_mock = AsyncMock()
        try:
            controller = ExecutionController.__new__(ExecutionController)
            req = ExecutionModeRequest(mode="paper", force=True)
            set_mode_fn = ExecutionController.set_mode.fn

            with _patch_async_session(session_factory), \
                 patch("backend.shared.helpers.utils.config", {"deploy_branch": "dev"}), \
                 patch("backend.shared.helpers.utils._RESOLVED_DEPLOY_BRANCH", "dev"), \
                 patch("backend.shared.helpers.settings.set_bool", new=AsyncMock()), \
                 patch("backend.shared.helpers.settings.get_bool", return_value=False), \
                 patch("backend.shared.helpers.settings.reload_cache", new=AsyncMock()), \
                 patch("backend.api.routes.execution._maybe_rehydrate_ticker", new=AsyncMock()), \
                 patch.object(sim, "stop", stop_mock), \
                 patch("backend.api.algo.replay.driver.get_replay_driver",
                       return_value=_inactive_mock_driver()), \
                 patch("backend.api.algo.sim.driver.get_driver", return_value=sim):
                await set_mode_fn(controller, req, _fake_request(sub="bob", role="admin"))

            # The real driver's own stop() was invoked — the forced
            # takeover doesn't just rewrite the settings row, it also
            # tells the live driver object to stop, in this same call.
            stop_mock.assert_awaited_once()

            row = await _read_row(session_factory)
            stored = json.loads(row.value)
            assert stored["mode"] == "paper"
            assert stored["owner"] == "bob"
        finally:
            sim.active = False
            sim._session_value = None


class TestGetModeSessionField:
    """`GET /mode`'s new `session` field — populated when held, `None`
    when free."""

    async def test_get_mode_session_populated_when_held(self, session_factory):
        from backend.api.routes.execution import ExecutionController

        await _seed_row(session_factory, _occupied(
            mode="paper", owner="alice", started_at="2026-03-01T00:00:00+00:00",
        ))
        controller = ExecutionController.__new__(ExecutionController)
        get_mode_fn = ExecutionController.get_mode.fn

        with _patch_async_session(session_factory), \
             patch("backend.shared.helpers.utils.config", {"deploy_branch": "dev"}), \
             patch("backend.shared.helpers.utils._RESOLVED_DEPLOY_BRANCH", "dev"), \
             patch("backend.api.routes.execution._get_current_mode", return_value="paper"), \
             patch("backend.shared.helpers.settings.get_bool", return_value=False):
            resp = await get_mode_fn(controller)

        assert resp.session is not None
        assert resp.session.mode == "paper"
        assert resp.session.owner == "alice"
        assert resp.session.started_at == "2026-03-01T00:00:00+00:00"

    async def test_get_mode_session_none_when_free(self, session_factory):
        from backend.api.routes.execution import ExecutionController

        await _seed_row(session_factory, "")
        controller = ExecutionController.__new__(ExecutionController)
        get_mode_fn = ExecutionController.get_mode.fn

        with _patch_async_session(session_factory), \
             patch("backend.shared.helpers.utils.config", {"deploy_branch": "dev"}), \
             patch("backend.shared.helpers.utils._RESOLVED_DEPLOY_BRANCH", "dev"), \
             patch("backend.api.routes.execution._get_current_mode", return_value="idle"), \
             patch("backend.shared.helpers.settings.get_bool", return_value=False):
            resp = await get_mode_fn(controller)

        assert resp.session is None

    async def test_get_mode_session_none_when_row_absent(self, session_factory):
        """No `_seed_row` call — the row genuinely does not exist yet
        (e.g. a fresh/unseeded DB)."""
        from backend.api.routes.execution import ExecutionController

        controller = ExecutionController.__new__(ExecutionController)
        get_mode_fn = ExecutionController.get_mode.fn

        with _patch_async_session(session_factory), \
             patch("backend.shared.helpers.utils.config", {"deploy_branch": "dev"}), \
             patch("backend.shared.helpers.utils._RESOLVED_DEPLOY_BRANCH", "dev"), \
             patch("backend.api.routes.execution._get_current_mode", return_value="idle"), \
             patch("backend.shared.helpers.settings.get_bool", return_value=False):
            resp = await get_mode_fn(controller)

        assert resp.session is None


class TestBootRecoveryParityRegression:
    """Explicit regression pin (beyond Sprint 14's own
    `TestReleaseStaleSessionsOnBoot::test_paper_row_is_left_untouched`)
    — adding Sprint 15's paper/shadow acquire/release wiring to
    `set_mode()` must NOT change `release_stale_sessions_on_boot()`
    itself. A paper/shadow row legitimately survives a process restart
    (settings-backed, per D3's own text); only a `sim`/`replay` row
    (purely in-memory, cannot survive a restart) is ever cleared on
    boot."""

    async def test_stale_shadow_row_still_left_untouched_after_sprint_15(
        self, session_factory,
    ):
        raw = _occupied(mode="shadow", boot_id="some-other-boot", owner="alice")
        await _seed_row(session_factory, raw)
        with _patch_async_session(session_factory):
            await execmod.release_stale_sessions_on_boot()
        row = await _read_row(session_factory)
        assert row.value == raw

    async def test_stale_sim_row_is_still_cleared_after_sprint_15(self, session_factory):
        """Sanity companion — the sim/replay clearing behaviour itself
        must stay byte-identical too."""
        await _seed_row(session_factory, _occupied(mode="sim", boot_id="some-other-boot"))
        with _patch_async_session(session_factory):
            await execmod.release_stale_sessions_on_boot()
        row = await _read_row(session_factory)
        assert row.value == ""


class TestSetModeSimReplayTargetNeverAcquires:
    """`set_mode('sim'/'replay')`'s own branch inside `_sm_apply_target()`
    — moved verbatim out of `set_mode()` by this sprint's CC-gate
    refactor, logic otherwise unchanged from pre-Sprint-15. Deliberately
    does NOT acquire a session (the navbar's sim/replay targets never
    start a driver themselves — that happens via a separate
    `/api/simulator/start` / `/api/replay/start` call, which already does
    its own acquire/release); acquiring here with nothing to release it
    would leak the lock. No pre-Sprint-15 test exercised this branch
    directly (only the retired-prod-target 403 path touched it), so this
    closes that pre-existing gap for the code this sprint's refactor
    touched."""

    async def test_set_mode_sim_target_does_not_acquire_and_stops_replay(
        self, session_factory,
    ):
        from backend.api.routes.execution import ExecutionController, ExecutionModeRequest

        await _seed_row(session_factory, "")
        controller = ExecutionController.__new__(ExecutionController)
        req = ExecutionModeRequest(mode="sim")
        set_mode_fn = ExecutionController.set_mode.fn
        acquire_mock = AsyncMock()
        stop_drivers_mock = AsyncMock()

        with _patch_async_session(session_factory), \
             patch("backend.shared.helpers.utils.config", {"deploy_branch": "dev"}), \
             patch("backend.shared.helpers.utils._RESOLVED_DEPLOY_BRANCH", "dev"), \
             patch("backend.shared.helpers.settings.set_bool", new=AsyncMock()), \
             patch("backend.shared.helpers.settings.get_bool", return_value=False), \
             patch("backend.shared.helpers.settings.reload_cache", new=AsyncMock()), \
             patch("backend.api.routes.execution._maybe_rehydrate_ticker", new=AsyncMock()), \
             patch("backend.api.routes.execution.acquire_mode_session", acquire_mock), \
             patch("backend.api.routes.execution._stop_drivers", stop_drivers_mock):
            await set_mode_fn(controller, req)

        acquire_mock.assert_not_awaited()
        stop_drivers_mock.assert_called_once_with(exclude="sim")
        # The row this call never touched stays exactly as seeded.
        row = await _read_row(session_factory)
        assert row.value == ""
