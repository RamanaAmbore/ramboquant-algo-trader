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

    async def test_acquire_force_designated_overwrites_and_logs_warning(
        self, session_factory,
    ):
        """F3/P2-2 (audit iteration 1) — `admin_guard` (the guard that
        actually protects every route in this module) admits
        `designated` as well as `admin`; force must widen to match,
        not stay literal `role == "admin"`."""
        await _seed_row(session_factory, _occupied(owner="alice", role="admin"))
        with _patch_async_session(session_factory), \
             patch.object(execmod, "logger") as mock_logger:
            session = await execmod.acquire_mode_session(
                "bob", "designated", "replay", force=True,
            )
        assert session["owner"] == "bob"
        assert session["mode"] == "replay"
        warning_texts = [str(c.args[0]) for c in mock_logger.warning.call_args_list]
        assert any("FORCE takeover" in t for t in warning_texts)
        assert any("alice" in t and "bob" in t for t in warning_texts)


class TestAcquireSameOwnerReacquire:
    """F3/P2-2 (audit iteration 1) — the SAME caller re-acquiring their
    own already-held session is never a conflict against themselves."""

    async def test_identical_mode_repick_is_a_true_noop(self, session_factory):
        raw = _occupied(mode="paper", owner="alice", role="trader",
                         started_at="2026-05-01T10:00:00+00:00")
        await _seed_row(session_factory, raw)
        with _patch_async_session(session_factory):
            session = await execmod._cas_acquire("paper", "alice", "trader")
        assert session["owner"] == "alice"
        assert session["mode"] == "paper"
        assert session["_noop_reacquire"] is True
        # The row is left exactly as it was — a true no-op, not a
        # fresh overwrite with a new started_at.
        row = await _read_row(session_factory)
        assert row.value == raw

    async def test_identical_mode_repick_via_public_acquire_is_a_true_noop(
        self, session_factory,
    ):
        """Same scenario through the public `acquire_mode_session()`
        wrapper (not `_cas_acquire()` directly) — the `_noop_reacquire`
        marker must survive `_ams_record_history()`'s own pop of
        `_skip_history`, since `_sm_apply_target()`'s `paper`/`shadow`
        branches read it from THIS return value."""
        raw = _occupied(mode="paper", owner="alice", role="trader")
        await _seed_row(session_factory, raw)
        with _patch_async_session(session_factory):
            session = await execmod.acquire_mode_session("alice", "trader", "paper")
        assert session.get("_noop_reacquire") is True
        row = await _read_row(session_factory)
        assert row.value == raw

    async def test_identical_mode_repick_for_sim_takes_the_overwrite_path(
        self, session_factory,
    ):
        """Unlike `paper`/`shadow`, a same-owner/same-mode `sim` (or
        `replay`) re-acquire does NOT take the no-op fast path — it
        falls through to the overwrite branch, generating a FRESH
        `_raw_value` this caller genuinely owns end-to-end. `sim`/
        `replay` only ever acquire through `SimDriver.start()`/
        `ReplayDriver.start()`, both of which already refuse a second
        start while `self.active` is True before reaching this point —
        so reusing the OLD `_raw_value`/`history_id` here would risk
        attaching a genuinely new run (with its own `start_params`) to
        a stale history row."""
        raw = _occupied(mode="sim", owner="alice", role="trader")
        await _seed_row(session_factory, raw)
        with _patch_async_session(session_factory):
            session = await execmod._cas_acquire("sim", "alice", "trader")
        assert "_noop_reacquire" not in session
        assert session["_raw_value"] != raw
        row = await _read_row(session_factory)
        stored = json.loads(row.value)
        assert stored["mode"] == "sim"
        assert stored["owner"] == "alice"
        # A genuinely NEW row — the row's own value must have changed
        # even though mode/owner read the same.
        assert row.value != raw

    async def test_mode_switch_repick_by_same_owner_succeeds(self, session_factory):
        raw = _occupied(mode="paper", owner="alice", role="trader")
        await _seed_row(session_factory, raw)
        with _patch_async_session(session_factory):
            session = await execmod.acquire_mode_session("alice", "trader", "shadow")
        assert session["owner"] == "alice"
        assert session["mode"] == "shadow"
        row = await _read_row(session_factory)
        stored = json.loads(row.value)
        assert stored["mode"] == "shadow"
        assert stored["owner"] == "alice"

    async def test_different_owner_still_conflicts(self, session_factory):
        """Regression guard — the same-owner carve-out must never widen
        to "anyone can re-pick"; a genuinely different owner still 409s
        exactly as before this fix."""
        await _seed_row(session_factory, _occupied(
            mode="paper", owner="alice", started_at="2026-05-01T10:00:00+00:00",
        ))
        with _patch_async_session(session_factory):
            with pytest.raises(execmod.ModeSessionConflict) as exc_info:
                await execmod.acquire_mode_session("bob", "trader", "paper")
        assert exc_info.value.owner == "alice"

    async def test_two_anonymous_callers_never_match_as_the_same_owner(
        self, session_factory,
    ):
        """A session with `owner=None` (e.g. a non-HTTP/anonymous
        caller) must never be treated as "the same owner" by a
        DIFFERENT anonymous caller — `user is not None` is required for
        the same-owner match, or two unrelated anonymous acquires could
        silently take over each other's session."""
        await _seed_row(session_factory, _occupied(mode="paper", owner=None))
        with _patch_async_session(session_factory):
            with pytest.raises(execmod.ModeSessionConflict):
                await execmod.acquire_mode_session(None, None, "paper")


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
# G6 (audit iteration 2) — `release_stale_sessions_on_boot()` must also
# reset `execution.dev_active` on a genuine release, mirroring the F3/P2-5
# mechanism the two drivers' own natural-end paths already use.
# ---------------------------------------------------------------------------

class TestDevActiveResetOnBootStaleCleanup:
    """Unit-level: the boot-time release choke point calls the shared
    reset helper ONLY when `release_mode_session()` genuinely cleared
    the lock — never on a no-op, and never for the pre-existing
    "nothing to clean up" early-return paths this sprint deliberately
    left untouched."""

    async def test_boot_release_resets_dev_active_when_release_succeeds(self):
        release_mock = AsyncMock(return_value=True)
        restore_mock = AsyncMock()
        session_mock = AsyncMock(return_value={
            "mode": "sim", "owner": "alice", "owner_role": "admin",
            "started_at": "2026-01-01T00:00:00+00:00", "boot_id": "some-other-boot",
        })
        with patch("backend.api.routes.execution.current_mode_session", session_mock), \
             patch("backend.api.routes.execution.release_mode_session", release_mock), \
             patch("backend.api.routes.execution._restore_dev_active_after_session_end",
                   restore_mock):
            await execmod.release_stale_sessions_on_boot()
        release_mock.assert_awaited_once()
        restore_mock.assert_awaited_once()
        # The boot-time call site passes its own `reason=` so the
        # persisted Setting.description never misleadingly claims a
        # natural end happened for what was actually a crash/restart
        # cleanup.
        _, kwargs = restore_mock.call_args
        assert "boot" in kwargs.get("reason", "")

    async def test_boot_release_noop_does_not_reset_dev_active(self):
        """`release_mode_session()` returning `False` (e.g. the row
        changed between the boot-time read and the release's own
        read-then-CAS — a genuine race, not the structurally-impossible
        `boot_id == BOOT_ID` case covered separately below) must never
        touch dev_active."""
        release_mock = AsyncMock(return_value=False)
        restore_mock = AsyncMock()
        session_mock = AsyncMock(return_value={
            "mode": "replay", "owner": "bob", "owner_role": "admin",
            "started_at": "2026-01-01T00:00:00+00:00", "boot_id": "some-other-boot",
        })
        with patch("backend.api.routes.execution.current_mode_session", session_mock), \
             patch("backend.api.routes.execution.release_mode_session", release_mock), \
             patch("backend.api.routes.execution._restore_dev_active_after_session_end",
                   restore_mock):
            await execmod.release_stale_sessions_on_boot()
        release_mock.assert_awaited_once()
        restore_mock.assert_not_awaited()

    async def test_boot_release_exception_does_not_reset_and_propagates(self):
        """`release_mode_session()` itself never raises (per its own
        docstring — "Never raises — returns False on any no-op/
        failure"), but this proves the boot call site doesn't swallow a
        genuinely unexpected exception from it either, and that such a
        failure never reaches the reset helper."""
        release_mock = AsyncMock(side_effect=RuntimeError("db boom"))
        restore_mock = AsyncMock()
        session_mock = AsyncMock(return_value={
            "mode": "sim", "owner": "alice", "owner_role": "admin",
            "started_at": "2026-01-01T00:00:00+00:00", "boot_id": "some-other-boot",
        })
        with patch("backend.api.routes.execution.current_mode_session", session_mock), \
             patch("backend.api.routes.execution.release_mode_session", release_mock), \
             patch("backend.api.routes.execution._restore_dev_active_after_session_end",
                   restore_mock):
            with pytest.raises(RuntimeError):
                await execmod.release_stale_sessions_on_boot()
        restore_mock.assert_not_awaited()

    async def test_paper_row_early_return_never_calls_release_or_restore(self):
        """The pre-existing `mode not in ("sim", "replay")` early return
        (a surviving paper/shadow row) must stay completely unaffected
        by this fix — it returns before `release_mode_session()` is
        ever called, so the new reset call is never reached either."""
        release_mock = AsyncMock(return_value=True)
        restore_mock = AsyncMock()
        session_mock = AsyncMock(return_value={
            "mode": "paper", "owner": "alice", "owner_role": "admin",
            "started_at": "2026-01-01T00:00:00+00:00", "boot_id": "some-other-boot",
        })
        with patch("backend.api.routes.execution.current_mode_session", session_mock), \
             patch("backend.api.routes.execution.release_mode_session", release_mock), \
             patch("backend.api.routes.execution._restore_dev_active_after_session_end",
                   restore_mock):
            await execmod.release_stale_sessions_on_boot()
        release_mock.assert_not_awaited()
        restore_mock.assert_not_awaited()

    async def test_own_boot_id_early_return_never_calls_release_or_restore(self):
        """The pre-existing `boot_id == BOOT_ID` defensive no-op must
        also stay unaffected — nothing was released, so nothing should
        be restored."""
        release_mock = AsyncMock(return_value=True)
        restore_mock = AsyncMock()
        session_mock = AsyncMock(return_value={
            "mode": "sim", "owner": "alice", "owner_role": "admin",
            "started_at": "2026-01-01T00:00:00+00:00", "boot_id": execmod.BOOT_ID,
        })
        with patch("backend.api.routes.execution.current_mode_session", session_mock), \
             patch("backend.api.routes.execution.release_mode_session", release_mock), \
             patch("backend.api.routes.execution._restore_dev_active_after_session_end",
                   restore_mock):
            await execmod.release_stale_sessions_on_boot()
        release_mock.assert_not_awaited()
        restore_mock.assert_not_awaited()

    async def test_session_none_early_return_never_calls_release_or_restore(self):
        """`session is None` (nothing to clean up at all) must also stay
        unaffected."""
        release_mock = AsyncMock(return_value=True)
        restore_mock = AsyncMock()
        session_mock = AsyncMock(return_value=None)
        with patch("backend.api.routes.execution.current_mode_session", session_mock), \
             patch("backend.api.routes.execution.release_mode_session", release_mock), \
             patch("backend.api.routes.execution._restore_dev_active_after_session_end",
                   restore_mock):
            await execmod.release_stale_sessions_on_boot()
        release_mock.assert_not_awaited()
        restore_mock.assert_not_awaited()


class TestDevActiveResetOnBootStaleCleanupIntegration:
    """Integration-level: a REAL stale sim/replay row, cleared through
    the REAL `release_mode_session()`/`current_mode_session()`/
    `set_bool()`/`reload_cache()` chain — proving the actual persisted
    `execution.dev_active` value (not just that the reset helper was
    invoked) flips back to `false` after a boot-time cleanup, and that
    the guard inside `_restore_dev_active_after_session_end()` still
    protects a genuinely different new owner even when reached from
    this new boot-time call site."""

    async def test_stale_sim_row_cleared_on_boot_resets_dev_active_to_false(
        self, session_factory,
    ):
        from backend.shared.helpers import settings as settings_mod

        await _seed_row(session_factory, _occupied(mode="sim", boot_id="some-other-boot"))
        async with session_factory() as s:
            s.add(Setting(
                category="execution", key="execution.dev_active",
                value_type="bool", value="true", default_value="false",
                description="",
            ))
            await s.commit()

        with _patch_async_session(session_factory), \
             patch.object(settings_mod, "_CACHE", {}):
            await execmod.release_stale_sessions_on_boot()
            assert settings_mod.get_bool("execution.dev_active", True) is False

        row = await _read_row(session_factory)
        assert row.value == ""

    async def test_stale_replay_row_cleared_on_boot_resets_dev_active_to_false(
        self, session_factory,
    ):
        from backend.shared.helpers import settings as settings_mod

        await _seed_row(session_factory, _occupied(mode="replay", boot_id="some-other-boot"))
        async with session_factory() as s:
            s.add(Setting(
                category="execution", key="execution.dev_active",
                value_type="bool", value="true", default_value="false",
                description="",
            ))
            await s.commit()

        with _patch_async_session(session_factory), \
             patch.object(settings_mod, "_CACHE", {}):
            await execmod.release_stale_sessions_on_boot()
            assert settings_mod.get_bool("execution.dev_active", True) is False

        row = await _read_row(session_factory)
        assert row.value == ""

    async def test_paper_row_survives_boot_leaves_dev_active_untouched(
        self, session_factory,
    ):
        """Regression companion to `TestReleaseStaleSessionsOnBoot.
        test_paper_row_is_left_untouched` — proves the session row AND
        `dev_active` both survive a boot cleanup for a legitimately
        surviving paper/shadow row."""
        from backend.shared.helpers import settings as settings_mod

        raw = _occupied(mode="paper", boot_id="some-other-boot")
        await _seed_row(session_factory, raw)
        async with session_factory() as s:
            s.add(Setting(
                category="execution", key="execution.dev_active",
                value_type="bool", value="true", default_value="false",
                description="",
            ))
            await s.commit()

        with _patch_async_session(session_factory), \
             patch.object(settings_mod, "_CACHE", {}):
            await execmod.release_stale_sessions_on_boot()
            # Force a fresh read into the patched (empty) cache — the
            # untouched-case assertion must prove the DB value itself
            # survived, not merely that nothing populated the cache.
            await settings_mod.reload_cache()
            assert settings_mod.get_bool("execution.dev_active", False) is True

        row = await _read_row(session_factory)
        assert row.value == raw

    async def test_race_with_new_owner_between_release_and_guard_leaves_dev_active_true(
        self, session_factory,
    ):
        """Simulates the tiny-window race `_restore_dev_active_after_
        session_end()`'s own guard exists for: by the time the guard
        re-reads `current_mode_session()`, a DIFFERENT session has
        already been acquired. `release_mode_session()` and the DB row
        clear are REAL (the stale row genuinely gets released); only
        `current_mode_session()` is mocked, so its first call (boot's
        own top-level read) returns the real stale session and its
        second call (the guard's re-check, reached only after the real
        release already ran) returns a stand-in for a new owner —
        proving the guard, not a boot-specific special case, is what
        keeps this safe."""
        from backend.shared.helpers import settings as settings_mod

        await _seed_row(session_factory, _occupied(mode="sim", boot_id="some-other-boot"))
        async with session_factory() as s:
            s.add(Setting(
                category="execution", key="execution.dev_active",
                value_type="bool", value="true", default_value="false",
                description="",
            ))
            await s.commit()

        stale_session = {
            "mode": "sim", "owner": "alice", "owner_role": "admin",
            "started_at": "2026-01-01T00:00:00+00:00", "boot_id": "some-other-boot",
        }
        new_owner_session = {
            "mode": "paper", "owner": "carol", "owner_role": "admin",
            "started_at": "2026-01-02T00:00:00+00:00", "boot_id": execmod.BOOT_ID,
        }
        session_mock = AsyncMock(side_effect=[stale_session, new_owner_session])

        with _patch_async_session(session_factory), \
             patch.object(settings_mod, "_CACHE", {}), \
             patch("backend.api.routes.execution.current_mode_session", session_mock):
            await execmod.release_stale_sessions_on_boot()
            # Force a fresh read into the patched (empty) cache — see
            # the comment in the paper-row-survives test above.
            await settings_mod.reload_cache()
            # Guard fired (saw new_owner_session) — dev_active must be
            # left exactly as it was, never reset.
            assert settings_mod.get_bool("execution.dev_active", False) is True

        # The real release still genuinely cleared the stale row —
        # the race is only about the dev_active side effect.
        row = await _read_row(session_factory)
        assert row.value == ""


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
            # `.fn` bypasses admin_guard, so the caller role here is only the
            # identity set_mode records. Use a role admin_guard really admits.
            await set_mode_fn(controller, req, _fake_request(sub="alice", role="admin"))

        row = await _read_row(session_factory)
        stored = json.loads(row.value)
        assert stored["mode"] == "paper"
        assert stored["owner"] == "alice"
        assert stored["owner_role"] == "admin"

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
                await set_mode_fn(controller, req, _fake_request(sub="bob", role="admin"))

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

    async def test_same_owner_paper_repick_survives_an_unrelated_downstream_failure(
        self, session_factory,
    ):
        """F3/P2-2 regression guard — a true no-op same-owner re-pick
        (`_cas_acquire()`'s `_noop_reacquire` marker) must NEVER be
        treated as "this call's own session" by the release-on-failure
        safety net above. If it were, an UNRELATED downstream failure
        (here, `_stop_drivers()` raising) would destroy a session that
        existed BEFORE this call and that this call never created —
        exactly the regression a stronger reviewer caught in this fix."""
        from backend.api.routes.execution import ExecutionController, ExecutionModeRequest

        raw = _occupied(mode="paper", owner="alice", role="trader")
        await _seed_row(session_factory, raw)
        controller = ExecutionController.__new__(ExecutionController)
        req = ExecutionModeRequest(mode="paper")
        set_mode_fn = ExecutionController.set_mode.fn
        boom = AsyncMock(side_effect=RuntimeError("boom"))

        with _patch_async_session(session_factory), \
             patch("backend.shared.helpers.utils.config", {"deploy_branch": "dev"}), \
             patch("backend.shared.helpers.utils._RESOLVED_DEPLOY_BRANCH", "dev"), \
             patch("backend.api.routes.execution._stop_drivers", boom):
            with pytest.raises(RuntimeError, match="boom"):
                await set_mode_fn(controller, req, _fake_request(sub="alice", role="admin"))

        row = await _read_row(session_factory)
        assert row.value == raw, (
            "a same-owner no-op re-pick must never release a PRE-EXISTING "
            "session on an unrelated downstream failure"
        )


class TestSetModeIdleLiveHaltReleaseHeldSession:
    """`set_mode('idle'/'live'/'halt')` release whatever non-live session
    (paper/shadow — sim/replay are already released by `_stop_drivers()`
    itself) is currently held, matching the task's literal "Picking IDLE
    releases it" instruction extended symmetrically to LIVE/HALT (both
    already unconditionally stop any running sim/replay driver with no
    ownership check — see `_stop_drivers()`'s pre-existing callers).

    Audit-1/F3/P2-3 — `idle` is now gated through `ensure_session_
    release_allowed()` (see `TestSetModeIdleOwnershipBypassFix` below
    for the actual bypass-fix scenarios); `live`/`halt` are DELIBERATELY
    left byte-identical — both are prod-only targets (absent from
    `_DEV_MODES`), sessions are dev-only by design so prod can never
    have one to protect against, and HALT in particular must never be
    blockable by a 409 (it is the emergency kill switch). The two
    `live`/`halt` tests below therefore keep their pre-fix anonymous
    caller unchanged; only the `idle` test below now passes the
    session's OWN owner as caller, since idle's release is genuinely
    gated now and an anonymous caller releasing a session owned by
    someone else is exactly the bypass this fix closes (covered
    separately below)."""

    async def test_set_mode_idle_releases_held_paper_session(self, session_factory):
        """Same-owner case — the operator who holds the session is the
        one picking IDLE, so this is a non-conflicting release and must
        succeed exactly as it did before the ownership fix."""
        from backend.api.routes.execution import ExecutionController, ExecutionModeRequest

        await _seed_row(session_factory, _occupied(mode="paper", owner="alice"))
        controller = ExecutionController.__new__(ExecutionController)
        req = ExecutionModeRequest(mode="idle")
        set_mode_fn = ExecutionController.set_mode.fn

        with _patch_async_session(session_factory), \
             patch("backend.api.routes.execution._stop_ticker_if_running"), \
             _dev_branch_patches():
            await set_mode_fn(controller, req, _fake_request(sub="alice", role="admin"))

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
            # Iteration 3 — `live`/`halt` now 403 any non-`designated`
            # caller (see `_sm_require_live_lock_role()` in execution.py);
            # this test's own scenario (shadow-session release ordering)
            # is unrelated to that gate, so resolve as `designated`.
            await set_mode_fn(controller, req, _fake_request(role="designated"))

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
            # Iteration 3 — see comment above.
            await set_mode_fn(controller, req, _fake_request(role="designated"))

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


class TestSetModeIdleOwnershipBypassFix:
    """F3/P2-3 (audit iteration 1) — picking IDLE while someone ELSE
    owns the session must 409 (naming the real owner, row untouched)
    without force, and must actually release it with a valid
    admin/designated force."""

    async def test_idle_while_other_owns_without_force_409s(self, session_factory):
        from litestar.exceptions import HTTPException
        from backend.api.routes.execution import ExecutionController, ExecutionModeRequest

        occupying = _occupied(mode="paper", owner="alice", role="trader",
                               started_at="2026-05-01T10:00:00+00:00")
        await _seed_row(session_factory, occupying)
        controller = ExecutionController.__new__(ExecutionController)
        req = ExecutionModeRequest(mode="idle")
        set_mode_fn = ExecutionController.set_mode.fn

        with _patch_async_session(session_factory), \
             patch("backend.api.routes.execution._stop_ticker_if_running"), \
             _dev_branch_patches():
            with pytest.raises(HTTPException) as exc_info:
                await set_mode_fn(controller, req, _fake_request(sub="bob", role="admin"))

        assert exc_info.value.status_code == 409
        assert "paper session owned by alice" in exc_info.value.detail
        row = await _read_row(session_factory)
        assert row.value == occupying

    async def test_idle_while_other_owns_with_admin_force_succeeds(self, session_factory):
        from backend.api.routes.execution import ExecutionController, ExecutionModeRequest

        await _seed_row(session_factory, _occupied(mode="paper", owner="alice"))
        controller = ExecutionController.__new__(ExecutionController)
        req = ExecutionModeRequest(mode="idle", force=True)
        set_mode_fn = ExecutionController.set_mode.fn

        with _patch_async_session(session_factory), \
             patch("backend.api.routes.execution._stop_ticker_if_running"), \
             _dev_branch_patches():
            await set_mode_fn(controller, req, _fake_request(sub="bob", role="admin"))

        row = await _read_row(session_factory)
        assert row.value == ""

    async def test_idle_while_other_owns_with_designated_force_succeeds(
        self, session_factory,
    ):
        from backend.api.routes.execution import ExecutionController, ExecutionModeRequest

        await _seed_row(session_factory, _occupied(mode="shadow", owner="alice"))
        controller = ExecutionController.__new__(ExecutionController)
        req = ExecutionModeRequest(mode="idle", force=True)
        set_mode_fn = ExecutionController.set_mode.fn

        with _patch_async_session(session_factory), \
             patch("backend.api.routes.execution._stop_ticker_if_running"), \
             _dev_branch_patches():
            await set_mode_fn(controller, req, _fake_request(sub="bob", role="designated"))

        row = await _read_row(session_factory)
        assert row.value == ""

    async def test_idle_while_other_owns_with_non_privileged_force_still_409s(
        self, session_factory,
    ):
        from litestar.exceptions import HTTPException
        from backend.api.routes.execution import ExecutionController, ExecutionModeRequest

        occupying = _occupied(mode="paper", owner="alice")
        await _seed_row(session_factory, occupying)
        controller = ExecutionController.__new__(ExecutionController)
        req = ExecutionModeRequest(mode="idle", force=True)
        set_mode_fn = ExecutionController.set_mode.fn

        with _patch_async_session(session_factory), \
             patch("backend.api.routes.execution._stop_ticker_if_running"), \
             _dev_branch_patches():
            with pytest.raises(HTTPException) as exc_info:
                await set_mode_fn(controller, req, _fake_request(sub="bob", role="trader"))

        assert exc_info.value.status_code == 409
        row = await _read_row(session_factory)
        assert row.value == occupying


class TestSetModeSimReplayOwnershipBypassFix:
    """F3/P2-3 (audit iteration 1) — picking SIM while someone else's
    REPLAY session is active (or vice versa) must 409 without force and
    succeed (actually stopping the opposite driver) with a valid
    admin/designated force. Picking the SAME mode as what's already
    running must never 409 — `_stop_drivers(exclude=target)` never
    touches that driver at all."""

    async def test_sim_while_other_owns_replay_without_force_409s(self, session_factory):
        from litestar.exceptions import HTTPException
        from backend.api.algo.replay.driver import ReplayDriver
        from backend.api.routes.execution import ExecutionController, ExecutionModeRequest

        occupying = _occupied(mode="replay", owner="alice",
                               started_at="2026-06-01T09:00:00+00:00")
        await _seed_row(session_factory, occupying)
        replay = ReplayDriver()
        replay.active = True
        stop_mock = AsyncMock()
        try:
            controller = ExecutionController.__new__(ExecutionController)
            req = ExecutionModeRequest(mode="sim")
            set_mode_fn = ExecutionController.set_mode.fn

            with _patch_async_session(session_factory), \
                 patch("backend.shared.helpers.utils.config", {"deploy_branch": "dev"}), \
                 patch("backend.shared.helpers.utils._RESOLVED_DEPLOY_BRANCH", "dev"), \
                 patch.object(replay, "stop", stop_mock), \
                 patch("backend.api.algo.replay.driver.get_replay_driver",
                       return_value=replay), \
                 patch("backend.api.algo.sim.driver.get_driver",
                       return_value=_inactive_mock_driver()):
                with pytest.raises(HTTPException) as exc_info:
                    await set_mode_fn(controller, req, _fake_request(sub="bob", role="admin"))

            assert exc_info.value.status_code == 409
            assert "replay session owned by alice" in exc_info.value.detail
            # The conflict must fire BEFORE `_stop_drivers()` ever runs.
            stop_mock.assert_not_awaited()
        finally:
            replay.active = False

    async def test_sim_while_other_owns_replay_with_force_stops_it(self, session_factory):
        from backend.api.algo.replay.driver import ReplayDriver
        from backend.api.routes.execution import ExecutionController, ExecutionModeRequest

        await _seed_row(session_factory, _occupied(mode="replay", owner="alice"))
        replay = ReplayDriver()
        replay.active = True
        stop_mock = AsyncMock()
        try:
            controller = ExecutionController.__new__(ExecutionController)
            req = ExecutionModeRequest(mode="sim", force=True)
            set_mode_fn = ExecutionController.set_mode.fn

            with _patch_async_session(session_factory), \
                 patch("backend.shared.helpers.utils.config", {"deploy_branch": "dev"}), \
                 patch("backend.shared.helpers.utils._RESOLVED_DEPLOY_BRANCH", "dev"), \
                 patch("backend.shared.helpers.settings.set_bool", new=AsyncMock()), \
                 patch("backend.shared.helpers.settings.get_bool", return_value=False), \
                 patch("backend.shared.helpers.settings.reload_cache", new=AsyncMock()), \
                 patch.object(replay, "stop", stop_mock), \
                 patch("backend.api.algo.replay.driver.get_replay_driver",
                       return_value=replay), \
                 patch("backend.api.algo.sim.driver.get_driver",
                       return_value=_inactive_mock_driver()):
                await set_mode_fn(controller, req, _fake_request(sub="bob", role="admin"))

            stop_mock.assert_awaited_once()
        finally:
            replay.active = False

    async def test_replay_while_other_owns_sim_without_force_409s(self, session_factory):
        from litestar.exceptions import HTTPException
        from backend.api.algo.sim.driver import SimDriver
        from backend.api.routes.execution import ExecutionController, ExecutionModeRequest

        occupying = _occupied(mode="sim", owner="alice")
        await _seed_row(session_factory, occupying)
        sim = SimDriver.instance()
        sim.active = True
        stop_mock = AsyncMock()
        try:
            controller = ExecutionController.__new__(ExecutionController)
            req = ExecutionModeRequest(mode="replay")
            set_mode_fn = ExecutionController.set_mode.fn

            with _patch_async_session(session_factory), \
                 patch("backend.shared.helpers.utils.config", {"deploy_branch": "dev"}), \
                 patch("backend.shared.helpers.utils._RESOLVED_DEPLOY_BRANCH", "dev"), \
                 patch.object(sim, "stop", stop_mock), \
                 patch("backend.api.algo.sim.driver.get_driver", return_value=sim), \
                 patch("backend.api.algo.replay.driver.get_replay_driver",
                       return_value=_inactive_mock_driver()):
                with pytest.raises(HTTPException) as exc_info:
                    await set_mode_fn(controller, req, _fake_request(sub="bob", role="admin"))

            assert exc_info.value.status_code == 409
            assert "sim session owned by alice" in exc_info.value.detail
            stop_mock.assert_not_awaited()
        finally:
            sim.active = False

    async def test_replay_while_other_owns_sim_with_designated_force_stops_it(
        self, session_factory,
    ):
        from backend.api.algo.sim.driver import SimDriver
        from backend.api.routes.execution import ExecutionController, ExecutionModeRequest

        await _seed_row(session_factory, _occupied(mode="sim", owner="alice"))
        sim = SimDriver.instance()
        sim.active = True
        stop_mock = AsyncMock()
        try:
            controller = ExecutionController.__new__(ExecutionController)
            req = ExecutionModeRequest(mode="replay", force=True)
            set_mode_fn = ExecutionController.set_mode.fn

            with _patch_async_session(session_factory), \
                 patch("backend.shared.helpers.utils.config", {"deploy_branch": "dev"}), \
                 patch("backend.shared.helpers.utils._RESOLVED_DEPLOY_BRANCH", "dev"), \
                 patch("backend.shared.helpers.settings.set_bool", new=AsyncMock()), \
                 patch("backend.shared.helpers.settings.get_bool", return_value=False), \
                 patch("backend.shared.helpers.settings.reload_cache", new=AsyncMock()), \
                 patch.object(sim, "stop", stop_mock), \
                 patch("backend.api.algo.sim.driver.get_driver", return_value=sim), \
                 patch("backend.api.algo.replay.driver.get_replay_driver",
                       return_value=_inactive_mock_driver()):
                await set_mode_fn(controller, req, _fake_request(sub="bob", role="designated"))

            stop_mock.assert_awaited_once()
        finally:
            sim.active = False

    async def test_sim_while_someone_elses_sim_already_running_never_409s(
        self, session_factory,
    ):
        """Picking SIM while someone ELSE's SIM is the one running must
        NOT 409 — `_stop_drivers(exclude="sim")` never touches sim at
        all, so there is nothing destructive to gate here."""
        from backend.api.algo.sim.driver import SimDriver
        from backend.api.routes.execution import ExecutionController, ExecutionModeRequest

        await _seed_row(session_factory, _occupied(mode="sim", owner="alice"))
        sim = SimDriver.instance()
        sim.active = True
        try:
            controller = ExecutionController.__new__(ExecutionController)
            req = ExecutionModeRequest(mode="sim")
            set_mode_fn = ExecutionController.set_mode.fn

            with _patch_async_session(session_factory), \
                 patch("backend.shared.helpers.utils.config", {"deploy_branch": "dev"}), \
                 patch("backend.shared.helpers.utils._RESOLVED_DEPLOY_BRANCH", "dev"), \
                 patch("backend.shared.helpers.settings.set_bool", new=AsyncMock()), \
                 patch("backend.shared.helpers.settings.get_bool", return_value=False), \
                 patch("backend.shared.helpers.settings.reload_cache", new=AsyncMock()), \
                 patch("backend.api.algo.sim.driver.get_driver", return_value=sim), \
                 patch("backend.api.algo.replay.driver.get_replay_driver",
                       return_value=_inactive_mock_driver()):
                # Must not raise.
                await set_mode_fn(controller, req, _fake_request(sub="bob", role="admin"))

            row = await _read_row(session_factory)
            # sim's own row is untouched (exclude="sim" protects it;
            # _stop_drivers never calls sim.stop()).
            assert json.loads(row.value)["owner"] == "alice"
        finally:
            sim.active = False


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
                    await set_mode_fn(controller, req, _fake_request(sub="bob", role="admin"))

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


# ---------------------------------------------------------------------------
# F3/P2-5 (audit iteration 1) — dev_active must not stay stuck true after
# a sim/replay run ends NATURALLY (no accompanying set_mode() call).
# ---------------------------------------------------------------------------

class TestDevActiveResetOnSimReplayNaturalEnd:
    """Unit-level: the release choke point calls the reset helper ONLY
    when `release_mode_session()` genuinely, successfully cleared the
    lock — never on a no-op (a forced takeover already overwrote the
    row) and never for a merely-truthy mock that isn't the literal
    `True` (several OTHER tests in this module mock `release_mode_
    session` with a bare `AsyncMock()`, which resolves to a truthy
    `MagicMock`; those must not start resetting dev_active as a side
    effect of this fix)."""

    async def test_sim_release_resets_dev_active_when_release_succeeds(self):
        from backend.api.algo.sim.driver import SimDriver

        sim = SimDriver.instance()
        sim._session_value = "raw-sim-session"
        release_mock = AsyncMock(return_value=True)
        restore_mock = AsyncMock()
        with patch("backend.api.routes.execution.release_mode_session", release_mock), \
             patch("backend.api.routes.execution._restore_dev_active_after_session_end",
                   restore_mock):
            await sim._sd_release_own_session()
        release_mock.assert_awaited_once()
        restore_mock.assert_awaited_once()
        assert sim._session_value is None

    async def test_sim_release_noop_does_not_reset_dev_active(self):
        """`release_mode_session()` returning `False` (exact-match CAS
        no-op — e.g. a forced takeover already overwrote the row before
        this driver's own release ran) must never touch dev_active;
        that flag is the NEW owner's concern now."""
        from backend.api.algo.sim.driver import SimDriver

        sim = SimDriver.instance()
        sim._session_value = "raw-sim-session"
        release_mock = AsyncMock(return_value=False)
        restore_mock = AsyncMock()
        with patch("backend.api.routes.execution.release_mode_session", release_mock), \
             patch("backend.api.routes.execution._restore_dev_active_after_session_end",
                   restore_mock):
            await sim._sd_release_own_session()
        restore_mock.assert_not_awaited()

    async def test_sim_release_bare_mock_truthy_not_true_does_not_reset(self):
        """A bare `AsyncMock()` with no explicit `return_value` resolves
        to a truthy `MagicMock`, not the literal bool `True` — the
        `released is True` check (not a bare truthiness check) must
        treat that as "unknown/not confirmed", never as a genuine
        successful release."""
        from backend.api.algo.sim.driver import SimDriver

        sim = SimDriver.instance()
        sim._session_value = "raw-sim-session"
        release_mock = AsyncMock()  # truthy MagicMock, not True
        restore_mock = AsyncMock()
        with patch("backend.api.routes.execution.release_mode_session", release_mock), \
             patch("backend.api.routes.execution._restore_dev_active_after_session_end",
                   restore_mock):
            await sim._sd_release_own_session()
        restore_mock.assert_not_awaited()

    async def test_sim_release_exception_does_not_reset_and_does_not_raise(self):
        from backend.api.algo.sim.driver import SimDriver

        sim = SimDriver.instance()
        sim._session_value = "raw-sim-session"
        release_mock = AsyncMock(side_effect=RuntimeError("db boom"))
        restore_mock = AsyncMock()
        with patch("backend.api.routes.execution.release_mode_session", release_mock), \
             patch("backend.api.routes.execution._restore_dev_active_after_session_end",
                   restore_mock):
            await sim._sd_release_own_session()  # must not raise
        restore_mock.assert_not_awaited()

    async def test_replay_release_resets_dev_active_when_release_succeeds(self):
        from backend.api.algo.replay.driver import ReplayDriver

        replay = ReplayDriver()
        replay._session_value = "raw-replay-session"
        replay.started_at = None
        release_mock = AsyncMock(return_value=True)
        restore_mock = AsyncMock()
        with patch("backend.api.routes.execution.release_mode_session", release_mock), \
             patch("backend.api.routes.execution._restore_dev_active_after_session_end",
                   restore_mock), \
             patch("backend.api.algo.mode_session_summary.compute_session_summary",
                   new=AsyncMock(return_value=None)):
            await replay._rd_release_own_session()
        restore_mock.assert_awaited_once()
        assert replay._session_value is None

    async def test_replay_release_noop_does_not_reset_dev_active(self):
        from backend.api.algo.replay.driver import ReplayDriver

        replay = ReplayDriver()
        replay._session_value = "raw-replay-session"
        replay.started_at = None
        release_mock = AsyncMock(return_value=False)
        restore_mock = AsyncMock()
        with patch("backend.api.routes.execution.release_mode_session", release_mock), \
             patch("backend.api.routes.execution._restore_dev_active_after_session_end",
                   restore_mock), \
             patch("backend.api.algo.mode_session_summary.compute_session_summary",
                   new=AsyncMock(return_value=None)):
            await replay._rd_release_own_session()
        restore_mock.assert_not_awaited()


class TestDevActiveFullNaturalEndSequence:
    """Integration-level: a FULL pick→start→natural-end→check sequence
    against the REAL `set_mode`/`acquire_mode_session`/`release_mode_
    session`/`current_mode_session`/`set_bool`/`get_bool`/`reload_cache`
    chain (only the broker/summary-computation side is mocked), proving
    the POST-end state the operator actually sees is correct — not
    merely that the reset helper was invoked.

    Each test: (1) picks the mode via the REAL `set_mode()` route
    handler, so `execution.dev_active` is written `true` through the
    exact navbar code path, not seeded directly; (2) acquires via the
    REAL `acquire_mode_session()`, mirroring what `SimDriver.start()`/
    `ReplayDriver.start()` themselves do; (3) ends through the driver's
    own REAL natural-end entrypoint — `_sd_release_session_on_natural_
    end()` for sim (the wrapper `_check_auto_complete()`/`_run_loop()`'s
    crash branch actually call, distinct from `stop()`'s own path) and
    `_rd_release_own_session()` for replay (replay has no separate
    wrapper — `_run_loop()`'s own `finally:` block calls this exact
    function directly, so this already IS replay's real natural-end
    path); (4) asserts BOTH `_get_current_mode(False) == "idle"` (what
    the navbar shows) AND `is_engine_idle() is True` (the functional
    consequence — background tasks actually stop hammering the broker,
    not just a display artifact)."""

    async def test_sim_natural_end_leaves_mode_idle_and_engine_asleep(
        self, session_factory,
    ):
        from backend.api.algo.sim.driver import SimDriver
        from backend.api.routes.execution import (
            ExecutionController, ExecutionModeRequest, _get_current_mode,
            acquire_mode_session,
        )
        from backend.shared.helpers import settings as settings_mod
        from backend.shared.helpers.utils import is_engine_idle

        await _seed_row(session_factory, "")
        async with session_factory() as s:
            s.add(Setting(
                category="execution", key="execution.dev_active",
                value_type="bool", value="false", default_value="false",
                description="",
            ))
            await s.commit()

        sim = SimDriver.instance()
        sim.active = False
        sim._session_value = None
        sim._run_active = False

        # `patch.object` swaps the module-level `_CACHE` binding for the
        # duration of this test only, so this test can never leak state
        # into the rest of the suite (the real settings cache is a
        # process-global dict).
        with _patch_async_session(session_factory), \
             patch.object(settings_mod, "_CACHE", {}), \
             patch("backend.shared.helpers.utils.config", {"deploy_branch": "dev"}), \
             patch("backend.shared.helpers.utils._RESOLVED_DEPLOY_BRANCH", "dev"), \
             patch("backend.api.routes.execution._maybe_rehydrate_ticker",
                   new=AsyncMock()), \
             patch("backend.api.algo.replay.driver.get_replay_driver",
                   return_value=_inactive_mock_driver()), \
             patch("backend.api.algo.sim.driver.get_driver", return_value=sim):
            # Step 1 — the REAL navbar pick: dev_active=true gets
            # written through the real set_mode()/set_bool() chain.
            controller = ExecutionController.__new__(ExecutionController)
            req = ExecutionModeRequest(mode="sim")
            set_mode_fn = ExecutionController.set_mode.fn
            await set_mode_fn(controller, req, _fake_request(sub="alice", role="admin"))
            assert settings_mod.get_bool("execution.dev_active", False) is True

            # Step 2 — a REAL acquire, mirroring SimDriver.start()'s own
            # `_sd_acquire_session_or_raise()`, under the same identity.
            session = await acquire_mode_session("alice", "admin", "sim")
            sim._session_value = session["_raw_value"]
            sim.active = True

            # Step 3 — natural end via the driver's OWN real wrapper
            # (not the lower-level release helper directly).
            sim.active = False
            await sim._sd_release_session_on_natural_end()

            # Step 4 — both the display AND the functional consequence.
            mode = _get_current_mode(is_prod=False)
            idle = is_engine_idle()

        assert mode == "idle"
        assert idle is True
        row = await _read_row(session_factory)
        assert row.value == ""

    async def test_replay_natural_end_leaves_mode_idle_and_engine_asleep(
        self, session_factory,
    ):
        from backend.api.algo.replay.driver import ReplayDriver
        from backend.api.routes.execution import (
            ExecutionController, ExecutionModeRequest, _get_current_mode,
            acquire_mode_session,
        )
        from backend.shared.helpers import settings as settings_mod
        from backend.shared.helpers.utils import is_engine_idle

        await _seed_row(session_factory, "")
        async with session_factory() as s:
            s.add(Setting(
                category="execution", key="execution.dev_active",
                value_type="bool", value="false", default_value="false",
                description="",
            ))
            await s.commit()

        replay = ReplayDriver()
        replay.active = False
        replay._session_value = None
        replay.started_at = None

        with _patch_async_session(session_factory), \
             patch.object(settings_mod, "_CACHE", {}), \
             patch("backend.shared.helpers.utils.config", {"deploy_branch": "dev"}), \
             patch("backend.shared.helpers.utils._RESOLVED_DEPLOY_BRANCH", "dev"), \
             patch("backend.api.routes.execution._maybe_rehydrate_ticker",
                   new=AsyncMock()), \
             patch("backend.api.algo.sim.driver.get_driver",
                   return_value=_inactive_mock_driver()), \
             patch("backend.api.algo.replay.driver.get_replay_driver",
                   return_value=replay), \
             patch("backend.api.algo.mode_session_summary.compute_session_summary",
                   new=AsyncMock(return_value=None)):
            # Step 1 — the REAL navbar pick.
            controller = ExecutionController.__new__(ExecutionController)
            req = ExecutionModeRequest(mode="replay")
            set_mode_fn = ExecutionController.set_mode.fn
            await set_mode_fn(controller, req, _fake_request(sub="alice", role="admin"))
            assert settings_mod.get_bool("execution.dev_active", False) is True

            # Step 2 — a REAL acquire, mirroring ReplayDriver.start()'s
            # own acquire call, under the same identity.
            session = await acquire_mode_session("alice", "admin", "replay")
            replay._session_value = session["_raw_value"]
            replay.active = True

            # Step 3 — natural end via replay's OWN real path: `_run_
            # loop()`'s `finally:` block calls `_rd_release_own_session()`
            # directly (replay has no separate natural-end wrapper, so
            # this already IS the real entrypoint).
            replay.active = False
            await replay._rd_release_own_session()

            # Step 4 — both the display AND the functional consequence.
            mode = _get_current_mode(is_prod=False)
            idle = is_engine_idle()

        assert mode == "idle"
        assert idle is True
        row = await _read_row(session_factory)
        assert row.value == ""

# ---------------------------------------------------------------------------
# G3 (audit iteration 2) -- SimDriver <-> ReplayDriver cross-driver stop on
# a same-owner (or forced) mode switch.
#
# Confirmed bug: `SimDriver.start()` / `ReplayDriver.start()` acquire the
# system-wide session lock directly via `_sd_acquire_session_or_raise()` /
# `_rd_acquire_session_or_raise()`, bypassing the navbar's own
# `_sm_apply_target()` sim/replay branch (the only place that previously
# paired `_ensure_opposite_driver_release_allowed()` with an actual
# `_stop_drivers(exclude=target)` call). A same-owner cross-mode switch
# resolved as a harmless `same_owner_switch` in `_cas_acquire()`'s own DB
# row with ZERO effect on the previously-active driver's own in-memory
# state -- both engines then ran genuinely concurrently.
#
# These tests exercise `SimDriver._sd_acquire_session_or_raise()` /
# `ReplayDriver._rd_acquire_session_or_raise()` directly -- the exact
# functions `execution.ensure_opposite_driver_stopped()` is now wired
# into -- rather than the full public `start()` (scenario loading /
# historical-data fetch is unrelated to this bug and already covered by
# `TestCrossDriverMutualExclusion` above).
# ---------------------------------------------------------------------------

class TestG3CrossDriverStopOnOwnerSwitch:
    async def test_same_owner_sim_then_replay_stops_sim_before_replay_acquires(
        self, session_factory,
    ):
        """The confirmed bug, fixed: the SAME operator already owns a
        `sim` run and switches directly to `replay` -- the previously
        active `SimDriver` must be genuinely stopped (its own `stop()`
        awaited, `active` flipped False) BEFORE the new `replay`
        session is acquired."""
        from backend.api.algo.sim.driver import SimDriver
        from backend.api.algo.replay.driver import ReplayDriver

        await _seed_row(session_factory, _occupied(mode="sim", owner="alice", role="admin"))
        sim = SimDriver.instance()
        sim.active = True
        sim._run_active = False
        sim._session_value = "whatever-sim-held"

        async def _sim_stop():
            sim.active = False
            sim._session_value = None
        sim_stop_mock = AsyncMock(side_effect=_sim_stop)

        replay = ReplayDriver()
        replay.active = False
        replay._session_value = None

        try:
            with _patch_async_session(session_factory), \
                 patch.object(sim, "stop", sim_stop_mock), \
                 patch("backend.api.algo.sim.driver.get_driver", return_value=sim), \
                 patch("backend.api.algo.replay.driver.get_replay_driver",
                       return_value=replay):
                await replay._rd_acquire_session_or_raise("alice", "admin", force=False)

            sim_stop_mock.assert_awaited_once()
            assert sim.active is False
            assert replay._session_value is not None
            row = await _read_row(session_factory)
            stored = json.loads(row.value)
            assert stored["mode"] == "replay"
            assert stored["owner"] == "alice"
        finally:
            sim.active = False
            sim._run_active = False
            sim._session_value = None

    async def test_same_owner_replay_then_sim_stops_replay_before_sim_acquires(
        self, session_factory,
    ):
        """Mirror of the above in the opposite direction."""
        from backend.api.algo.sim.driver import SimDriver
        from backend.api.algo.replay.driver import ReplayDriver

        await _seed_row(session_factory, _occupied(mode="replay", owner="alice", role="admin"))
        replay = ReplayDriver()
        replay.active = True
        replay._session_value = "whatever-replay-held"

        async def _replay_stop():
            replay.active = False
            replay._session_value = None
        replay_stop_mock = AsyncMock(side_effect=_replay_stop)

        sim = SimDriver.instance()
        sim.active = False
        sim._run_active = False
        sim._session_value = None

        try:
            with _patch_async_session(session_factory), \
                 patch.object(replay, "stop", replay_stop_mock), \
                 patch("backend.api.algo.replay.driver.get_replay_driver",
                       return_value=replay), \
                 patch("backend.api.algo.sim.driver.get_driver", return_value=sim):
                await sim._sd_acquire_session_or_raise("alice", "admin", force=False)

            replay_stop_mock.assert_awaited_once()
            assert replay.active is False
            assert sim._session_value is not None
            row = await _read_row(session_factory)
            stored = json.loads(row.value)
            assert stored["mode"] == "sim"
            assert stored["owner"] == "alice"
        finally:
            sim.active = False
            sim._run_active = False
            sim._session_value = None

    async def test_same_mode_restart_never_reaches_cross_driver_logic(
        self, session_factory,
    ):
        """Same mode (sim -> sim) is UNCHANGED: `start()`'s own
        pre-existing `self.active` guard refuses the second start
        BEFORE `_sd_acquire_session_or_raise()` -- and therefore
        `ensure_opposite_driver_stopped()` -- is ever reached."""
        from backend.api.algo.sim.driver import SimDriver, SimGuardError

        sim = SimDriver.instance()
        sim.active = True
        ensure_mock = AsyncMock()
        try:
            with patch("backend.api.algo.sim.driver.assert_enabled", return_value=None), \
                 patch("backend.api.routes.execution.ensure_opposite_driver_stopped",
                       ensure_mock):
                with pytest.raises(SimGuardError, match="already running"):
                    await sim.start("whatever-scenario-slug")
            ensure_mock.assert_not_awaited()
        finally:
            sim.active = False

    async def test_different_owner_no_force_still_conflicts_and_never_touches_driver(
        self, session_factory,
    ):
        """Regression guard -- a genuinely DIFFERENT owner's opposite-mode
        session, with no `force`, must still 409 exactly as before this
        fix, and the opposite driver's `stop()` must never even be
        awaited (nothing destructive happens on a rejected request)."""
        from backend.api.algo.replay.driver import ReplayDriver

        await _seed_row(session_factory, _occupied(mode="sim", owner="alice", role="trader"))
        sim = MagicMock()
        sim.active = True
        sim._run_active = False
        sim.stop = AsyncMock()

        replay = ReplayDriver()
        replay.active = False
        replay._session_value = None

        with _patch_async_session(session_factory), \
             patch("backend.api.algo.sim.driver.get_driver", return_value=sim), \
             patch("backend.api.algo.replay.driver.get_replay_driver",
                   return_value=replay):
            with pytest.raises(execmod.ModeSessionConflict) as exc_info:
                await replay._rd_acquire_session_or_raise("bob", "trader", force=False)

        assert exc_info.value.owner == "alice"
        assert exc_info.value.mode == "sim"
        sim.stop.assert_not_awaited()
        assert sim.active is True
        assert replay._session_value is None
        row = await _read_row(session_factory)
        assert json.loads(row.value)["owner"] == "alice"

    async def test_force_takeover_by_different_owner_also_stops_opposite_driver(
        self, session_factory,
    ):
        """NEWLY FIXED by this change -- before this fix, a `force=True`
        acquire against a DIFFERENT owner's opposite-mode session (via
        `/api/replay/start` or `/api/simulator/start` directly, bypassing
        the navbar) overwrote the session row but never touched the real
        driver object. Every pre-existing 'force stops it' test in this
        file goes through `set_mode()`, which separately calls
        `_stop_drivers()` -- that path was never broken. This test proves
        the DIRECT driver-start path is now ALSO fixed."""
        from backend.api.algo.sim.driver import SimDriver
        from backend.api.algo.replay.driver import ReplayDriver

        await _seed_row(session_factory, _occupied(mode="sim", owner="alice", role="trader"))
        sim = SimDriver.instance()
        sim.active = True
        sim._run_active = False
        sim._session_value = "whatever-sim-held"

        async def _sim_stop():
            sim.active = False
            sim._session_value = None
        sim_stop_mock = AsyncMock(side_effect=_sim_stop)

        replay = ReplayDriver()
        replay.active = False
        replay._session_value = None

        try:
            with _patch_async_session(session_factory), \
                 patch.object(sim, "stop", sim_stop_mock), \
                 patch("backend.api.algo.sim.driver.get_driver", return_value=sim), \
                 patch("backend.api.algo.replay.driver.get_replay_driver",
                       return_value=replay):
                await replay._rd_acquire_session_or_raise("bob", "admin", force=True)

            sim_stop_mock.assert_awaited_once()
            assert sim.active is False
            row = await _read_row(session_factory)
            stored = json.loads(row.value)
            assert stored["mode"] == "replay"
            assert stored["owner"] == "bob"
        finally:
            sim.active = False
            sim._run_active = False
            sim._session_value = None

    async def test_run_active_between_iterations_counts_as_running(
        self, session_factory,
    ):
        """A multi-iteration sim run (`start_run()`) reads `active=False`
        BETWEEN iterations while `_run_active` stays True for the whole
        run -- the cross-driver check must still detect it as genuinely
        running and stop it, or the scheduler would start its next
        iteration (`_session_held=True`, skipping its own acquire)
        concurrently with the new replay session."""
        from backend.api.algo.sim.driver import SimDriver
        from backend.api.algo.replay.driver import ReplayDriver

        await _seed_row(session_factory, _occupied(mode="sim", owner="alice", role="admin"))
        sim = SimDriver.instance()
        sim.active = False
        sim._run_active = True
        sim._session_value = "whatever-sim-run-held"

        async def _sim_stop():
            sim._run_active = False
            sim._session_value = None
        sim_stop_mock = AsyncMock(side_effect=_sim_stop)

        replay = ReplayDriver()
        replay.active = False
        replay._session_value = None

        try:
            with _patch_async_session(session_factory), \
                 patch.object(sim, "stop", sim_stop_mock), \
                 patch("backend.api.algo.sim.driver.get_driver", return_value=sim), \
                 patch("backend.api.algo.replay.driver.get_replay_driver",
                       return_value=replay):
                await replay._rd_acquire_session_or_raise("alice", "admin", force=False)

            sim_stop_mock.assert_awaited_once()
            assert sim._run_active is False
            assert replay._session_value is not None
        finally:
            sim.active = False
            sim._run_active = False
            sim._session_value = None

    async def test_opposite_driver_not_running_is_a_silent_noop(self, session_factory):
        """When the opposite driver isn't actually running (whatever the
        DB row says), `ensure_opposite_driver_stopped()` returns
        immediately -- no ownership gate, no `stop()` call. The acquire
        path itself (not this function) is what surfaces a genuine stale-
        row conflict, exactly as it did before this fix."""
        sim = MagicMock()
        sim.active = False
        sim._run_active = False
        sim.stop = AsyncMock()

        with patch("backend.api.algo.sim.driver.get_driver", return_value=sim):
            await execmod.ensure_opposite_driver_stopped("replay", "alice", "admin", False)

        sim.stop.assert_not_awaited()

    async def test_stop_failure_with_driver_still_running_refuses_replay_start(
        self, session_factory,
    ):
        """Fail-CLOSED case: the opposite driver's own `stop()` raises
        AND the driver genuinely never stopped (its `active` flag is
        unchanged). Proceeding into the new acquire here would recreate
        the exact concurrency bug this mechanism exists to prevent, so
        the replay side raises a plain `RuntimeError` (the SAME exception
        type `ReplayController.start()` already maps to HTTP 400) and the
        session row is left completely untouched."""
        from backend.api.algo.sim.driver import SimDriver
        from backend.api.algo.replay.driver import ReplayDriver

        await _seed_row(session_factory, _occupied(mode="sim", owner="alice", role="admin"))
        sim = SimDriver.instance()
        sim.active = True
        sim._run_active = False
        sim._session_value = "whatever-sim-held"
        sim_stop_mock = AsyncMock(side_effect=RuntimeError("stop() blew up"))

        replay = ReplayDriver()
        replay.active = False
        replay._session_value = None

        try:
            with _patch_async_session(session_factory), \
                 patch.object(sim, "stop", sim_stop_mock), \
                 patch("backend.api.algo.sim.driver.get_driver", return_value=sim), \
                 patch("backend.api.algo.replay.driver.get_replay_driver",
                       return_value=replay):
                with pytest.raises(RuntimeError, match="Could not confirm"):
                    await replay._rd_acquire_session_or_raise("alice", "admin", force=False)

            sim_stop_mock.assert_awaited_once()
            # Nothing was mutated: sim is still (as far as the system can
            # tell) the real owner, and replay never acquired anything.
            assert sim.active is True
            assert replay._session_value is None
            row = await _read_row(session_factory)
            assert json.loads(row.value)["mode"] == "sim"
        finally:
            sim.active = False
            sim._run_active = False
            sim._session_value = None

    async def test_stop_failure_with_driver_still_running_refuses_sim_start(
        self, session_factory,
    ):
        """Mirror of the above for the sim side -- raises `SimGuardError`
        (the exception type `SimulatorController.start()` already maps
        to HTTP 400), not a bare `RuntimeError` the sim route wouldn't
        catch (which would otherwise surface as an unexplained 500)."""
        from backend.api.algo.sim.driver import SimDriver, SimGuardError
        from backend.api.algo.replay.driver import ReplayDriver

        await _seed_row(session_factory, _occupied(mode="replay", owner="alice", role="admin"))
        replay = ReplayDriver()
        replay.active = True
        replay._session_value = "whatever-replay-held"
        replay_stop_mock = AsyncMock(side_effect=RuntimeError("stop() blew up"))

        sim = SimDriver.instance()
        sim.active = False
        sim._run_active = False
        sim._session_value = None

        try:
            with _patch_async_session(session_factory), \
                 patch.object(replay, "stop", replay_stop_mock), \
                 patch("backend.api.algo.replay.driver.get_replay_driver",
                       return_value=replay), \
                 patch("backend.api.algo.sim.driver.get_driver", return_value=sim):
                with pytest.raises(SimGuardError, match="Could not confirm"):
                    await sim._sd_acquire_session_or_raise("alice", "admin", force=False)

            replay_stop_mock.assert_awaited_once()
            assert replay.active is True
            assert sim._session_value is None
            row = await _read_row(session_factory)
            assert json.loads(row.value)["mode"] == "replay"
        finally:
            sim.active = False
            sim._run_active = False
            sim._session_value = None

    async def test_stop_raises_but_driver_flags_show_stopped_still_proceeds(
        self, session_factory,
    ):
        """`stop()`'s own internal teardown (recording flush, summary
        computation) can raise AFTER the driver has already flipped its
        own `active`/`_session_value` state back to stopped. Refusing
        the new start in that case would be wrong -- the opposite driver
        genuinely did stop. The decision is made on the OBSERVED
        post-state, never on whether `stop()` itself raised."""
        from backend.api.algo.sim.driver import SimDriver
        from backend.api.algo.replay.driver import ReplayDriver

        await _seed_row(session_factory, _occupied(mode="sim", owner="alice", role="admin"))
        sim = SimDriver.instance()
        sim.active = True
        sim._run_active = False
        sim._session_value = "whatever-sim-held"

        async def _sim_stop_then_raise():
            sim.active = False
            sim._run_active = False
            sim._session_value = None
            raise RuntimeError("summary computation blew up after stopping")
        sim_stop_mock = AsyncMock(side_effect=_sim_stop_then_raise)

        replay = ReplayDriver()
        replay.active = False
        replay._session_value = None

        try:
            with _patch_async_session(session_factory), \
                 patch.object(sim, "stop", sim_stop_mock), \
                 patch("backend.api.algo.sim.driver.get_driver", return_value=sim), \
                 patch("backend.api.algo.replay.driver.get_replay_driver",
                       return_value=replay):
                # Must NOT raise -- sim genuinely stopped despite its own
                # stop() raising afterward.
                await replay._rd_acquire_session_or_raise("alice", "admin", force=False)

            sim_stop_mock.assert_awaited_once()
            assert replay._session_value is not None
            row = await _read_row(session_factory)
            assert json.loads(row.value)["mode"] == "replay"
        finally:
            sim.active = False
            sim._run_active = False
            sim._session_value = None

    async def test_cross_driver_stop_reuses_dev_active_reset_mechanism(
        self, session_factory,
    ):
        """The cross-driver stop calls the OPPOSITE driver's REAL
        `stop()` (unmocked here) -- not a reimplementation of its release
        logic -- so `execution._restore_dev_active_after_session_end()`
        (the pre-existing F3/P2-5 mechanism) fires exactly as it would
        for an ordinary operator-initiated Stop, with no new dev_active
        handling added by this fix."""
        from backend.shared.helpers import settings as settings_mod
        from backend.api.algo.sim.driver import SimDriver
        from backend.api.algo.replay.driver import ReplayDriver

        occupying_raw = _occupied(mode="replay", owner="alice", role="admin")
        await _seed_row(session_factory, occupying_raw)
        async with session_factory() as s:
            s.add(Setting(
                category="execution", key="execution.dev_active",
                value_type="bool", value="true", default_value="false",
                description="",
            ))
            await s.commit()

        replay = ReplayDriver()
        replay.active = True
        replay.started_at = None
        replay._session_value = occupying_raw

        sim = SimDriver.instance()
        sim.active = False
        sim._run_active = False
        sim._session_value = None

        try:
            with _patch_async_session(session_factory), \
                 patch.object(settings_mod, "_CACHE", {}), \
                 patch("backend.api.algo.sim.driver.get_driver", return_value=sim), \
                 patch("backend.api.algo.replay.driver.get_replay_driver",
                       return_value=replay), \
                 patch("backend.api.algo.mode_session_summary.compute_session_summary",
                       new=AsyncMock(return_value=None)):
                # replay.stop() is the REAL method here -- proves the real
                # natural-end chain (release -> dev_active reset) fires.
                # Every assertion below MUST stay inside this `with` block
                # -- `_CACHE` and `async_session` are only patched for its
                # duration.
                await sim._sd_acquire_session_or_raise("alice", "admin", force=False)

                assert replay.active is False
                assert replay._session_value is None
                assert settings_mod.get_bool("execution.dev_active", True) is False
                row = await _read_row(session_factory)
                stored = json.loads(row.value)
                assert stored["mode"] == "sim"
                assert stored["owner"] == "alice"
        finally:
            sim.active = False
            sim._run_active = False
            sim._session_value = None
            replay.active = False
            replay._session_value = None
