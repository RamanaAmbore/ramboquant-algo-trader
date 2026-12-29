"""
Daily P&L/tradebook/ledger sync: the subprocess step wrapper, the three step commands
and the tradebook month-coverage gap check. When the steps run is the market cycle's
(`test_market_cycle_pnl_characterisation_2026_12_29.py`).
"""
from __future__ import annotations

import asyncio
import pathlib

import pytest
from unittest.mock import AsyncMock, MagicMock, patch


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


@pytest.mark.asyncio
async def test_each_step_runs_its_script_with_its_own_timeout():
    from backend.api import background as bg
    from backend.api.background_tasks import pnl_sync as ps

    calls = []

    async def _fake_step(label, argv, *, root, timeout_s=None):
        calls.append((argv[1:], timeout_s))
        return True

    with patch.object(ps, "_run_pnl_sync_step", _fake_step):
        assert await bg._run_kite_sync_step()
        assert await bg._run_dhan_sync_step()
        assert await bg._run_dhan_derive_step()
    assert calls == [
        (["-m", "scripts.kite_console_pnl_sync", "--mode", "sync"],
         bg._PNL_SYNC_KITE_STEP_TIMEOUT_S),
        (["-m", "scripts.dhan_pnl_sync"], bg._PNL_SYNC_STEP_TIMEOUT_S),
        (["-m", "scripts.dhan_pnl_sync", "--mode", "derive-pnl", "--write"],
         bg._PNL_SYNC_STEP_TIMEOUT_S),
    ]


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
