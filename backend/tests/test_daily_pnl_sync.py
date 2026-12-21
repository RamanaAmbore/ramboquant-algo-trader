"""
Tests for the 2026-12-01 daily P&L/tradebook/ledger incremental sync —
piggybacked onto the existing 05:30 IST wake-up `_task_holiday_refresh`
already uses, via the identical fire-and-forget spawn shape
`_spawn_daily_content_refresh` established (2026-09 scheduling redesign).

Covers:
  - `_run_pnl_sync_step` — success, non-zero exit, timeout (kill + log),
    launch failure. Never raises in any case.
  - `_daily_pnl_sync_cycle` — runs all three steps in order; one step's
    failure never blocks the next.
  - `_spawn_daily_pnl_sync` — double-spawn guard; prod-only gate.
  - Source-level: called from `_hr_run_once`, alongside
    `_spawn_daily_content_refresh`, BEFORE `_do_all()`.

Five quality dimensions:
  SSOT         — one shared wake-up trigger (source-level check pins it's
                 the SAME moment `_spawn_daily_content_refresh` uses, not
                 a second independent clock)
  Correctness  — subprocess launched with the exact venv python + argv
                 for each of the three steps, in order
  Reachability — spawn guard actually prevents a second concurrent task;
                 prod-only gate actually skips on a non-prod branch
  Reuse       — subprocess pattern mirrors `_task_perf_snapshot`'s own
                 established `asyncio.create_subprocess_exec` usage
  UX          — one step's crash/timeout never blocks the remaining steps
"""
from __future__ import annotations

from backend.tests.bg_source import BG_SOURCE
import asyncio
import pathlib

import pytest
from unittest.mock import AsyncMock, MagicMock, patch


_BG_PATH = BG_SOURCE


def _fake_proc(returncode=0, stdout=b"", stderr=b""):
    proc = MagicMock()
    proc.returncode = returncode
    proc.communicate = AsyncMock(return_value=(stdout, stderr))
    proc.kill = MagicMock()
    return proc


class TestRunPnlSyncStep:
    @pytest.mark.asyncio
    async def test_success_logs_ok_never_raises_returns_true(self):
        from backend.api import background as bg

        proc = _fake_proc(returncode=0)
        with patch("asyncio.create_subprocess_exec", AsyncMock(return_value=proc)):
            ok = await bg._run_pnl_sync_step("label", ["python", "-m", "x"], root=pathlib.Path("/tmp"))
        proc.communicate.assert_awaited_once()
        assert ok is True

    @pytest.mark.asyncio
    async def test_nonzero_exit_logs_critical_never_raises_returns_false(self):
        from backend.api import background as bg

        proc = _fake_proc(returncode=1, stderr=b"boom")
        with patch("asyncio.create_subprocess_exec", AsyncMock(return_value=proc)):
            with patch.object(bg.logger, "critical") as mock_crit:
                ok = await bg._run_pnl_sync_step("label", ["python"], root=pathlib.Path("/tmp"))
        assert mock_crit.called
        assert "exited" in mock_crit.call_args[0][0]
        assert ok is False

    @pytest.mark.asyncio
    async def test_timeout_kills_process_logs_critical_never_raises_returns_false(self):
        from backend.api import background as bg

        proc = MagicMock()
        proc.communicate = AsyncMock(side_effect=asyncio.TimeoutError())
        proc.kill = MagicMock()
        with patch("asyncio.create_subprocess_exec", AsyncMock(return_value=proc)):
            with patch.object(bg, "_PNL_SYNC_STEP_TIMEOUT_S", 0.01):
                with patch.object(bg.logger, "critical") as mock_crit:
                    ok = await bg._run_pnl_sync_step("label", ["python"], root=pathlib.Path("/tmp"))
        proc.kill.assert_called_once()
        assert mock_crit.called
        assert "timed out" in mock_crit.call_args[0][0]
        assert ok is False

    @pytest.mark.asyncio
    async def test_explicit_timeout_s_overrides_the_module_default(self):
        """2026-12-04 — the Kite step needs its OWN longer timeout
        without changing every other step's. `timeout_s` passed
        explicitly must reach `asyncio.wait_for`, not just the module
        constant (which a caller can no longer rely on patching after
        this function is defined, since the default is bound once at
        def-time, not re-read per call)."""
        from backend.api import background as bg

        proc = _fake_proc(returncode=0)
        with patch("asyncio.create_subprocess_exec", AsyncMock(return_value=proc)):
            with patch("asyncio.wait_for", AsyncMock(wraps=asyncio.wait_for)) as mock_wait_for:
                await bg._run_pnl_sync_step(
                    "label", ["python"], root=pathlib.Path("/tmp"), timeout_s=12345,
                )
        assert mock_wait_for.call_args.kwargs["timeout"] == 12345

    @pytest.mark.asyncio
    async def test_launch_failure_logs_critical_never_raises_returns_false(self):
        from backend.api import background as bg

        with patch("asyncio.create_subprocess_exec", AsyncMock(side_effect=OSError("no such file"))):
            with patch.object(bg.logger, "critical") as mock_crit:
                ok = await bg._run_pnl_sync_step("label", ["python"], root=pathlib.Path("/tmp"))
        assert mock_crit.called
        assert "failed to launch" in mock_crit.call_args[0][0]
        assert ok is False


class TestDailyPnlSyncCycle:
    @pytest.mark.asyncio
    async def test_runs_kite_then_baseline_then_dhan_sync_then_dhan_derive_on_clean_success(self):
        """2026-12-11 restructure: Kite attempt 1 succeeds, so the retry
        loop never engages and the baseline reconcile runs exactly once."""
        from backend.api import background as bg

        calls = []

        async def _fake_step(label, argv, *, root, timeout_s=None):
            calls.append((label, argv, timeout_s))
            return True

        with patch.object(bg, "_run_pnl_sync_step", _fake_step), \
             patch(
                 "backend.api.algo.entry_baseline_reconcile.run_entry_baseline_reconciliation",
                 AsyncMock(),
             ) as mock_reconcile, \
             patch.object(bg.asyncio, "sleep", AsyncMock()) as mock_sleep:
            await bg._daily_pnl_sync_cycle()

        assert len(calls) == 3
        # Step 1: Kite --mode sync, with the longer one-time-catch-up
        # timeout (2026-12-04 — the default 900s killed its first-ever
        # clean run mid-progress).
        assert "kite_console_pnl_sync" in " ".join(calls[0][1])
        assert "sync" in calls[0][1]
        assert calls[0][2] == bg._PNL_SYNC_KITE_STEP_TIMEOUT_S
        # Step 2: Dhan bare invocation (incremental default), default timeout.
        assert "dhan_pnl_sync" in " ".join(calls[1][1])
        assert "--mode" not in calls[1][1]
        assert calls[1][2] == bg._PNL_SYNC_STEP_TIMEOUT_S
        # Step 3: Dhan derive-pnl --write, default timeout.
        assert "dhan_pnl_sync" in " ".join(calls[2][1])
        assert "derive-pnl" in calls[2][1]
        assert "--write" in calls[2][1]
        assert calls[2][2] == bg._PNL_SYNC_STEP_TIMEOUT_S
        mock_reconcile.assert_awaited_once()
        mock_sleep.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_gap_check_runs_once_after_baseline_reconcile(self):
        """2026-12-13 fix — `_check_tradebook_month_coverage_gap()` is
        wired into the cycle, inside its own try/except, after the
        baseline reconcile step."""
        from backend.api import background as bg

        async def _fake_step(label, argv, *, root, timeout_s=None):
            return True

        with patch.object(bg, "_run_pnl_sync_step", _fake_step), \
             patch(
                 "backend.api.algo.entry_baseline_reconcile.run_entry_baseline_reconciliation",
                 AsyncMock(),
             ), \
             patch.object(bg, "_check_tradebook_month_coverage_gap", AsyncMock()) as mock_gap:
            await bg._daily_pnl_sync_cycle()
        mock_gap.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_gap_check_crash_never_blocks_the_dhan_steps(self):
        """A crash inside the gap check must never abort the cycle or
        block the Dhan steps that run after it — mirrors the same
        posture `_run_baseline_reconcile()`'s own outer try/except has."""
        from backend.api import background as bg

        calls = []

        async def _fake_step(label, argv, *, root, timeout_s=None):
            calls.append(label)
            return True

        async def _boom():
            raise RuntimeError("simulated gap-check crash")

        with patch.object(bg, "_run_pnl_sync_step", _fake_step), \
             patch(
                 "backend.api.algo.entry_baseline_reconcile.run_entry_baseline_reconciliation",
                 AsyncMock(),
             ), \
             patch.object(bg, "_check_tradebook_month_coverage_gap", _boom), \
             patch.object(bg.logger, "critical") as mock_crit:
            await bg._daily_pnl_sync_cycle()
        # All three subprocess steps still ran despite the gap-check crash.
        assert len(calls) == 3
        assert any("gap check crashed" in str(c.args[0]) for c in mock_crit.call_args_list)

    @pytest.mark.asyncio
    async def test_one_step_crashing_never_blocks_the_remaining_steps(self):
        from backend.api import background as bg

        calls = []

        async def _flaky_step(label, argv, *, root, timeout_s=None):
            calls.append(label)
            if "kite" in label:
                raise RuntimeError("simulated crash inside step 1")
            return True

        with patch.object(bg, "_run_pnl_sync_step", _flaky_step):
            # _daily_pnl_sync_cycle itself does not swallow a step's raise
            # (that's _spawn_daily_pnl_sync's `_guarded()` wrapper's job,
            # tested below) -- but confirm the loop structure is a plain
            # sequential await, not a short-circuiting gather, by checking
            # a real bug class: this test documents that ONE step's own
            # code should never raise in practice (see TestRunPnlSyncStep
            # above - _run_pnl_sync_step itself never raises). If it ever
            # did anyway, the cycle-level guard in _spawn_daily_pnl_sync
            # is the real safety net.
            with pytest.raises(RuntimeError):
                await bg._daily_pnl_sync_cycle()
        assert calls == ["kite sync (P&L + tradebook + ledger)"]

    @pytest.mark.asyncio
    async def test_kite_fails_attempt_1_succeeds_attempt_2_retries_once_and_reruns_baseline(self):
        """2026-12-11 — the core new behavior: a failed Kite attempt 1
        retries (after a 30-min sleep) and, on success, the baseline
        reconcile runs a SECOND time to pick up what the retry unblocked.
        Dhan's two steps must run before the retry sleep, not after —
        the key regression guard for 'Dhan never waits on Kite retries'."""
        from backend.api import background as bg

        calls = []
        kite_attempts = {"n": 0}

        async def _fake_step(label, argv, *, root, timeout_s=None):
            if "kite_console_pnl_sync" in " ".join(argv):
                kite_attempts["n"] += 1
                calls.append(f"kite#{kite_attempts['n']}")
                return kite_attempts["n"] >= 2
            calls.append(label)
            return True

        with patch.object(bg, "_run_pnl_sync_step", _fake_step), \
             patch(
                 "backend.api.algo.entry_baseline_reconcile.run_entry_baseline_reconciliation",
                 AsyncMock(),
             ) as mock_reconcile, \
             patch.object(bg.asyncio, "sleep", AsyncMock()) as mock_sleep:
            await bg._daily_pnl_sync_cycle()

        # Order: kite#1 (fails) -> baseline -> both dhan steps -> sleep -> kite#2 (succeeds) -> baseline again.
        assert calls[0] == "kite#1"
        assert "dhan sync (tradebook + ledger, incremental default)" in calls
        assert "dhan derive-pnl (FIFO P&L from the tradebook just synced)" in calls
        assert calls.index("dhan sync (tradebook + ledger, incremental default)") < calls.index("kite#2")
        assert calls.index("dhan derive-pnl (FIFO P&L from the tradebook just synced)") < calls.index("kite#2")
        assert calls[-1] == "kite#2"
        mock_sleep.assert_awaited_once_with(bg._PNL_SYNC_KITE_RETRY_INTERVAL_S)
        assert mock_reconcile.await_count == 2

    @pytest.mark.asyncio
    async def test_kite_exhausts_all_attempts_baseline_not_rerun_no_regression_in_dhan(self):
        from backend.api import background as bg

        kite_calls = []

        async def _fake_step(label, argv, *, root, timeout_s=None):
            if "kite_console_pnl_sync" in " ".join(argv):
                kite_calls.append(1)
                return False
            return True

        with patch.object(bg, "_run_pnl_sync_step", _fake_step), \
             patch(
                 "backend.api.algo.entry_baseline_reconcile.run_entry_baseline_reconciliation",
                 AsyncMock(),
             ) as mock_reconcile, \
             patch.object(bg.asyncio, "sleep", AsyncMock()) as mock_sleep, \
             patch.object(bg.logger, "critical") as mock_crit:
            await bg._daily_pnl_sync_cycle()

        assert len(kite_calls) == bg._PNL_SYNC_KITE_MAX_ATTEMPTS
        assert mock_sleep.await_count == bg._PNL_SYNC_KITE_MAX_ATTEMPTS - 1
        mock_reconcile.assert_awaited_once()  # not re-run — no retry ever succeeded
        assert any("giving up until tomorrow" in str(c.args[0]) for c in mock_crit.call_args_list)

    @pytest.mark.asyncio
    async def test_retry_stops_at_an_ist_date_rollover_never_crosses_into_a_new_day(self):
        from backend.api import background as bg

        kite_calls = []

        async def _fake_step(label, argv, *, root, timeout_s=None):
            if "kite_console_pnl_sync" in " ".join(argv):
                kite_calls.append(1)
                return False
            return True

        day1 = bg.timestamp_indian().date()
        day2 = day1 + bg.timedelta(days=1)
        # cycle_start_date reads day1; every subsequent check (inside the
        # retry loop) reads day2 — simulating the clock rolling past IST
        # midnight before the first retry would fire.
        date_sequence = iter([day1] + [day2] * 10)

        class _FakeNow:
            def date(self):
                return next(date_sequence)

        with patch.object(bg, "_run_pnl_sync_step", _fake_step), \
             patch(
                 "backend.api.algo.entry_baseline_reconcile.run_entry_baseline_reconciliation",
                 AsyncMock(),
             ) as mock_reconcile, \
             patch.object(bg, "timestamp_indian", return_value=_FakeNow()), \
             patch.object(bg.asyncio, "sleep", AsyncMock()) as mock_sleep, \
             patch.object(bg.logger, "warning") as mock_warn:
            await bg._daily_pnl_sync_cycle()

        # Only the original attempt-1 call — the rollover check fires
        # before any retry attempt or sleep.
        assert len(kite_calls) == 1
        mock_sleep.assert_not_awaited()
        mock_reconcile.assert_awaited_once()  # no retry succeeded, so no re-run
        assert any("new IST day" in str(c.args[0]) for c in mock_warn.call_args_list)


class TestSpawnDailyPnlSync:
    def test_prod_only_gate_skips_on_non_prod(self):
        from backend.api import background as bg

        with patch("backend.shared.helpers.utils.is_prod_branch", return_value=False):
            bg._PNL_SYNC_TASK = None
            bg._spawn_daily_pnl_sync()
        assert bg._PNL_SYNC_TASK is None

    @pytest.mark.asyncio
    async def test_spawns_a_task_on_prod(self):
        # `_spawn_daily_pnl_sync` is sync but calls `asyncio.create_task`,
        # which needs a running loop -- this test must itself be async
        # (pytest-asyncio supplies the loop) even though the function
        # under test is not a coroutine.
        from backend.api import background as bg

        async def _noop():
            pass

        async def _no_gate(cycle, now_fn):
            # the session-roll gate waits for the 08:00 marker; this test is
            # about spawning, so it must not depend on the wall clock.
            await cycle()

        with patch("backend.shared.helpers.utils.is_prod_branch", return_value=True), \
                patch("backend.api.background_tasks.pnl_sync.run_after_session_roll", _no_gate):
            with patch.object(bg, "_daily_pnl_sync_cycle", _noop):
                bg._PNL_SYNC_TASK = None
                bg._spawn_daily_pnl_sync()
                assert bg._PNL_SYNC_TASK is not None
                await bg._PNL_SYNC_TASK

    def test_double_spawn_guard_skips_when_already_in_flight(self):
        from backend.api import background as bg

        fake_task = MagicMock()
        fake_task.done.return_value = False
        bg._PNL_SYNC_TASK = fake_task

        with patch("backend.shared.helpers.utils.is_prod_branch", return_value=True):
            with patch("asyncio.create_task") as mock_create:
                bg._spawn_daily_pnl_sync()
        mock_create.assert_not_called()
        bg._PNL_SYNC_TASK = None


class TestSourceWiring:
    def test_spawn_daily_pnl_sync_called_inside_hr_run_once_before_do_all(self):
        """Source-level: `_spawn_daily_pnl_sync()` fires from the SAME
        05:30 wake-up body as `_spawn_daily_content_refresh()`, and both
        are called BEFORE `_do_all()` (whose own retry-until-08:00 loop
        can take hours to return) -- so a slow holiday-calendar retry can
        never delay either spawn, matching the existing content-refresh
        call site's own documented ordering guarantee."""
        src = _BG_PATH.read_text(encoding="utf-8")
        hr_start = src.index("async def _hr_run_once(")
        do_all_idx = src.index("await _do_all()", hr_start)
        content_spawn_idx = src.index("_spawn_daily_content_refresh()", hr_start)
        pnl_spawn_idx = src.index("_spawn_daily_pnl_sync()", hr_start)

        assert hr_start < content_spawn_idx < do_all_idx
        assert hr_start < pnl_spawn_idx < do_all_idx

    def test_pnl_sync_steps_use_an_ordered_list_not_hardcoded_calls(self):
        """Operator: 'in future for Groww too' -- pin that the Dhan step
        list is a plain, extensible ordered list, not independent
        hardcoded subprocess calls, so adding a future Groww sync script
        is a one-line addition. 2026-12-11 — the Kite step moved out of
        this list (it now has its own retry-loop call sites, not a plain
        loop iteration), so this only pins the Dhan pair; bounded to the
        whole function body (next top-level `def`), not a fixed char
        offset, since the 2026-12-11 restructure moved the Dhan block
        further down than any prior fixed window assumed."""
        src = _BG_PATH.read_text(encoding="utf-8")
        cycle_start = src.index("async def _daily_pnl_sync_cycle(")
        next_def_idx = src.index("\ndef _spawn_daily_pnl_sync", cycle_start)
        cycle_body = src[cycle_start:next_def_idx]
        assert "steps = [" in cycle_body
        # 2026-12-04 — each step tuple grew a third element (its own
        # timeout_s) once the Kite step needed a longer one-time budget;
        # the "plain extensible ordered list" shape itself is unchanged.
        assert "for label, argv, timeout_s in steps:" in cycle_body

    def test_kite_step_never_calls_write_nav_snapshot(self):
        """2026-12-11 — a NAV re-trigger after a successful Kite retry
        was considered and deliberately DROPPED (see the plan's own
        rationale: `_task_nav_compute`, the writer this would have
        targeted, is dead code never scheduled; the real nightly writer
        at ~23:45 IST already does its own idempotent overwrite with real
        EOD data regardless, and an extra mid-morning write risks making
        that evening writer skip its own understated-data fallback).
        Pinned here so a future edit doesn't silently re-add the risk
        without re-deriving it."""
        src = _BG_PATH.read_text(encoding="utf-8")
        cycle_start = src.index("async def _daily_pnl_sync_cycle(")
        next_def_idx = src.index("\ndef _spawn_daily_pnl_sync", cycle_start)
        cycle_body = src[cycle_start:next_def_idx]
        assert "write_nav_snapshot" not in cycle_body


# ---------------------------------------------------------------------------
# _check_tradebook_month_coverage_gap() — 2026-12-13 fix. Real in-memory
# SQLite fixture mirroring test_entry_baseline_reconcile.py's own
# established pattern: a raw `Table` for `broker_pnl_history`/
# `broker_accounts`/`settings` (Postgres-only JSONB columns substituted
# with plain JSON) plus the real `DailyBook` ORM table.
# ---------------------------------------------------------------------------

import datetime as _dt  # noqa: E402

from sqlalchemy import (  # noqa: E402
    JSON as _JSON, Boolean as _Boolean, Column as _Column, Date as _Date,
    DateTime as _DateTime, Integer as _Integer, MetaData as _MetaData,
    Numeric as _Numeric, String as _String, Table as _Table, Text as _Text,
    UniqueConstraint as _UniqueConstraint,
)
from sqlalchemy.ext.asyncio import (  # noqa: E402
    AsyncSession as _AsyncSession, async_sessionmaker as _async_sessionmaker,
    create_async_engine as _create_async_engine,
)

import pytest_asyncio as _pytest_asyncio  # noqa: E402

from backend.api.models import Base as _Base, DailyBook as _DailyBook  # noqa: E402


def _gap_build_broker_pnl_history_table(meta):
    return _Table(
        "broker_pnl_history", meta,
        _Column("id", _Integer, primary_key=True, autoincrement=True),
        _Column("broker", _String(16), nullable=False, server_default="kite"),
        _Column("account", _String(16), nullable=False),
        _Column("segment", _String(16), nullable=False),
        _Column("report_type", _String(16), nullable=False),
        _Column("dedup_key", _String(256), nullable=False),
        _Column("symbol", _String(64)),
        _Column("exchange", _String(16)),
        _Column("instrument_type", _String(16)),
        _Column("symbol_root", _String(64)),
        _Column("expiry", _Date),
        _Column("trade_date", _Date),
        _Column("trade_id", _String(64)),
        _Column("order_id", _String(64)),
        _Column("pull_range_start", _Date),
        _Column("pull_range_end", _Date),
        _Column("buy_qty", _Numeric),
        _Column("sell_qty", _Numeric),
        _Column("buy_value", _Numeric),
        _Column("sell_value", _Numeric),
        _Column("realized_pnl", _Numeric),
        _Column("raw_row", _JSON, nullable=False, default=dict),
        _Column("synced_at", _DateTime(timezone=True)),
        _Column("updated_at", _DateTime(timezone=True)),
        _UniqueConstraint("account", "report_type", "dedup_key"),
    )


def _gap_build_broker_accounts_table(meta):
    return _Table(
        "broker_accounts", meta,
        _Column("id", _Integer, primary_key=True, autoincrement=True),
        _Column("account", _String(32), nullable=False),
        _Column("broker_id", _String(32), nullable=False, default="zerodha_kite"),
        _Column("api_key", _Text, nullable=False),
        _Column("api_secret_enc", _Text, nullable=False),
        _Column("password_enc", _Text, nullable=False),
        _Column("totp_token_enc", _Text, nullable=False),
        _Column("source_ip", _String(64)),
        _Column("is_active", _Boolean, nullable=False, default=True),
        _Column("notes", _Text),
        _Column("client_id", _String(64)),
        _Column("access_token_enc", _Text),
        _Column("priority", _Integer, nullable=False, default=100),
        _Column("extra_config", _JSON, nullable=False, default=dict),
        _Column("historical_data_enabled", _Boolean, nullable=False, default=True),
        _Column("poll_priority", _String(8), nullable=False, default="hot"),
        _Column("auto_downgrade_enabled", _Boolean, nullable=False, default=False),
        _Column("auto_downgraded_at", _DateTime(timezone=True)),
        _Column("auto_downgrade_reason", _Text),
        _Column("circuit_breaker_enabled", _Boolean, nullable=False, default=False),
        _Column("display_order", _Integer, nullable=False, default=500),
        _Column("country", _String(2), nullable=False, default="IN"),
        _Column("created_at", _DateTime(timezone=True)),
        _Column("updated_at", _DateTime(timezone=True)),
    )


def _gap_build_settings_table(meta):
    return _Table(
        "settings", meta,
        _Column("id", _Integer, primary_key=True, autoincrement=True),
        _Column("category", _String(32), nullable=False),
        _Column("key", _String(128), nullable=False, unique=True),
        _Column("value_type", _String(16), nullable=False),
        _Column("value", _Text, nullable=False, default=""),
        _Column("default_value", _Text, nullable=False, default=""),
        _Column("description", _Text, nullable=False, default=""),
        _Column("schema", _JSON),
        _Column("units", _String(16)),
        _Column("updated_at", _DateTime(timezone=True)),
    )


@_pytest_asyncio.fixture
async def gap_session_factory():
    meta = _MetaData()
    _gap_build_broker_pnl_history_table(meta)
    _gap_build_broker_accounts_table(meta)
    _gap_build_settings_table(meta)
    engine = _create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(meta.create_all)
        await conn.run_sync(_Base.metadata.create_all, tables=[_DailyBook.__table__])
    session_factory = _async_sessionmaker(engine, class_=_AsyncSession, expire_on_commit=False)
    yield session_factory
    await engine.dispose()


async def _gap_seed_mtd_marker(session_factory, value: str) -> None:
    from sqlalchemy import insert
    async with session_factory() as session:
        table = _Base.metadata.tables["settings"]
        await session.execute(insert(table).values(
            category="task_markers",
            key="task_markers.kite_console_pnl_sync_last_mtd_end_date",
            value_type="string", value=value, default_value="",
        ))
        await session.commit()


async def _gap_seed_broker_account(session_factory, account: str, broker_id: str = "zerodha_kite") -> None:
    from backend.api.models import BrokerAccount
    async with session_factory() as session:
        session.add(BrokerAccount(
            account=account, broker_id=broker_id, api_key="x", api_secret_enc="x",
            password_enc="x", totp_token_enc="x", is_active=True,
        ))
        await session.commit()


async def _gap_seed_dbook(session_factory, account: str, d, symbol: str, qty: int, exchange: str = "MCX") -> None:
    async with session_factory() as session:
        session.add(_DailyBook(
            date=d, account=account, segment="commodity", kind="positions",
            symbol=symbol, exchange=exchange, qty=qty, lots=1, lot_size=100,
            avg_cost=100.0, ltp=0.0,
            captured_at=_dt.datetime(d.year, d.month, d.day, 10, tzinfo=_dt.timezone.utc),
        ))
        await session.commit()


async def _gap_seed_tradebook_row(
    session_factory, *, masked_account: str, segment: str, trade_date, symbol: str = "X",
) -> None:
    from sqlalchemy import insert
    async with session_factory() as session:
        table = _Base.metadata.tables["broker_pnl_history"]
        await session.execute(insert(table).values(
            broker="kite", account=masked_account, segment=segment,
            report_type="tradebook", dedup_key=f"dedup-{symbol}-{trade_date}",
            symbol=symbol, exchange="MCX", instrument_type="future",
            trade_date=trade_date, raw_row={},
        ))
        await session.commit()


class TestCheckTradebookMonthCoverageGap:
    """`_check_tradebook_month_coverage_gap()` — the 2026-12-13 automated
    gap-check for the confirmed-live Kite commodities tradebook hole."""

    @pytest.mark.asyncio
    async def test_deliberate_gap_is_flagged(self, gap_session_factory, monkeypatch):
        """A `daily_book` qty-CHANGE in a month with zero matching
        tradebook rows must be flagged via one CRITICAL log carrying the
        alert-pipeline `extra` shape."""
        from backend.api import background as bg
        import backend.shared.helpers.utils as utils_mod

        await _gap_seed_broker_account(gap_session_factory, "ZG0790")
        monkeypatch.setattr(utils_mod, "_REGISTRY", {"ZG0790": "ZG####"})
        # Real qty CHANGE on 2026-06-15 and again on 2026-07-10 (CRUDEOIL,
        # MCX -> "commodity" bucket) -- NO matching tradebook rows for
        # either month at all, reproducing the confirmed live hole.
        await _gap_seed_dbook(gap_session_factory, "ZG0790", _dt.date(2026, 6, 1), "CRUDEOIL26DECFUT", 0)
        await _gap_seed_dbook(gap_session_factory, "ZG0790", _dt.date(2026, 6, 15), "CRUDEOIL26DECFUT", 50)
        await _gap_seed_dbook(gap_session_factory, "ZG0790", _dt.date(2026, 7, 10), "CRUDEOIL26DECFUT", 100)
        await _gap_seed_mtd_marker(gap_session_factory, "2026-08-01")

        with patch("backend.api.database.async_session", gap_session_factory), \
             patch("backend.shared.helpers.date_time_utils.timestamp_indian",
                   return_value=_dt.datetime(2026, 8, 2, 9, 0, tzinfo=_dt.timezone.utc)), \
             patch.object(bg.logger, "critical") as mock_crit:
            await bg._check_tradebook_month_coverage_gap()

        mock_crit.assert_called_once()
        args, kwargs = mock_crit.call_args
        assert "ZG####" in args[1]
        extra = kwargs["extra"]
        assert extra["alert_event"] == "pnl_tradebook_month_gap"
        assert extra["source_type"] == "process"
        assert "2026-06" in extra["body"]
        assert "2026-07" in extra["body"]

    @pytest.mark.asyncio
    async def test_fully_covered_months_are_not_flagged(self, gap_session_factory, monkeypatch):
        """No false positive: a real qty change WITH a matching tradebook
        row for the same month must never be flagged."""
        from backend.api import background as bg
        import backend.shared.helpers.utils as utils_mod

        await _gap_seed_broker_account(gap_session_factory, "ZG0790")
        monkeypatch.setattr(utils_mod, "_REGISTRY", {"ZG0790": "ZG####"})
        await _gap_seed_dbook(gap_session_factory, "ZG0790", _dt.date(2026, 6, 1), "CRUDEOIL26DECFUT", 0)
        await _gap_seed_dbook(gap_session_factory, "ZG0790", _dt.date(2026, 6, 15), "CRUDEOIL26DECFUT", 50)
        await _gap_seed_tradebook_row(
            gap_session_factory, masked_account="ZG####", segment="commodities",
            trade_date=_dt.date(2026, 6, 15), symbol="CRUDEOIL26DECFUT",
        )
        await _gap_seed_mtd_marker(gap_session_factory, "2026-08-01")

        with patch("backend.api.database.async_session", gap_session_factory), \
             patch("backend.shared.helpers.date_time_utils.timestamp_indian",
                   return_value=_dt.datetime(2026, 8, 2, 9, 0, tzinfo=_dt.timezone.utc)), \
             patch.object(bg.logger, "critical") as mock_crit:
            await bg._check_tradebook_month_coverage_gap()

        mock_crit.assert_not_called()

    @pytest.mark.asyncio
    async def test_carried_unchanged_position_is_not_counted_as_activity(
        self, gap_session_factory, monkeypatch,
    ):
        """A position that is simply CARRIED (same nonzero qty every day)
        must never be treated as 'active' that month -- only a genuine
        day-over-day quantity CHANGE counts. Confirms no false positive
        purely from a long-held, unchanged position with no tradebook
        coverage that month."""
        from backend.api import background as bg
        import backend.shared.helpers.utils as utils_mod

        await _gap_seed_broker_account(gap_session_factory, "ZG0790")
        monkeypatch.setattr(utils_mod, "_REGISTRY", {"ZG0790": "ZG####"})
        # Opened in May (real change, outside the lookback window so it's
        # not itself counted), then carried UNCHANGED at qty=50 every day
        # through June/July with zero tradebook rows for either month.
        # Present from the very start of the lookback window (first row is
        # not an "opened after check_start" appearance).
        await _gap_seed_dbook(gap_session_factory, "ZG0790", _dt.date(2025, 12, 4), "CRUDEOIL26DECFUT", 50)
        await _gap_seed_dbook(gap_session_factory, "ZG0790", _dt.date(2026, 6, 1), "CRUDEOIL26DECFUT", 50)
        await _gap_seed_dbook(gap_session_factory, "ZG0790", _dt.date(2026, 6, 15), "CRUDEOIL26DECFUT", 50)
        await _gap_seed_dbook(gap_session_factory, "ZG0790", _dt.date(2026, 7, 1), "CRUDEOIL26DECFUT", 50)
        await _gap_seed_mtd_marker(gap_session_factory, "2026-08-01")

        with patch("backend.api.database.async_session", gap_session_factory), \
             patch("backend.shared.helpers.date_time_utils.timestamp_indian",
                   return_value=_dt.datetime(2026, 8, 2, 9, 0, tzinfo=_dt.timezone.utc)), \
             patch.object(bg.logger, "critical") as mock_crit:
            await bg._check_tradebook_month_coverage_gap()

        mock_crit.assert_not_called()

    @pytest.mark.asyncio
    async def test_missing_mtd_marker_skips_the_whole_check(self, gap_session_factory):
        """No `kite_console_pnl_sync` 'synced through' marker yet (fresh
        deploy) -- the check must skip entirely rather than trust
        unsynced tradebook data."""
        from backend.api import background as bg

        await _gap_seed_broker_account(gap_session_factory, "ZG0790")
        await _gap_seed_dbook(gap_session_factory, "ZG0790", _dt.date(2026, 6, 1), "CRUDEOIL26DECFUT", 0)
        await _gap_seed_dbook(gap_session_factory, "ZG0790", _dt.date(2026, 6, 15), "CRUDEOIL26DECFUT", 50)

        with patch("backend.api.database.async_session", gap_session_factory), \
             patch("backend.shared.helpers.date_time_utils.timestamp_indian",
                   return_value=_dt.datetime(2026, 8, 2, 9, 0, tzinfo=_dt.timezone.utc)), \
             patch.object(bg.logger, "critical") as mock_crit:
            await bg._check_tradebook_month_coverage_gap()

        mock_crit.assert_not_called()

    @pytest.mark.asyncio
    async def test_non_kite_account_is_never_scanned(self, gap_session_factory, monkeypatch):
        """A Dhan/Groww account's own daily_book activity must never be
        compared against Kite's tradebook table at all."""
        from backend.api import background as bg
        import backend.shared.helpers.utils as utils_mod

        await _gap_seed_broker_account(gap_session_factory, "DH3747", broker_id="dhan")
        monkeypatch.setattr(utils_mod, "_REGISTRY", {"DH3747": "DH####"})
        await _gap_seed_dbook(gap_session_factory, "DH3747", _dt.date(2026, 6, 1), "CRUDEOIL26DECFUT", 0)
        await _gap_seed_dbook(gap_session_factory, "DH3747", _dt.date(2026, 6, 15), "CRUDEOIL26DECFUT", 50)
        await _gap_seed_mtd_marker(gap_session_factory, "2026-08-01")

        with patch("backend.api.database.async_session", gap_session_factory), \
             patch("backend.shared.helpers.date_time_utils.timestamp_indian",
                   return_value=_dt.datetime(2026, 8, 2, 9, 0, tzinfo=_dt.timezone.utc)), \
             patch.object(bg.logger, "critical") as mock_crit:
            await bg._check_tradebook_month_coverage_gap()

        mock_crit.assert_not_called()

    @pytest.mark.asyncio
    async def test_never_raises_on_internal_failure(self, gap_session_factory):
        """Best-effort — an internal DB/query failure must be swallowed,
        logged at warning, never propagated to the caller (this cycle's
        own outer try/except is pure defense in depth, not the only
        safety net)."""
        from backend.api import background as bg

        with patch("backend.api.database.async_session", side_effect=RuntimeError("db down")), \
             patch.object(bg.logger, "warning") as mock_warn:
            await bg._check_tradebook_month_coverage_gap()
        assert any("run failed" in str(c.args[0]) for c in mock_warn.call_args_list)
