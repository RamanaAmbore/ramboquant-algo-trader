"""
Tests for Sprint 27 — shared end-of-run performance summary
(`backend.api.algo.mode_session_summary.compute_session_summary()`),
extracted from `SimDriver._compute_iteration_summary()` /
`_compute_iteration_fees()`, now also used by `ReplayDriver` (which has
no summary at all before this sprint), and persisted onto the Sprint 22
`ModeSession.summary` column at session-close time.

DB tests use a real in-memory SQLite engine against the REAL
`ModeSession` / `AlgoOrder` ORM tables — same precedent as
`test_mode_session_history_sprint22a.py`'s own `session_factory` fixture
(copied here rather than imported, to keep this file self-contained and
independent of that file's own fixture evolving).

Migration statement-shape tests use the `_FakeTxConn` convention from
`test_migrate_agent_events_mode.py` / `test_mode_session_history_
sprint22a.py` — this codebase's migration tests assert on SQL text, never
against a real Postgres connection (Postgres-only syntax like `ADD
COLUMN IF NOT EXISTS` cannot run on the sqlite test DB).
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch

import pytest
import pytest_asyncio
from sqlalchemy import JSON, Column, DateTime, Integer, MetaData, String, Table, Text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

import backend.api.database as dbmod
from backend.api.algo.mode_session_summary import (
    compute_session_summary,
    _gross_pnl_from_fill_rows,
    _gross_pnl_from_positions,
    _session_fees,
)
from backend.api.models import AlgoOrder, Base, ModeSession, Setting
from backend.api.routes import execution as execmod


# ---------------------------------------------------------------------------
# Shared in-memory SQLite fixture — real ModeSession/AlgoOrder ORM tables.
# ---------------------------------------------------------------------------

def _build_settings_table(meta: MetaData) -> Table:
    """SQLite-compatible substitute for `Setting.__table__` (`schema` is
    Postgres-only JSONB) — mirrors `test_mode_session_history_
    sprint22a.py`'s own helper exactly."""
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
            tables=[ModeSession.__table__, AlgoOrder.__table__],
        )
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    yield factory
    await engine.dispose()


def _patch_async_session(factory):
    return patch("backend.api.database.async_session", new=factory)


def _patch_execution_async_session(factory):
    return patch("backend.api.database.async_session", new=factory)


def _mk_order(**kw) -> AlgoOrder:
    defaults = dict(
        account="A1", exchange="NFO", status="FILLED",
    )
    defaults.update(kw)
    return AlgoOrder(**defaults)


BASE_T = datetime(2026, 1, 1, 10, 0, 0)


# ---------------------------------------------------------------------------
# 1. Sim byte-identical regression — the core proof for the extraction.
# ---------------------------------------------------------------------------

class TestComputeSessionSummarySimByteIdentical:
    """`compute_session_summary(mode="sim", positions_rows=...)` must
    produce byte-identical output to the OLD inline computation that
    used to live in `SimDriver._compute_iteration_summary()` /
    `_compute_iteration_fees()` (both now removed from sim/driver.py)."""

    def _old_inline_summary(self, *, positions_rows, tick_index, regime,
                             total_fees, extra) -> dict:
        """Literal reproduction of the pre-extraction
        `_compute_iteration_summary()` body, for the regression proof —
        deliberately NOT calling any shared code, so this is a true
        independent re-derivation of the OLD formula."""
        rows = list(positions_rows)
        total_pnl = sum(float(r.get("pnl") or 0) for r in rows)
        hung = sum(1 for r in rows if int(r.get("quantity") or 0) != 0)
        out = {
            "tick_index": tick_index,
            "total_pnl_remaining": total_pnl,
            "total_fees": round(float(total_fees), 2),
            "net_pnl_remaining": round(total_pnl - float(total_fees), 2),
            "hung_positions": hung,
            "regime": regime,
        }
        out.update(extra)
        return out

    def _old_inline_fees(self, orders: list[AlgoOrder], started_at: datetime) -> float:
        """Literal reproduction of the pre-extraction
        `_compute_iteration_fees()` body (the real `compute_order_fees`,
        not re-derived — that function itself is explicitly untouched by
        this sprint)."""
        from backend.shared.helpers.fees import compute_order_fees
        fees = 0.0
        for o in orders:
            if o.created_at < started_at:
                continue
            fees += compute_order_fees({
                "tradingsymbol": o.symbol, "transaction_type": o.transaction_type,
                "quantity": o.quantity, "fill_price": o.fill_price,
                "initial_price": o.initial_price,
            })
        return fees

    @pytest.mark.asyncio
    async def test_byte_identical_to_old_sim_formula(self, session_factory):
        positions_rows = [
            {"tradingsymbol": "NIFTY24DECFUT", "pnl": 1500.0, "quantity": 50},
            {"tradingsymbol": "NIFTY24DEC20000CE", "pnl": -300.0, "quantity": 0},
            {"tradingsymbol": "BANKNIFTY24DEC45000PE", "pnl": 220.5, "quantity": 25},
        ]
        orders = [
            _mk_order(symbol="NIFTY24DEC20000CE", transaction_type="SELL",
                      quantity=50, fill_price=150.0, mode="sim",
                      created_at=BASE_T + timedelta(minutes=1)),
            _mk_order(symbol="BANKNIFTY24DEC45000PE", transaction_type="BUY",
                      quantity=25, fill_price=80.0, mode="sim",
                      created_at=BASE_T + timedelta(minutes=2)),
            # Before the window — must NOT be counted by either formula.
            _mk_order(symbol="NIFTY24DEC20000CE", transaction_type="SELL",
                      quantity=999, fill_price=999.0, mode="sim",
                      created_at=BASE_T - timedelta(minutes=5)),
        ]
        async with session_factory() as s:
            s.add_all(orders)
            await s.commit()

        expected_fees = self._old_inline_fees(orders, BASE_T)
        expected = self._old_inline_summary(
            positions_rows=positions_rows, tick_index=42, regime="bull",
            total_fees=expected_fees,
            extra={"lifespan_exhausted_agents": ["agent-a", "agent-b"]},
        )
        # Sprint 28 — `win_count`/`loss_count`/`scratch_count`/
        # `max_drawdown` are legitimately NEW keys the old inline formula
        # never had. Both fixture orders are single-leg (no matching
        # opposite-side fill within the window for the same symbol), so
        # neither is FLAT — both are excluded from win/loss/scratch
        # entirely (same as `non_flat`/`hung_positions`). No `pnl_history`
        # was passed, so `max_drawdown` is the documented `0.0` default.
        # Sprint 29 — `equity_curve` is likewise a legitimately NEW key,
        # downsampled from the same (absent) `pnl_history` → `[]`.
        # Sprint 30 — `benchmark_curve` is likewise a legitimately NEW
        # key; no `price_history` was passed, so it degrades to `[]`.
        expected.update({
            "win_count": 0, "loss_count": 0, "scratch_count": 0,
            "max_drawdown": 0.0,
            "equity_curve": [],
            "benchmark_curve": [],
        })

        with _patch_async_session(session_factory):
            actual = await compute_session_summary(
                mode="sim", session_started_at=BASE_T, tick_index=42,
                positions_rows=positions_rows, regime="bull",
                extra={"lifespan_exhausted_agents": ["agent-a", "agent-b"]},
            )

        assert actual == expected

    @pytest.mark.asyncio
    async def test_aborted_path_zero_fees_matches_old_default(self, session_factory):
        """The pre-extraction aborted/cancelled path called
        `_compute_iteration_summary()` with NO `total_fees` override —
        its own default was `0.0`, meaning NO fee DB query ever ran on
        that path. `total_fees=0.0` here must reproduce that exactly,
        even though real fee-bearing orders exist in the window."""
        positions_rows = [{"tradingsymbol": "X", "pnl": 100.0, "quantity": 5}]
        orders = [
            _mk_order(symbol="NIFTY24DEC20000CE", transaction_type="SELL",
                      quantity=50, fill_price=150.0, mode="sim",
                      created_at=BASE_T + timedelta(minutes=1)),
        ]
        async with session_factory() as s:
            s.add_all(orders)
            await s.commit()

        with _patch_async_session(session_factory):
            actual = await compute_session_summary(
                mode="sim", session_started_at=BASE_T, tick_index=7,
                positions_rows=positions_rows, regime="chop",
                total_fees=0.0,
                extra={"lifespan_exhausted_agents": []},
            )

        # Sprint 28 — the lone SELL in-window is a single-leg (non-flat)
        # order, so win/loss/scratch are all 0; no `pnl_history` passed,
        # so `max_drawdown` is the documented `0.0` default. Sprint 29 —
        # `equity_curve` downsamples that same absent `pnl_history` → `[]`.
        # Sprint 30 — no `price_history` passed, so `benchmark_curve` is
        # likewise `[]`.
        assert actual == {
            "tick_index": 7, "total_pnl_remaining": 100.0,
            "total_fees": 0.0, "net_pnl_remaining": 100.0,
            "hung_positions": 1, "regime": "chop",
            "win_count": 0, "loss_count": 0, "scratch_count": 0,
            "max_drawdown": 0.0,
            "equity_curve": [],
            "benchmark_curve": [],
            "lifespan_exhausted_agents": [],
        }


# ---------------------------------------------------------------------------
# 2. Replay's own gross-P&L derivation (flat-symbol net value).
# ---------------------------------------------------------------------------

class TestReplayGrossPnlFlatSymbol:
    @pytest.mark.asyncio
    async def test_flat_symbol_net_value_is_sell_minus_buy(self, session_factory):
        """BUY 50 @100, SELL 50 @120 on the same symbol → flat, realized
        = 50*120 - 50*100 = 1000."""
        orders = [
            _mk_order(symbol="NIFTY24DECFUT", transaction_type="BUY",
                      quantity=50, initial_price=100.0, status="FILLED",
                      mode="replay", created_at=BASE_T + timedelta(minutes=1)),
            _mk_order(symbol="NIFTY24DECFUT", transaction_type="SELL",
                      quantity=50, initial_price=120.0, status="FILLED",
                      mode="replay", created_at=BASE_T + timedelta(minutes=2)),
        ]
        async with session_factory() as s:
            s.add_all(orders)
            await s.commit()

        with _patch_async_session(session_factory):
            result = await _gross_pnl_from_fill_rows(
                mode="replay", session_started_at=BASE_T,
            )
        assert result.total_pnl == pytest.approx(1000.0)
        assert result.non_flat == 0
        # A winning flat pair (sell 120 > buy 100) — Sprint 28.
        assert result.win_count == 1
        assert result.loss_count == 0
        assert result.scratch_count == 0

    @pytest.mark.asyncio
    async def test_unfilled_and_rejected_rows_excluded(self, session_factory):
        """Only `status == 'FILLED'` rows represent an actual executed
        trade — an UNFILLED row still carries a recorded limit price but
        never traded, and a REJECTED row carries no price. Including
        either would misstate turnover that never happened."""
        orders = [
            _mk_order(symbol="X", transaction_type="BUY", quantity=10,
                      initial_price=50.0, status="UNFILLED", mode="replay",
                      created_at=BASE_T + timedelta(minutes=1)),
            _mk_order(symbol="X", transaction_type="SELL", quantity=10,
                      initial_price=None, status="REJECTED", mode="replay",
                      created_at=BASE_T + timedelta(minutes=2)),
        ]
        async with session_factory() as s:
            s.add_all(orders)
            await s.commit()

        with _patch_async_session(session_factory):
            result = await _gross_pnl_from_fill_rows(
                mode="replay", session_started_at=BASE_T,
            )
        assert result.total_pnl == 0.0
        assert result.non_flat == 0
        assert result.win_count == 0
        assert result.loss_count == 0
        assert result.scratch_count == 0

    @pytest.mark.asyncio
    async def test_end_to_end_via_compute_session_summary_positions_rows_none(
        self, session_factory,
    ):
        orders = [
            _mk_order(symbol="NIFTY24DECFUT", transaction_type="BUY",
                      quantity=50, initial_price=100.0, status="FILLED",
                      mode="replay", created_at=BASE_T + timedelta(minutes=1)),
            _mk_order(symbol="NIFTY24DECFUT", transaction_type="SELL",
                      quantity=50, initial_price=120.0, status="FILLED",
                      mode="replay", created_at=BASE_T + timedelta(minutes=2)),
        ]
        async with session_factory() as s:
            s.add_all(orders)
            await s.commit()

        with _patch_async_session(session_factory):
            summary = await compute_session_summary(
                mode="replay", session_started_at=BASE_T, tick_index=10,
                positions_rows=None,
            )
        assert summary["total_pnl_remaining"] == pytest.approx(1000.0)
        assert summary["hung_positions"] == 0
        assert summary["regime"] is None
        # F&O (symbol ends FUT) + a SELL leg → nonzero fee.
        assert summary["total_fees"] > 0
        # Sprint 28 — the flat pair closed with a real profit (sell 120 >
        # buy 100) → one win, no loss, no scratch; no `pnl_history` was
        # passed, so `max_drawdown` stays the documented `0.0` default.
        assert summary["win_count"] == 1
        assert summary["loss_count"] == 0
        assert summary["scratch_count"] == 0
        assert summary["max_drawdown"] == 0.0


# ---------------------------------------------------------------------------
# 3. Non-flat symbol exclusion (explicit, documented decision).
# ---------------------------------------------------------------------------

class TestReplayNonFlatSymbolExcluded:
    @pytest.mark.asyncio
    async def test_non_flat_symbol_excluded_from_pnl_and_counted_as_hung(
        self, session_factory,
    ):
        """A symbol left with a nonzero net position at the end of the
        window is EXCLUDED from the P&L sum (mirrors `scripts/
        dhan_pnl_sync.py:get_dhan_tradebook_realized_pnl()`'s own "exclude
        non-flat, count it separately" discipline) and counted instead
        under `hung_positions` — replay's analogue of sim's open/"hung"
        count, since replay tracks no live open/closed state of its own.
        """
        orders = [
            # Flat symbol — contributes its own realized P&L.
            _mk_order(symbol="NIFTY24DECFUT", transaction_type="BUY",
                      quantity=50, initial_price=100.0, status="FILLED",
                      mode="replay", created_at=BASE_T + timedelta(minutes=1)),
            _mk_order(symbol="NIFTY24DECFUT", transaction_type="SELL",
                      quantity=50, initial_price=120.0, status="FILLED",
                      mode="replay", created_at=BASE_T + timedelta(minutes=2)),
            # Non-flat symbol — a lone BUY with no matching SELL. Must be
            # EXCLUDED from total_pnl_remaining, counted as hung.
            _mk_order(symbol="BANKNIFTY24DEC45000PE", transaction_type="BUY",
                      quantity=10, initial_price=50.0, status="FILLED",
                      mode="replay", created_at=BASE_T + timedelta(minutes=3)),
        ]
        async with session_factory() as s:
            s.add_all(orders)
            await s.commit()

        with _patch_async_session(session_factory):
            result = await _gross_pnl_from_fill_rows(
                mode="replay", session_started_at=BASE_T,
            )
        # Only the flat symbol's 1000 counts — the non-flat symbol's
        # buy_value (500) must NEVER be subtracted into the total.
        assert result.total_pnl == pytest.approx(1000.0)
        assert result.non_flat == 1
        # Sprint 28 — the flat symbol is a win; the non-flat symbol is
        # excluded from win/loss/scratch entirely, same as from total_pnl.
        assert result.win_count == 1
        assert result.loss_count == 0
        assert result.scratch_count == 0

    @pytest.mark.asyncio
    async def test_multiple_non_flat_symbols_all_counted(self, session_factory):
        orders = [
            _mk_order(symbol="A", transaction_type="BUY", quantity=1,
                      initial_price=10.0, status="FILLED", mode="replay",
                      created_at=BASE_T + timedelta(minutes=1)),
            _mk_order(symbol="B", transaction_type="SELL", quantity=2,
                      initial_price=20.0, status="FILLED", mode="replay",
                      created_at=BASE_T + timedelta(minutes=2)),
        ]
        async with session_factory() as s:
            s.add_all(orders)
            await s.commit()

        with _patch_async_session(session_factory):
            result = await _gross_pnl_from_fill_rows(
                mode="replay", session_started_at=BASE_T,
            )
        assert result.total_pnl == 0.0
        assert result.non_flat == 2
        # Sprint 28 — both symbols are non-flat → excluded from win/
        # loss/scratch, same as from total_pnl.
        assert result.win_count == 0
        assert result.loss_count == 0
        assert result.scratch_count == 0


# ---------------------------------------------------------------------------
# 4. Fees — mode parameter correctly scopes the AlgoOrder query.
# ---------------------------------------------------------------------------

class TestFeesModeFiltering:
    @pytest.mark.asyncio
    async def test_sim_and_replay_fees_never_cross_contaminate(self, session_factory):
        """A sim order and a replay order sharing the SAME `created_at`
        window must never be summed into each other's fee total — the
        real, testable cross-contamination risk this sprint's own
        generalization (`AlgoOrder.mode == mode`, not a bare 'sim'
        literal) exists to prevent."""
        same_ts = BASE_T + timedelta(minutes=1)
        sim_order = _mk_order(
            symbol="NIFTY24DEC20000CE", transaction_type="SELL", quantity=50,
            fill_price=150.0, mode="sim", created_at=same_ts,
        )
        replay_order = _mk_order(
            symbol="BANKNIFTY24DEC45000PE", transaction_type="SELL", quantity=25,
            fill_price=80.0, mode="replay", created_at=same_ts,
        )
        async with session_factory() as s:
            s.add_all([sim_order, replay_order])
            await s.commit()

        with _patch_async_session(session_factory):
            sim_fees = await _session_fees(mode="sim", session_started_at=BASE_T)
            replay_fees = await _session_fees(mode="replay", session_started_at=BASE_T)

        from backend.shared.helpers.fees import compute_order_fees
        expected_sim = compute_order_fees({
            "tradingsymbol": "NIFTY24DEC20000CE", "transaction_type": "SELL",
            "quantity": 50, "fill_price": 150.0, "initial_price": None,
        })
        expected_replay = compute_order_fees({
            "tradingsymbol": "BANKNIFTY24DEC45000PE", "transaction_type": "SELL",
            "quantity": 25, "fill_price": 80.0, "initial_price": None,
        })
        assert sim_fees == pytest.approx(expected_sim)
        assert replay_fees == pytest.approx(expected_replay)
        assert sim_fees != replay_fees
        # Neither total accidentally includes the other order's fee.
        assert sim_fees != pytest.approx(expected_sim + expected_replay)
        assert replay_fees != pytest.approx(expected_sim + expected_replay)

    @pytest.mark.asyncio
    async def test_no_session_started_at_short_circuits_to_zero(self):
        assert await _session_fees(mode="sim", session_started_at=None) == 0.0


# ---------------------------------------------------------------------------
# 5. Sim's own positions-rows gross-P&L source (unit-level).
# ---------------------------------------------------------------------------

class TestGrossPnlFromPositions:
    def test_sums_pnl_and_counts_nonzero_quantity(self):
        rows = [
            {"pnl": 100.0, "quantity": 5},
            {"pnl": -40.0, "quantity": 0},
            {"pnl": 10.0, "quantity": 2},
        ]
        total, hung = _gross_pnl_from_positions(rows)
        assert total == pytest.approx(70.0)
        assert hung == 2

    def test_empty_rows(self):
        assert _gross_pnl_from_positions([]) == (0.0, 0)


# ---------------------------------------------------------------------------
# 6. `ModeSession.summary` migration + end-to-end persistence.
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
        asyncio.run(dbmod._migrate_mode_sessions_summary(conn))
        joined = "\n".join(conn.executed)
        assert "ALTER TABLE mode_sessions" in joined
        assert "ADD COLUMN IF NOT EXISTS" in joined
        assert "summary JSONB" in joined

    def test_idempotent_second_run_byte_identical(self):
        conn1 = _FakeTxConn()
        asyncio.run(dbmod._migrate_mode_sessions_summary(conn1))
        first_run = list(conn1.executed)

        conn2 = _FakeTxConn()
        asyncio.run(dbmod._migrate_mode_sessions_summary(conn2))
        second_run = list(conn2.executed)
        assert first_run == second_run

    def test_wired_into_init_db_after_start_params(self):
        import inspect
        src = inspect.getsource(dbmod.migrate_schema)
        start_params_idx = src.index("_migrate_mode_sessions_start_params(conn)")
        summary_idx = src.index("_migrate_mode_sessions_summary(conn)")
        cli_idx = src.index("_migrate_agents_cli_source(conn)")
        assert start_params_idx < summary_idx < cli_idx


class TestModeSessionSummaryColumnShape:
    def test_column_is_nullable_json(self):
        col = ModeSession.__table__.c.summary
        assert col.nullable is True


@pytest.fixture(autouse=True)
def _reset_current_history_id_accessor():
    execmod._set_current_history_id(None)
    yield
    execmod._set_current_history_id(None)


class TestModeSessionSummaryPersistence:
    @pytest.mark.asyncio
    async def test_close_with_summary_persists_onto_row(self, session_factory):
        async with session_factory() as s:
            row = ModeSession(mode="replay", owner="op", owner_role="admin")
            s.add(row)
            await s.commit()
            await s.refresh(row)
            history_id = row.id

        expected_summary = {
            "tick_index": 10, "total_pnl_remaining": 1000.0,
            "total_fees": 32.72, "net_pnl_remaining": 967.28,
            "hung_positions": 0, "regime": None,
        }
        with _patch_execution_async_session(session_factory):
            await execmod._close_mode_session_history(
                history_id, "released", expected_summary,
            )

        from sqlalchemy import select
        async with session_factory() as s:
            fetched = (await s.execute(
                select(ModeSession).where(ModeSession.id == history_id)
            )).scalar_one()
        assert fetched.summary == expected_summary
        assert fetched.end_reason == "released"
        assert fetched.ended_at is not None

    @pytest.mark.asyncio
    async def test_no_summary_leaves_column_none(self, session_factory):
        async with session_factory() as s:
            row = ModeSession(mode="sim", owner="op")
            s.add(row)
            await s.commit()
            await s.refresh(row)
            history_id = row.id

        with _patch_execution_async_session(session_factory):
            await execmod._close_mode_session_history(history_id, "released")

        from sqlalchemy import select
        async with session_factory() as s:
            fetched = (await s.execute(
                select(ModeSession).where(ModeSession.id == history_id)
            )).scalar_one()
        assert fetched.summary is None

    @pytest.mark.asyncio
    async def test_idempotent_second_close_never_overwrites_summary(
        self, session_factory,
    ):
        """The pre-existing `ended_at IS NULL` guard already makes a
        second close of the same row a no-op — this extends that
        guarantee to `summary`: a second call with a DIFFERENT summary
        must not overwrite the first one."""
        async with session_factory() as s:
            row = ModeSession(mode="sim", owner="op")
            s.add(row)
            await s.commit()
            await s.refresh(row)
            history_id = row.id

        with _patch_execution_async_session(session_factory):
            await execmod._close_mode_session_history(
                history_id, "released", {"total_pnl_remaining": 111.0},
            )
            await execmod._close_mode_session_history(
                history_id, "force_takeover", {"total_pnl_remaining": 999.0},
            )

        from sqlalchemy import select
        async with session_factory() as s:
            fetched = (await s.execute(
                select(ModeSession).where(ModeSession.id == history_id)
            )).scalar_one()
        assert fetched.summary == {"total_pnl_remaining": 111.0}
        assert fetched.end_reason == "released"

    @pytest.mark.asyncio
    async def test_non_json_safe_summary_degrades_to_none_without_raising(
        self, session_factory,
    ):
        async with session_factory() as s:
            row = ModeSession(mode="sim", owner="op")
            s.add(row)
            await s.commit()
            await s.refresh(row)
            history_id = row.id

        # `default=str` in `_close_safe_summary()`'s json.dumps handles
        # most non-JSON-native objects (e.g. a set) by stringifying them
        # rather than raising — a genuinely unrecoverable case is a
        # circular reference, which `json.dumps` rejects with a
        # `ValueError` BEFORE `default` ever gets a chance (recursion
        # detection runs first).
        bad_summary: dict = {"ok": 1.0}
        bad_summary["self"] = bad_summary

        with _patch_execution_async_session(session_factory):
            await execmod._close_mode_session_history(
                history_id, "released", bad_summary,
            )

        from sqlalchemy import select
        async with session_factory() as s:
            fetched = (await s.execute(
                select(ModeSession).where(ModeSession.id == history_id)
            )).scalar_one()
        assert fetched.summary is None
        assert fetched.end_reason == "released"
        assert fetched.ended_at is not None


# ---------------------------------------------------------------------------
# 7. Driver wiring — SimDriver's two call sites, ReplayDriver's one.
# ---------------------------------------------------------------------------

class TestSimDriverWiring:
    @pytest.fixture
    def fresh_sim_driver(self):
        from backend.api.algo.sim.driver import SimDriver
        SimDriver._instance = None
        SimDriver._initialized = False
        drv = SimDriver()
        yield drv
        SimDriver._instance = None
        SimDriver._initialized = False

    @pytest.mark.asyncio
    async def test_aborted_iteration_calls_shared_function_with_zero_fees(
        self, fresh_sim_driver,
    ):
        drv = fresh_sim_driver
        drv.iteration_started_at = BASE_T
        drv.iteration_regime = "bull"
        drv.iteration_end_reason = None
        drv._positions_rows = [{"pnl": 5.0, "quantity": 1}]
        drv._sim_alert_state = {"lifespan_exhausted_agents": ["x"]}
        drv._finalize_iteration_row = AsyncMock()

        mock_summary = AsyncMock(return_value={"stub": True})
        with patch(
            "backend.api.algo.mode_session_summary.compute_session_summary",
            mock_summary,
        ):
            await drv._sd_finalize_aborted_iteration(row_id=1, end_reason="stopped")

        mock_summary.assert_awaited_once()
        _, kwargs = mock_summary.call_args
        assert kwargs["mode"] == "sim"
        assert kwargs["session_started_at"] == BASE_T
        assert kwargs["positions_rows"] == [{"pnl": 5.0, "quantity": 1}]
        assert kwargs["regime"] == "bull"
        assert kwargs["total_fees"] == 0.0
        assert kwargs["extra"] == {"lifespan_exhausted_agents": ["x"]}
        drv._finalize_iteration_row.assert_awaited_once_with(
            1, end_reason="stopped", summary={"stub": True},
        )

    @pytest.mark.asyncio
    async def test_aborted_iteration_degrades_to_error_dict_on_exception(
        self, fresh_sim_driver,
    ):
        drv = fresh_sim_driver
        drv.iteration_started_at = BASE_T
        drv.iteration_regime = "bull"
        drv.iteration_end_reason = None
        drv._positions_rows = []
        drv._sim_alert_state = {}
        drv._finalize_iteration_row = AsyncMock()

        with patch(
            "backend.api.algo.mode_session_summary.compute_session_summary",
            AsyncMock(side_effect=RuntimeError("boom")),
        ):
            await drv._sd_finalize_aborted_iteration(
                row_id=1, end_reason="stopped", crash_msg="scheduler crashed",
            )

        drv._finalize_iteration_row.assert_awaited_once_with(
            1, end_reason="stopped", summary={"error": "scheduler crashed"},
        )


class TestReplayDriverWiring:
    @pytest.mark.asyncio
    async def test_release_computes_summary_and_passes_it_through(
        self, session_factory,
    ):
        """End-to-end: real `AlgoOrder(mode='replay')` rows in the DB,
        real `compute_session_summary()` run, and the resulting summary
        must reach `release_mode_session(summary=...)` — the ModeSession
        persistence wiring point for replay."""
        from backend.api.algo.replay.driver import ReplayDriver

        drv = ReplayDriver()
        drv._session_value = "raw-session-json"
        drv.started_at = BASE_T.isoformat(timespec="seconds")
        drv.tick_index = 99

        orders = [
            _mk_order(symbol="NIFTY24DECFUT", transaction_type="BUY",
                      quantity=50, initial_price=100.0, status="FILLED",
                      mode="replay", created_at=BASE_T + timedelta(minutes=1)),
            _mk_order(symbol="NIFTY24DECFUT", transaction_type="SELL",
                      quantity=50, initial_price=120.0, status="FILLED",
                      mode="replay", created_at=BASE_T + timedelta(minutes=2)),
        ]
        async with session_factory() as s:
            s.add_all(orders)
            await s.commit()

        release_mock = AsyncMock(return_value=True)
        with (
            _patch_async_session(session_factory),
            patch("backend.api.routes.execution.release_mode_session", release_mock),
        ):
            await drv._rd_release_own_session()

        release_mock.assert_awaited_once()
        _, kwargs = release_mock.call_args
        assert kwargs["expected_value"] == "raw-session-json"
        assert kwargs["mode"] == "replay"
        summary = kwargs["summary"]
        assert summary["tick_index"] == 99
        assert summary["total_pnl_remaining"] == pytest.approx(1000.0)
        assert summary["hung_positions"] == 0
        # `_session_value` must be cleared regardless.
        assert drv._session_value is None

    @pytest.mark.asyncio
    async def test_release_is_noop_when_no_session_held(self):
        from backend.api.algo.replay.driver import ReplayDriver

        drv = ReplayDriver()
        assert drv._session_value is None

        with patch(
            "backend.api.routes.execution.release_mode_session", AsyncMock(),
        ) as release_mock:
            await drv._rd_release_own_session()
        release_mock.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_unparseable_started_at_degrades_to_none_without_raising(
        self, session_factory,
    ):
        from backend.api.algo.replay.driver import ReplayDriver

        drv = ReplayDriver()
        drv._session_value = "raw-session-json"
        drv.started_at = "not-a-real-timestamp"

        release_mock = AsyncMock(return_value=True)
        with (
            _patch_async_session(session_factory),
            patch("backend.api.routes.execution.release_mode_session", release_mock),
        ):
            await drv._rd_release_own_session()

        release_mock.assert_awaited_once()
        _, kwargs = release_mock.call_args
        # session_started_at could not be parsed → both DB-backed
        # sub-queries short-circuit to 0/empty, never raising.
        assert kwargs["summary"]["total_pnl_remaining"] == 0.0
        assert kwargs["summary"]["hung_positions"] == 0

    @pytest.mark.asyncio
    async def test_compute_session_summary_exception_still_releases(
        self, session_factory,
    ):
        """A failure inside `compute_session_summary()` must never block
        the release itself — `_rd_release_own_session()` degrades to
        `{"error": ...}` and still calls `release_mode_session()`."""
        from backend.api.algo.replay.driver import ReplayDriver

        drv = ReplayDriver()
        drv._session_value = "raw-session-json"
        drv.started_at = BASE_T.isoformat(timespec="seconds")

        release_mock = AsyncMock(return_value=True)
        with (
            patch(
                "backend.api.algo.mode_session_summary.compute_session_summary",
                AsyncMock(side_effect=RuntimeError("boom")),
            ),
            patch("backend.api.routes.execution.release_mode_session", release_mock),
        ):
            await drv._rd_release_own_session()

        release_mock.assert_awaited_once()
        _, kwargs = release_mock.call_args
        assert kwargs["summary"] == {"error": "boom"}
        assert drv._session_value is None


# ---------------------------------------------------------------------------
# 8. Fee filtering — `filled_only` keeps replay honest about UNFILLED rows.
# ---------------------------------------------------------------------------

class TestSessionFeesFilledOnly:
    @pytest.mark.asyncio
    async def test_unfilled_row_excluded_when_filled_only(self, session_factory):
        orders = [
            _mk_order(symbol="NIFTY24DEC20000CE", transaction_type="SELL",
                      quantity=50, initial_price=150.0, status="FILLED",
                      mode="replay", created_at=BASE_T + timedelta(minutes=1)),
            # Still carries a recorded limit price but never traded —
            # must NOT contribute a fee when filled_only=True.
            _mk_order(symbol="BANKNIFTY24DEC45000PE", transaction_type="SELL",
                      quantity=25, initial_price=80.0, status="UNFILLED",
                      mode="replay", created_at=BASE_T + timedelta(minutes=2)),
        ]
        async with session_factory() as s:
            s.add_all(orders)
            await s.commit()

        from backend.shared.helpers.fees import compute_order_fees
        expected = compute_order_fees({
            "tradingsymbol": "NIFTY24DEC20000CE", "transaction_type": "SELL",
            "quantity": 50, "fill_price": None, "initial_price": 150.0,
        })

        with _patch_async_session(session_factory):
            fees_filtered = await _session_fees(
                mode="replay", session_started_at=BASE_T, filled_only=True,
            )
            fees_unfiltered = await _session_fees(
                mode="replay", session_started_at=BASE_T, filled_only=False,
            )

        assert fees_filtered == pytest.approx(expected)
        # Unfiltered sums BOTH rows — proves filled_only is the thing
        # actually making the difference, not some other skip.
        assert fees_unfiltered > fees_filtered

    @pytest.mark.asyncio
    async def test_sim_fees_unaffected_by_filled_only_default(self, session_factory):
        """Sim's own call path never passes `filled_only` — the default
        `False` means an OPEN/UNFILLED sim row's fee is still counted,
        exactly as the pre-extraction body did (no behaviour change for
        sim)."""
        order = _mk_order(
            symbol="NIFTY24DEC20000CE", transaction_type="SELL", quantity=50,
            fill_price=150.0, status="OPEN", mode="sim",
            created_at=BASE_T + timedelta(minutes=1),
        )
        async with session_factory() as s:
            s.add(order)
            await s.commit()

        with _patch_async_session(session_factory):
            fees = await _session_fees(mode="sim", session_started_at=BASE_T)
        assert fees > 0.0

    @pytest.mark.asyncio
    async def test_end_to_end_replay_summary_excludes_unfilled_fee(
        self, session_factory,
    ):
        orders = [
            _mk_order(symbol="NIFTY24DECFUT", transaction_type="BUY",
                      quantity=50, initial_price=100.0, status="FILLED",
                      mode="replay", created_at=BASE_T + timedelta(minutes=1)),
            _mk_order(symbol="NIFTY24DECFUT", transaction_type="SELL",
                      quantity=50, initial_price=120.0, status="FILLED",
                      mode="replay", created_at=BASE_T + timedelta(minutes=2)),
            _mk_order(symbol="BANKNIFTY24DEC45000PE", transaction_type="SELL",
                      quantity=25, initial_price=80.0, status="UNFILLED",
                      mode="replay", created_at=BASE_T + timedelta(minutes=3)),
        ]
        async with session_factory() as s:
            s.add_all(orders)
            await s.commit()

        with _patch_async_session(session_factory):
            summary = await compute_session_summary(
                mode="replay", session_started_at=BASE_T, positions_rows=None,
            )

        from backend.shared.helpers.fees import compute_order_fees
        # Direct proof: total_fees must equal the FILLED legs' own fee
        # sum exactly, i.e. the UNFILLED leg contributed nothing.
        filled_fee_sum = (
            compute_order_fees({
                "tradingsymbol": "NIFTY24DECFUT", "transaction_type": "BUY",
                "quantity": 50, "fill_price": None, "initial_price": 100.0,
            })
            + compute_order_fees({
                "tradingsymbol": "NIFTY24DECFUT", "transaction_type": "SELL",
                "quantity": 50, "fill_price": None, "initial_price": 120.0,
            })
        )
        assert summary["total_fees"] == round(filled_fee_sum, 2)


# ---------------------------------------------------------------------------
# 9. `_gross_pnl_from_fill_rows` — untested skip branches + fill_price
#    preference.
# ---------------------------------------------------------------------------

class TestGrossPnlFromFillRowsSkipBranches:
    @pytest.mark.asyncio
    async def test_fill_price_preferred_over_initial_price(self, session_factory):
        """Replay's own writer never sets `fill_price` (only
        `initial_price` — see `actions_sim.py:_replay_paper_trade()`),
        but the preference order must still match `compute_order_fees()`'s
        own `_parse_order_fields()` convention for any row that DOES
        carry both (e.g. a future reconcile/backfill write)."""
        orders = [
            _mk_order(symbol="X", transaction_type="BUY", quantity=10,
                      fill_price=100.0, initial_price=999.0, status="FILLED",
                      mode="replay", created_at=BASE_T + timedelta(minutes=1)),
            _mk_order(symbol="X", transaction_type="SELL", quantity=10,
                      fill_price=150.0, initial_price=999.0, status="FILLED",
                      mode="replay", created_at=BASE_T + timedelta(minutes=2)),
        ]
        async with session_factory() as s:
            s.add_all(orders)
            await s.commit()

        with _patch_async_session(session_factory):
            result = await _gross_pnl_from_fill_rows(
                mode="replay", session_started_at=BASE_T,
            )
        # If initial_price (999) were used instead, this would be 0 (both
        # legs at the same price) rather than 10*150 - 10*100 = 500.
        assert result.total_pnl == pytest.approx(500.0)
        assert result.non_flat == 0
        # Sprint 28 — a realized profit (500 > 0) is a win.
        assert result.win_count == 1
        assert result.loss_count == 0
        assert result.scratch_count == 0

    @pytest.mark.asyncio
    async def test_zero_or_negative_qty_skipped(self, session_factory):
        orders = [
            _mk_order(symbol="X", transaction_type="BUY", quantity=0,
                      initial_price=100.0, status="FILLED", mode="replay",
                      created_at=BASE_T + timedelta(minutes=1)),
        ]
        async with session_factory() as s:
            s.add_all(orders)
            await s.commit()

        with _patch_async_session(session_factory):
            result = await _gross_pnl_from_fill_rows(
                mode="replay", session_started_at=BASE_T,
            )
        # Sprint 28 — 5-tuple shape now: (total_pnl, non_flat, win_count,
        # loss_count, scratch_count).
        assert result == (0.0, 0, 0, 0, 0)

    @pytest.mark.asyncio
    async def test_filled_row_with_no_price_skipped(self, session_factory):
        orders = [
            _mk_order(symbol="X", transaction_type="BUY", quantity=10,
                      fill_price=None, initial_price=None, status="FILLED",
                      mode="replay", created_at=BASE_T + timedelta(minutes=1)),
        ]
        async with session_factory() as s:
            s.add_all(orders)
            await s.commit()

        with _patch_async_session(session_factory):
            result = await _gross_pnl_from_fill_rows(
                mode="replay", session_started_at=BASE_T,
            )
        # Sprint 28 — 5-tuple shape now: (total_pnl, non_flat, win_count,
        # loss_count, scratch_count).
        assert result == (0.0, 0, 0, 0, 0)

    @pytest.mark.asyncio
    async def test_zero_or_negative_price_skipped(self, session_factory):
        orders = [
            _mk_order(symbol="X", transaction_type="BUY", quantity=10,
                      initial_price=0.0, status="FILLED", mode="replay",
                      created_at=BASE_T + timedelta(minutes=1)),
        ]
        async with session_factory() as s:
            s.add_all(orders)
            await s.commit()

        with _patch_async_session(session_factory):
            result = await _gross_pnl_from_fill_rows(
                mode="replay", session_started_at=BASE_T,
            )
        # Sprint 28 — 5-tuple shape now: (total_pnl, non_flat, win_count,
        # loss_count, scratch_count).
        assert result == (0.0, 0, 0, 0, 0)

    @pytest.mark.asyncio
    async def test_non_buy_sell_side_skipped(self, session_factory):
        orders = [
            _mk_order(symbol="X", transaction_type="HOLD", quantity=10,
                      initial_price=100.0, status="FILLED", mode="replay",
                      created_at=BASE_T + timedelta(minutes=1)),
        ]
        async with session_factory() as s:
            s.add_all(orders)
            await s.commit()

        with _patch_async_session(session_factory):
            result = await _gross_pnl_from_fill_rows(
                mode="replay", session_started_at=BASE_T,
            )
        # Sprint 28 — 5-tuple shape now: (total_pnl, non_flat, win_count,
        # loss_count, scratch_count).
        assert result == (0.0, 0, 0, 0, 0)

    @pytest.mark.asyncio
    async def test_no_session_started_at_short_circuits(self):
        assert await _gross_pnl_from_fill_rows(
            mode="replay", session_started_at=None,
        ) == (0.0, 0, 0, 0, 0)


# ---------------------------------------------------------------------------
# 10. Query-failure degrades to zero/empty, never raises.
# ---------------------------------------------------------------------------

class TestQueryFailureDegradesGracefully:
    @pytest.mark.asyncio
    async def test_session_fees_query_failure_returns_zero(self):
        with patch(
            "backend.api.database.async_session",
            side_effect=RuntimeError("db down"),
        ):
            fees = await _session_fees(mode="sim", session_started_at=BASE_T)
        assert fees == 0.0

    @pytest.mark.asyncio
    async def test_gross_pnl_from_fill_rows_query_failure_returns_zero(self):
        with patch(
            "backend.api.database.async_session",
            side_effect=RuntimeError("db down"),
        ):
            result = await _gross_pnl_from_fill_rows(
                mode="replay", session_started_at=BASE_T,
            )
        assert result == (0.0, 0, 0, 0, 0)

    @pytest.mark.asyncio
    async def test_compute_session_summary_tolerates_total_query_failure(self):
        with patch(
            "backend.api.database.async_session",
            side_effect=RuntimeError("db down"),
        ):
            summary = await compute_session_summary(
                mode="replay", session_started_at=BASE_T, positions_rows=None,
            )
        assert summary["total_pnl_remaining"] == 0.0
        assert summary["total_fees"] == 0.0
        assert summary["hung_positions"] == 0
        # Sprint 28 — a query failure degrades win/loss/scratch and
        # max_drawdown to their zero defaults too, never raising.
        assert summary["win_count"] == 0
        assert summary["loss_count"] == 0
        assert summary["scratch_count"] == 0
        assert summary["max_drawdown"] == 0.0


# ---------------------------------------------------------------------------
# 11. True end-to-end persistence — real acquire/release round trip.
# ---------------------------------------------------------------------------

async def _seed_free_session_row(factory) -> None:
    """Seed the `settings` row `release_mode_session()`/
    `acquire_mode_session()` CAS against — mirrors `test_mode_session_
    history_sprint22a.py`'s own `_seed_row()` helper."""
    async with factory() as s:
        s.add(Setting(
            category="execution", key=execmod._SESSION_KEY,
            value_type="string", value="", default_value="",
            description="",
        ))
        await s.commit()


class TestReplayEndToEndRealAcquireAndRelease:
    @pytest.mark.asyncio
    async def test_real_round_trip_persists_summary_onto_mode_session_row(
        self, session_factory,
    ):
        """The FULL chain, no seam mocked: `acquire_mode_session()` →
        `ReplayDriver._rd_release_own_session()` (real summary computed
        from real `AlgoOrder` rows) → the REAL `release_mode_session()`
        → `_rms_close_history()` → `_close_mode_session_history()` →
        the `ModeSession` row read back from the DB."""
        from backend.api.algo.replay.driver import ReplayDriver

        await _seed_free_session_row(session_factory)

        with _patch_async_session(session_factory):
            session = await execmod.acquire_mode_session(
                "op", "admin", "replay", params={"symbols": ["NIFTY"]},
            )
        # `_ams_record_history()` embeds `history_id` inside the patched
        # `_raw_value` JSON string, and mirrors it onto the module-level
        # `_CURRENT_HISTORY_ID` accessor — there is no top-level
        # `session["history_id"]` key.
        history_id = execmod.get_current_history_id()
        assert history_id is not None

        drv = ReplayDriver()
        drv._session_value = session["_raw_value"]
        drv.started_at = BASE_T.isoformat(timespec="seconds")
        drv.tick_index = 55

        orders = [
            _mk_order(symbol="NIFTY24DECFUT", transaction_type="BUY",
                      quantity=50, initial_price=100.0, status="FILLED",
                      mode="replay", created_at=BASE_T + timedelta(minutes=1)),
            _mk_order(symbol="NIFTY24DECFUT", transaction_type="SELL",
                      quantity=50, initial_price=120.0, status="FILLED",
                      mode="replay", created_at=BASE_T + timedelta(minutes=2)),
        ]
        async with session_factory() as s:
            s.add_all(orders)
            await s.commit()

        with _patch_async_session(session_factory):
            await drv._rd_release_own_session()

        from sqlalchemy import select
        async with session_factory() as s:
            fetched = (await s.execute(
                select(ModeSession).where(ModeSession.id == history_id)
            )).scalar_one()

        assert fetched.end_reason == "released"
        assert fetched.ended_at is not None
        assert fetched.summary is not None
        assert fetched.summary["tick_index"] == 55
        assert fetched.summary["total_pnl_remaining"] == pytest.approx(1000.0)
        assert fetched.summary["hung_positions"] == 0
        # The driver's own session must be cleared, and the stored
        # `execution.active_session` setting row must now read free.
        assert drv._session_value is None
        async with session_factory() as s:
            row = (await s.execute(
                select(Setting).where(Setting.key == execmod._SESSION_KEY)
            )).scalar_one()
            assert row.value == ""


# ---------------------------------------------------------------------------
# 12. Sim's own `ModeSession.summary` wiring — the single-run end points.
# ---------------------------------------------------------------------------

class TestSimModeSessionSummaryWiring:
    """`SimDriver` gained three new pieces for this sprint:
    `_sd_compute_session_summary()`, `_sd_release_own_session(summary=)`
    and `_sd_release_with_computed_summary()` (the fire-and-forget
    wrapper for the sync `_check_auto_complete()` caller). This class
    proves each of the THREE single-run-ending call sites
    (`_internal_stop()`, `_sd_release_session_on_natural_end()`,
    `_check_auto_complete()`) threads a real, non-`None` summary through
    — the gap flagged in review: before this, `ModeSession.summary` was
    always `NULL` for a sim session, because none of sim's own release
    call sites ever computed one."""

    @pytest.fixture
    def fresh_sim_driver(self):
        from backend.api.algo.sim.driver import SimDriver
        SimDriver._instance = None
        SimDriver._initialized = False
        drv = SimDriver()
        yield drv
        SimDriver._instance = None
        SimDriver._initialized = False

    @pytest.mark.asyncio
    async def test_compute_session_summary_passes_correct_kwargs(
        self, fresh_sim_driver,
    ):
        drv = fresh_sim_driver
        drv.started_at = BASE_T
        drv.tick_index = 12
        drv.iteration_regime = "bear"
        drv._positions_rows = [{"pnl": 1.0, "quantity": 1}]
        drv._sim_alert_state = {"lifespan_exhausted_agents": ["z"]}

        mock_summary = AsyncMock(return_value={"stub": True})
        with patch(
            "backend.api.algo.mode_session_summary.compute_session_summary",
            mock_summary,
        ):
            result = await drv._sd_compute_session_summary()

        assert result == {"stub": True}
        _, kwargs = mock_summary.call_args
        assert kwargs["mode"] == "sim"
        assert kwargs["session_started_at"] == BASE_T
        assert kwargs["tick_index"] == 12
        assert kwargs["positions_rows"] == [{"pnl": 1.0, "quantity": 1}]
        assert kwargs["regime"] == "bear"
        assert kwargs["extra"] == {"lifespan_exhausted_agents": ["z"]}
        # Sim's own call never passes `total_fees` — internal computation
        # via `_session_fees(filled_only=False)` stays byte-identical.
        assert "total_fees" not in kwargs

    @pytest.mark.asyncio
    async def test_compute_session_summary_degrades_to_error_dict(
        self, fresh_sim_driver,
    ):
        drv = fresh_sim_driver
        drv.started_at = BASE_T
        drv._positions_rows = []
        drv._sim_alert_state = {}

        with patch(
            "backend.api.algo.mode_session_summary.compute_session_summary",
            AsyncMock(side_effect=RuntimeError("boom")),
        ):
            result = await drv._sd_compute_session_summary()
        assert result == {"error": "boom"}

    @pytest.mark.asyncio
    async def test_release_own_session_forwards_summary(self, fresh_sim_driver):
        drv = fresh_sim_driver
        drv._session_value = "raw-json"
        release_mock = AsyncMock(return_value=True)
        with patch("backend.api.routes.execution.release_mode_session", release_mock):
            await drv._sd_release_own_session(summary={"x": 1})
        release_mock.assert_awaited_once_with(
            expected_value="raw-json", mode="sim", summary={"x": 1},
        )
        assert drv._session_value is None

    @pytest.mark.asyncio
    async def test_release_own_session_default_summary_is_none(
        self, fresh_sim_driver,
    ):
        """A bare call (no `summary=`) — the `start()` failure path and
        the multi-iteration scheduler's run-level release both call it
        this way — must pass `summary=None` through, never fabricate
        one."""
        drv = fresh_sim_driver
        drv._session_value = "raw-json"
        release_mock = AsyncMock(return_value=True)
        with patch("backend.api.routes.execution.release_mode_session", release_mock):
            await drv._sd_release_own_session()
        release_mock.assert_awaited_once_with(
            expected_value="raw-json", mode="sim", summary=None,
        )

    @pytest.mark.asyncio
    async def test_release_with_computed_summary_computes_then_releases(
        self, fresh_sim_driver,
    ):
        drv = fresh_sim_driver
        drv._sd_compute_session_summary = AsyncMock(return_value={"computed": True})
        drv._sd_release_own_session = AsyncMock()
        await drv._sd_release_with_computed_summary()
        drv._sd_compute_session_summary.assert_awaited_once()
        drv._sd_release_own_session.assert_awaited_once_with(
            summary={"computed": True},
        )

    @pytest.mark.asyncio
    async def test_internal_stop_single_run_threads_real_summary_through(
        self, fresh_sim_driver,
    ):
        """End-to-end at the call-site level: `_internal_stop()`'s own
        single-run release branch (`not self._run_active`) must compute
        a summary via `_sd_compute_session_summary()` and pass it to
        `_sd_release_own_session()` — not a bare call."""
        drv = fresh_sim_driver
        drv.active = True
        drv._run_active = False
        drv.tick_index = 3
        drv.iteration_end_reason = None

        drv._sd_compute_session_summary = AsyncMock(
            return_value={"total_pnl_remaining": 42.0},
        )
        release_mock = AsyncMock()
        drv._sd_release_own_session = release_mock

        await drv._internal_stop()

        drv._sd_compute_session_summary.assert_awaited_once()
        release_mock.assert_awaited_once_with(
            summary={"total_pnl_remaining": 42.0},
        )

    @pytest.mark.asyncio
    async def test_internal_stop_multi_iteration_never_computes_summary(
        self, fresh_sim_driver,
    ):
        """During a multi-iteration run (`self._run_active=True`),
        `_internal_stop()`'s release branch is never reached at all —
        the scheduler owns the session for the whole run — so neither
        `_sd_compute_session_summary()` nor `_sd_release_own_session()`
        is called from here."""
        drv = fresh_sim_driver
        drv.active = True
        drv._run_active = True
        drv.tick_index = 3
        drv.iteration_end_reason = None

        drv._sd_compute_session_summary = AsyncMock()
        drv._sd_release_own_session = AsyncMock()

        await drv._internal_stop()

        drv._sd_compute_session_summary.assert_not_awaited()
        drv._sd_release_own_session.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_check_auto_complete_single_run_schedules_computed_release(
        self, fresh_sim_driver,
    ):
        """`_check_auto_complete()` is sync — it must schedule
        `_sd_release_with_computed_summary()` (the combined compute-then-
        release task), never the bare `_sd_release_own_session()` it used
        before this sprint (which would always persist `summary=None`)."""
        drv = fresh_sim_driver
        drv.active = True
        drv._run_active = False
        drv._session_value = "raw-json"
        drv._positions_rows = []  # nothing left to simulate

        drv._sd_release_with_computed_summary = AsyncMock()

        drv._check_auto_complete()
        # The real call is fire-and-forget via asyncio.create_task —
        # drain pending tasks so the mock's await is observable here.
        # MUST exclude `asyncio.current_task()` (this test's own running
        # task) — `asyncio.all_tasks()` includes it, and gathering a task
        # on itself deadlocks forever (same convention `test_sim_replay_
        # prod_refusal.py`'s own drain loop already uses).
        current = asyncio.current_task()
        pending = [
            t for t in asyncio.all_tasks() if t is not current and not t.done()
        ]
        if pending:
            await asyncio.gather(*pending)

        drv._sd_release_with_computed_summary.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_check_auto_complete_multi_iteration_never_schedules_release(
        self, fresh_sim_driver,
    ):
        drv = fresh_sim_driver
        drv.active = True
        drv._run_active = True
        drv._session_value = "raw-json"
        drv._positions_rows = []

        drv._sd_release_with_computed_summary = AsyncMock()
        drv._sd_release_own_session = AsyncMock()

        drv._check_auto_complete()
        current = asyncio.current_task()
        pending = [
            t for t in asyncio.all_tasks() if t is not current and not t.done()
        ]
        if pending:
            await asyncio.gather(*pending)

        drv._sd_release_with_computed_summary.assert_not_awaited()
        drv._sd_release_own_session.assert_not_awaited()
