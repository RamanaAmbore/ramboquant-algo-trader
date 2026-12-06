"""
Tests for Sprint 28 — win/loss count and max drawdown, extending the
Sprint 27 shared summary function
(`backend.api.algo.mode_session_summary.compute_session_summary()`).

Two new metrics, both fed through the SAME shared function both
`SimDriver` and `ReplayDriver` call — not a second, parallel mechanism:

  1. Win/loss/scratch count — `_gross_pnl_from_fill_rows()` (no longer
     replay-only) is now the ONE shared per-symbol flat-trade classifier
     for BOTH modes. Sim's own `AlgoOrder(mode='sim')` rows were
     confirmed (not assumed) to carry the identical shape this
     classifier already reads — see `mode_session_summary.py`'s own
     Sprint 28 docstring section for the investigation.

  2. Max drawdown — `_compute_max_drawdown()` is the ONE shared drawdown
     computation over a caller-supplied `pnl_history` series. Each
     driver supplies its own, differently-sourced series: `SimDriver.
     _sd_sample_pnl_history()` samples total P&L (incl. unrealized) once
     per tick from the live positions book; `ReplayDriver.
     record_replay_fill()` / `_apply_next_tick()` incrementally track a
     running REALIZED-P&L total (replay has no live positions book) and
     sample it once per tick.

Uses the same real in-memory SQLite `ModeSession`/`AlgoOrder` fixture
convention as `test_mode_session_summary_sprint27.py` (copied, not
imported, to keep this file self-contained per that file's own stated
convention).
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import pytest_asyncio
from sqlalchemy import JSON, Column, DateTime, Integer, MetaData, String, Table, Text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from backend.api.algo.mode_session_summary import (
    FillRowPnlResult,
    _compute_max_drawdown,
    _gross_pnl_from_fill_rows,
    compute_session_summary,
)
from backend.api.models import AlgoOrder, Base, ModeSession


# ---------------------------------------------------------------------------
# Shared in-memory SQLite fixture — real ModeSession/AlgoOrder ORM tables.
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
            tables=[ModeSession.__table__, AlgoOrder.__table__],
        )
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    yield factory
    await engine.dispose()


def _patch_async_session(factory):
    return patch("backend.api.database.async_session", new=factory)


def _mk_order(**kw) -> AlgoOrder:
    defaults = dict(account="A1", exchange="NFO", status="FILLED")
    defaults.update(kw)
    return AlgoOrder(**defaults)


BASE_T = datetime(2026, 1, 1, 10, 0, 0)


# ---------------------------------------------------------------------------
# 1. `_gross_pnl_from_fill_rows()` — win/loss/scratch classification,
#    shared by BOTH modes.
# ---------------------------------------------------------------------------

class TestFillRowWinLossScratchClassification:
    @pytest.mark.asyncio
    async def test_flat_win_loss_and_scratch_in_one_window(self, session_factory):
        """Three flat symbols in the same window: WIN (sell > buy), LOSS
        (sell < buy), SCRATCH (sell == buy exactly) — plus one non-flat
        symbol excluded from all three counts entirely."""
        orders = [
            # WIN: buy 50@100, sell 50@120 → realized +1000.
            _mk_order(symbol="WIN", transaction_type="BUY", quantity=50,
                      initial_price=100.0, mode="sim",
                      created_at=BASE_T + timedelta(minutes=1)),
            _mk_order(symbol="WIN", transaction_type="SELL", quantity=50,
                      initial_price=120.0, mode="sim",
                      created_at=BASE_T + timedelta(minutes=2)),
            # LOSS: buy 50@120, sell 50@100 → realized -1000.
            _mk_order(symbol="LOSS", transaction_type="BUY", quantity=50,
                      initial_price=120.0, mode="sim",
                      created_at=BASE_T + timedelta(minutes=3)),
            _mk_order(symbol="LOSS", transaction_type="SELL", quantity=50,
                      initial_price=100.0, mode="sim",
                      created_at=BASE_T + timedelta(minutes=4)),
            # SCRATCH: buy 10@50, sell 10@50 → realized exactly 0.
            _mk_order(symbol="SCRATCH", transaction_type="BUY", quantity=10,
                      initial_price=50.0, mode="sim",
                      created_at=BASE_T + timedelta(minutes=5)),
            _mk_order(symbol="SCRATCH", transaction_type="SELL", quantity=10,
                      initial_price=50.0, mode="sim",
                      created_at=BASE_T + timedelta(minutes=6)),
            # HUNG: a lone BUY, never closed.
            _mk_order(symbol="HUNG", transaction_type="BUY", quantity=5,
                      initial_price=10.0, mode="sim",
                      created_at=BASE_T + timedelta(minutes=7)),
        ]
        async with session_factory() as s:
            s.add_all(orders)
            await s.commit()

        with _patch_async_session(session_factory):
            result = await _gross_pnl_from_fill_rows(
                mode="sim", session_started_at=BASE_T,
            )

        assert isinstance(result, FillRowPnlResult)
        assert result.win_count == 1
        assert result.loss_count == 1
        assert result.scratch_count == 1
        assert result.non_flat == 1
        # Only WIN (+1000) and LOSS (-1000) contribute; SCRATCH
        # contributes exactly 0; HUNG is excluded entirely.
        assert result.total_pnl == pytest.approx(0.0)

    @pytest.mark.asyncio
    async def test_classification_identical_regardless_of_mode(self, session_factory):
        """The SAME classifier, SAME outcome, for mode='sim' and
        mode='replay' — proves this is genuinely one shared mechanism,
        not two independently-behaving code paths that happen to share
        a name."""
        def _mk_pair(mode: str, sym: str):
            return [
                _mk_order(symbol=sym, transaction_type="BUY", quantity=20,
                          initial_price=10.0, mode=mode,
                          created_at=BASE_T + timedelta(minutes=1)),
                _mk_order(symbol=sym, transaction_type="SELL", quantity=20,
                          initial_price=15.0, mode=mode,
                          created_at=BASE_T + timedelta(minutes=2)),
            ]

        async with session_factory() as s:
            s.add_all(_mk_pair("sim", "NIFTY24DECFUT"))
            s.add_all(_mk_pair("replay", "NIFTY24DECFUT"))
            await s.commit()

        with _patch_async_session(session_factory):
            sim_result = await _gross_pnl_from_fill_rows(
                mode="sim", session_started_at=BASE_T,
            )
            replay_result = await _gross_pnl_from_fill_rows(
                mode="replay", session_started_at=BASE_T,
            )

        assert sim_result == replay_result
        assert sim_result.win_count == 1
        assert sim_result.total_pnl == pytest.approx(100.0)

    @pytest.mark.asyncio
    async def test_scratch_counts_as_neither_win_nor_loss(self, session_factory):
        orders = [
            _mk_order(symbol="X", transaction_type="BUY", quantity=10,
                      initial_price=50.0, mode="replay",
                      created_at=BASE_T + timedelta(minutes=1)),
            _mk_order(symbol="X", transaction_type="SELL", quantity=10,
                      initial_price=50.0, mode="replay",
                      created_at=BASE_T + timedelta(minutes=2)),
        ]
        async with session_factory() as s:
            s.add_all(orders)
            await s.commit()

        with _patch_async_session(session_factory):
            result = await _gross_pnl_from_fill_rows(
                mode="replay", session_started_at=BASE_T,
            )
        assert result.total_pnl == pytest.approx(0.0)
        assert result.win_count == 0
        assert result.loss_count == 0
        assert result.scratch_count == 1

    @pytest.mark.asyncio
    async def test_no_session_started_at_returns_zero_named_tuple(self):
        result = await _gross_pnl_from_fill_rows(
            mode="sim", session_started_at=None,
        )
        assert result == (0.0, 0, 0, 0, 0)
        assert result.win_count == 0 and result.loss_count == 0
        assert result.scratch_count == 0

    @pytest.mark.asyncio
    async def test_query_failure_degrades_to_zero_named_tuple(self):
        with patch(
            "backend.api.database.async_session",
            side_effect=RuntimeError("db down"),
        ):
            result = await _gross_pnl_from_fill_rows(
                mode="sim", session_started_at=BASE_T,
            )
        assert result == (0.0, 0, 0, 0, 0)


# ---------------------------------------------------------------------------
# 2. `_compute_max_drawdown()` — the shared drawdown math.
# ---------------------------------------------------------------------------

class TestComputeMaxDrawdown:
    def test_hand_verified_sequence(self):
        """[0, 100, 50, 150, 30, 200] — by hand:
          peak=0   → v=0   decline=0    max_dd=0
          peak=100 → v=100 decline=0    max_dd=0
          peak=100 → v=50  decline=50   max_dd=50
          peak=150 → v=150 decline=0    max_dd=50
          peak=150 → v=30  decline=120  max_dd=120
          peak=200 → v=200 decline=0    max_dd=120
        Final expected max drawdown = 120."""
        series = [0, 100, 50, 150, 30, 200]
        assert _compute_max_drawdown(series) == pytest.approx(120.0)

    def test_monotonic_increasing_is_zero(self):
        assert _compute_max_drawdown([10, 20, 30, 40, 50]) == 0.0

    def test_monotonic_decreasing_is_the_full_range(self):
        # peak stays at the first value (100) throughout; max decline is
        # at the very end: 100 - 10 = 90.
        assert _compute_max_drawdown([100, 80, 50, 10]) == pytest.approx(90.0)

    def test_none_is_zero(self):
        assert _compute_max_drawdown(None) == 0.0

    def test_empty_list_is_zero(self):
        assert _compute_max_drawdown([]) == 0.0

    def test_single_point_is_zero(self):
        assert _compute_max_drawdown([42.0]) == 0.0

    def test_tuple_shaped_samples_use_the_value_half_only(self):
        """Real driver shape: `(tick_index, value)` pairs — the index
        half must never be read as a value."""
        series = [(0, 0), (1, 100), (2, 50), (3, 150), (4, 30), (5, 200)]
        assert _compute_max_drawdown(series) == pytest.approx(120.0)

    def test_mixed_valid_and_unparseable_entries_skips_the_bad_ones(self):
        series = [0, "not-a-number", 100, None, 50]
        # Valid subsequence is [0, 100, 50] → decline 100-50=50.
        assert _compute_max_drawdown(series) == pytest.approx(50.0)

    def test_all_unparseable_entries_is_zero(self):
        assert _compute_max_drawdown(["a", "b", None]) == 0.0

    def test_flat_series_is_zero(self):
        assert _compute_max_drawdown([5.0, 5.0, 5.0]) == 0.0

    def test_negative_values_supported(self):
        # peak starts at -10; drops to -50 → decline 40; then recovers
        # to -5 (new peak); no further decline.
        series = [-10, -50, -5]
        assert _compute_max_drawdown(series) == pytest.approx(40.0)


# ---------------------------------------------------------------------------
# 3. `compute_session_summary()` — win/loss/scratch + max_drawdown wiring,
#    for BOTH the sim-style (positions_rows provided) and replay-style
#    (positions_rows=None) call shapes.
# ---------------------------------------------------------------------------

class TestComputeSessionSummaryWinLossAndDrawdownWiring:
    @pytest.mark.asyncio
    async def test_sim_style_call_gets_win_loss_from_fill_rows_and_drawdown(
        self, session_factory,
    ):
        """Sim-style call (`positions_rows` provided): `total_pnl_
        remaining`/`hung_positions` still come from the live positions
        book (unchanged Sprint 27 behaviour), but `win_count`/
        `loss_count`/`scratch_count` now come from the fill-row
        classifier, scoped to mode='sim'."""
        positions_rows = [{"tradingsymbol": "OPEN", "pnl": 42.0, "quantity": 5}]
        orders = [
            _mk_order(symbol="WIN", transaction_type="BUY", quantity=10,
                      initial_price=10.0, mode="sim",
                      created_at=BASE_T + timedelta(minutes=1)),
            _mk_order(symbol="WIN", transaction_type="SELL", quantity=10,
                      initial_price=20.0, mode="sim",
                      created_at=BASE_T + timedelta(minutes=2)),
        ]
        async with session_factory() as s:
            s.add_all(orders)
            await s.commit()

        with _patch_async_session(session_factory):
            summary = await compute_session_summary(
                mode="sim", session_started_at=BASE_T, tick_index=5,
                positions_rows=positions_rows, regime="bull",
                pnl_history=[0, 50, 20, 80],
            )

        # Unchanged sim-path source for total P&L / hung.
        assert summary["total_pnl_remaining"] == pytest.approx(42.0)
        assert summary["hung_positions"] == 1
        # New Sprint 28 fields.
        assert summary["win_count"] == 1
        assert summary["loss_count"] == 0
        assert summary["scratch_count"] == 0
        # peak 0→50 (decline 0), 50→20 (decline 30), 20→80 (new peak,
        # decline 0) → max drawdown 30.
        assert summary["max_drawdown"] == pytest.approx(30.0)

    @pytest.mark.asyncio
    async def test_replay_style_call_gets_win_loss_and_total_from_same_source(
        self, session_factory,
    ):
        orders = [
            _mk_order(symbol="LOSS", transaction_type="BUY", quantity=10,
                      initial_price=20.0, mode="replay",
                      created_at=BASE_T + timedelta(minutes=1)),
            _mk_order(symbol="LOSS", transaction_type="SELL", quantity=10,
                      initial_price=10.0, mode="replay",
                      created_at=BASE_T + timedelta(minutes=2)),
        ]
        async with session_factory() as s:
            s.add_all(orders)
            await s.commit()

        with _patch_async_session(session_factory):
            summary = await compute_session_summary(
                mode="replay", session_started_at=BASE_T, tick_index=9,
                positions_rows=None,
                pnl_history=[(0, 0.0), (1, -50.0), (2, -100.0)],
            )

        assert summary["total_pnl_remaining"] == pytest.approx(-100.0)
        assert summary["hung_positions"] == 0
        assert summary["win_count"] == 0
        assert summary["loss_count"] == 1
        assert summary["scratch_count"] == 0
        assert summary["max_drawdown"] == pytest.approx(100.0)

    @pytest.mark.asyncio
    async def test_no_pnl_history_passed_defaults_max_drawdown_to_zero(
        self, session_factory,
    ):
        with _patch_async_session(session_factory):
            summary = await compute_session_summary(
                mode="sim", session_started_at=BASE_T, positions_rows=[],
            )
        assert summary["max_drawdown"] == 0.0
        assert "max_drawdown" in summary  # never a missing key

    @pytest.mark.asyncio
    async def test_empty_pnl_history_also_defaults_to_zero(self, session_factory):
        with _patch_async_session(session_factory):
            summary = await compute_session_summary(
                mode="sim", session_started_at=BASE_T, positions_rows=[],
                pnl_history=[],
            )
        assert summary["max_drawdown"] == 0.0


# ---------------------------------------------------------------------------
# 4. `SimDriver._sd_sample_pnl_history()` — per-tick sampling.
# ---------------------------------------------------------------------------

class TestSimDriverPnlHistorySampling:
    @pytest.fixture
    def fresh_sim_driver(self):
        from backend.api.algo.sim.driver import SimDriver
        SimDriver._instance = None
        SimDriver._initialized = False
        drv = SimDriver()
        yield drv
        SimDriver._instance = None
        SimDriver._initialized = False

    def test_fresh_driver_has_empty_pnl_history(self, fresh_sim_driver):
        assert fresh_sim_driver._pnl_history == []

    def test_single_sample_appends_tick_index_and_total_pnl(self, fresh_sim_driver):
        drv = fresh_sim_driver
        drv.tick_index = 3
        drv._positions_rows = [
            {"pnl": 10.0, "quantity": 1}, {"pnl": -4.0, "quantity": 0},
        ]
        drv._sd_sample_pnl_history()
        assert drv._pnl_history == [(3, pytest.approx(6.0))]

    def test_multi_tick_run_produces_correct_series_and_drawdown(
        self, fresh_sim_driver,
    ):
        """Scripted multi-tick run: mutate `_positions_rows` and
        `tick_index` across several ticks (mirroring what
        `_apply_next_tick()` does on each real tick after `self._paper.
        step()`), sampling after each mutation. The resulting series
        must feed `compute_session_summary()`'s `max_drawdown` with the
        exact hand-verified value."""
        drv = fresh_sim_driver
        # Total P&L sequence across 6 ticks: 0, 100, 50, 150, 30, 200 —
        # the SAME hand-verified sequence as
        # TestComputeMaxDrawdown.test_hand_verified_sequence (expected
        # max drawdown 120).
        pnl_sequence = [0.0, 100.0, 50.0, 150.0, 30.0, 200.0]
        for i, pnl in enumerate(pnl_sequence):
            drv.tick_index = i
            drv._positions_rows = [{"pnl": pnl, "quantity": 1}]
            drv._sd_sample_pnl_history()

        assert [v for _, v in drv._pnl_history] == pytest.approx(pnl_sequence)
        assert [idx for idx, _ in drv._pnl_history] == list(range(6))

        from backend.api.algo.mode_session_summary import _compute_max_drawdown
        assert _compute_max_drawdown(drv._pnl_history) == pytest.approx(120.0)

    def test_sample_failure_never_raises(self, fresh_sim_driver):
        """A malformed `_positions_rows` entry must degrade to a skipped
        sample, never crash the tick loop."""
        drv = fresh_sim_driver
        drv.tick_index = 1
        drv._positions_rows = None  # not even a list
        drv._sd_sample_pnl_history()  # must not raise
        assert drv._pnl_history == []

    def test_apply_next_tick_samples_after_paper_step(self, fresh_sim_driver):
        """`_apply_next_tick()` must call `_sd_sample_pnl_history()` on
        every real tick, AFTER `self._paper.step()` (so a fill from this
        tick is reflected in the sample)."""
        drv = fresh_sim_driver
        drv.scenario = {"ticks": [{"moves": []}]}
        drv.tick_index = 0
        drv.positions_every_n_ticks = 1
        drv._positions_rows = [{"pnl": 77.0, "quantity": 2}]
        drv._paper = MagicMock()
        drv._check_auto_complete = MagicMock()

        call_order: list[str] = []
        drv._paper.step = MagicMock(side_effect=lambda: call_order.append("step"))
        real_sample = drv._sd_sample_pnl_history

        def _tracked_sample():
            call_order.append("sample")
            real_sample()

        drv._sd_sample_pnl_history = _tracked_sample

        drv._apply_next_tick()

        assert call_order == ["step", "sample"]
        assert drv._pnl_history == [(1, pytest.approx(77.0))]

    @pytest.mark.asyncio
    async def test_compute_session_summary_receives_the_sampled_series(
        self, fresh_sim_driver,
    ):
        """End-to-end: `_sd_compute_session_summary()` must pass the
        REAL `self._pnl_history` through to `compute_session_summary()`
        as `pnl_history=`, not a stub or omitted kwarg."""
        drv = fresh_sim_driver
        drv.started_at = BASE_T
        drv.tick_index = 2
        drv._positions_rows = []
        drv._sim_alert_state = {}
        drv._pnl_history = [(0, 10.0), (1, -5.0), (2, 20.0)]

        mock_summary = AsyncMock(return_value={"stub": True})
        with patch(
            "backend.api.algo.mode_session_summary.compute_session_summary",
            mock_summary,
        ):
            await drv._sd_compute_session_summary()

        _, kwargs = mock_summary.call_args
        assert kwargs["pnl_history"] == [(0, 10.0), (1, -5.0), (2, 20.0)]

    @pytest.mark.asyncio
    async def test_aborted_iteration_also_passes_pnl_history(self, fresh_sim_driver):
        """The aborted-iteration call site
        (`_sd_finalize_aborted_iteration()`) must also thread
        `pnl_history=self._pnl_history` through."""
        drv = fresh_sim_driver
        drv.iteration_started_at = BASE_T
        drv.iteration_regime = "bull"
        drv.iteration_end_reason = None
        drv.tick_index = 4
        drv._positions_rows = []
        drv._sim_alert_state = {}
        drv._pnl_history = [(0, 1.0), (1, 2.0)]
        drv._finalize_iteration_row = AsyncMock()

        mock_summary = AsyncMock(return_value={"stub": True})
        with patch(
            "backend.api.algo.mode_session_summary.compute_session_summary",
            mock_summary,
        ):
            await drv._sd_finalize_aborted_iteration(row_id=1, end_reason="stopped")

        _, kwargs = mock_summary.call_args
        assert kwargs["pnl_history"] == [(0, 1.0), (1, 2.0)]

    def test_start_resets_pnl_history(self, fresh_sim_driver):
        """`_start_resolve_run_params()` must clear `_pnl_history` on
        every new run/iteration, same reset cadence as `tick_index`."""
        drv = fresh_sim_driver
        drv._pnl_history = [(0, 1.0), (1, 2.0)]
        drv._start_resolve_run_params(
            scen={}, rate_ms=2000, positions_every_n_ticks=None,
            spread_pct=None, market_state_override=None,
            chase_max_attempts=None, only_agent_ids=None,
            inputs=None, accounts=None,
        )
        assert drv._pnl_history == []


# ---------------------------------------------------------------------------
# 5. `ReplayDriver.record_replay_fill()` — incremental realized-P&L
#    tracking.
# ---------------------------------------------------------------------------

class TestReplayDriverRecordFill:
    @pytest.fixture
    def replay_driver(self):
        from backend.api.algo.replay.driver import ReplayDriver
        return ReplayDriver()

    def test_fresh_driver_has_empty_tracking_state(self, replay_driver):
        assert replay_driver._replay_symbol_buckets == {}
        assert replay_driver._replay_cumulative_pnl == 0.0
        assert replay_driver._replay_pnl_history == []

    def test_single_closed_cycle_folds_into_cumulative_pnl(self, replay_driver):
        drv = replay_driver
        drv.record_replay_fill(symbol="X", side="BUY", qty=50, price=100.0)
        # Still open — not yet folded into cumulative_pnl.
        assert drv._replay_cumulative_pnl == 0.0
        drv.record_replay_fill(symbol="X", side="SELL", qty=50, price=120.0)
        assert drv._replay_cumulative_pnl == pytest.approx(1000.0)
        # Bucket reset after the flat-trigger.
        assert drv._replay_symbol_buckets["X"] == {
            "buy_qty": 0.0, "sell_qty": 0.0, "buy_value": 0.0, "sell_value": 0.0,
        }

    def test_multiple_open_close_cycles_on_same_symbol_each_contribute(
        self, replay_driver,
    ):
        """A re-open/close cycle for the SAME symbol must start its own
        fresh cost basis — not silently reuse a prior, already-closed
        cycle's buy/sell totals."""
        drv = replay_driver
        # Cycle 1: buy 10@100, sell 10@110 → +100.
        drv.record_replay_fill(symbol="X", side="BUY", qty=10, price=100.0)
        drv.record_replay_fill(symbol="X", side="SELL", qty=10, price=110.0)
        assert drv._replay_cumulative_pnl == pytest.approx(100.0)
        # Cycle 2 (re-open then close): buy 10@50, sell 10@40 → -100.
        drv.record_replay_fill(symbol="X", side="BUY", qty=10, price=50.0)
        drv.record_replay_fill(symbol="X", side="SELL", qty=10, price=40.0)
        assert drv._replay_cumulative_pnl == pytest.approx(0.0)

    def test_partial_fills_accumulate_before_flattening(self, replay_driver):
        drv = replay_driver
        drv.record_replay_fill(symbol="X", side="BUY", qty=20, price=100.0)
        drv.record_replay_fill(symbol="X", side="BUY", qty=30, price=100.0)
        drv.record_replay_fill(symbol="X", side="SELL", qty=50, price=110.0)
        # buy 50@100=5000, sell 50@110=5500 → +500.
        assert drv._replay_cumulative_pnl == pytest.approx(500.0)

    def test_different_symbols_tracked_independently(self, replay_driver):
        drv = replay_driver
        drv.record_replay_fill(symbol="A", side="BUY", qty=10, price=10.0)
        drv.record_replay_fill(symbol="B", side="SELL", qty=5, price=20.0)
        # Neither symbol is flat yet.
        assert drv._replay_cumulative_pnl == 0.0
        assert set(drv._replay_symbol_buckets.keys()) == {"A", "B"}

    def test_malformed_inputs_are_skipped_silently(self, replay_driver):
        drv = replay_driver
        drv.record_replay_fill(symbol="X", side="BUY", qty=0, price=100.0)
        drv.record_replay_fill(symbol="X", side="BUY", qty=10, price=0.0)
        drv.record_replay_fill(symbol="X", side="HOLD", qty=10, price=100.0)
        drv.record_replay_fill(symbol="X", side="BUY", qty="nan-ish", price=100.0)
        assert drv._replay_symbol_buckets == {}
        assert drv._replay_cumulative_pnl == 0.0


# ---------------------------------------------------------------------------
# 6. `ReplayDriver._apply_next_tick()` — per-tick sampling + end-to-end
#    `_rd_release_own_session()` wiring.
# ---------------------------------------------------------------------------

class TestReplayDriverPnlHistorySampling:
    @pytest.fixture
    def replay_driver(self):
        from backend.api.algo.replay.driver import ReplayDriver
        drv = ReplayDriver()
        # Minimal state for `_apply_next_tick()` to run without a real
        # `start()` — same minimal-mocking precedent `test_sim_block_
        # default_and_stop_finalize.py` uses for SimDriver's own
        # `_apply_next_tick()`/`_run_loop()`.
        drv._candles = {
            "X": [
                {"date": "2026-01-01 09:15:00", "close": 100.0, "open": 100.0},
                {"date": "2026-01-01 09:16:00", "close": 101.0, "open": 100.0},
                {"date": "2026-01-01 09:17:00", "close": 102.0, "open": 101.0},
            ],
        }
        drv._candle_idx = {"X": 0}
        drv._paper = None
        drv._quote_source = None
        drv._run_agent_cycle = MagicMock()
        return drv

    def test_multi_tick_run_samples_once_per_tick(self, replay_driver):
        drv = replay_driver
        # Simulate a fill landing between tick 0 and tick 1.
        drv._apply_next_tick()
        drv.tick_index += 1
        drv.record_replay_fill(symbol="X", side="BUY", qty=10, price=100.0)
        drv.record_replay_fill(symbol="X", side="SELL", qty=10, price=150.0)
        drv._apply_next_tick()
        drv.tick_index += 1
        drv._apply_next_tick()
        drv.tick_index += 1

        assert len(drv._replay_pnl_history) == 3
        values = [v for _, v in drv._replay_pnl_history]
        # First tick's sample predates the fill (0.0); the next two
        # reflect the +500 realized gain already folded in.
        assert values == [0.0, 500.0, 500.0]

    def test_apply_next_tick_returns_early_without_sampling_when_no_candles(
        self, replay_driver,
    ):
        drv = replay_driver
        drv._candle_idx = {"X": 99}  # already past the end — no candle
        drv._apply_next_tick()
        assert drv._replay_pnl_history == []

    @pytest.mark.asyncio
    async def test_rd_release_own_session_forwards_replay_pnl_history(
        self, session_factory,
    ):
        """End-to-end: `_rd_release_own_session()` must pass the REAL
        `self._replay_pnl_history` through to `compute_session_summary()`
        as `pnl_history=`."""
        from backend.api.algo.replay.driver import ReplayDriver

        drv = ReplayDriver()
        drv._session_value = "raw-session-json"
        drv.started_at = BASE_T.isoformat(timespec="seconds")
        drv.tick_index = 3
        drv._replay_pnl_history = [(0, 0.0), (1, 500.0), (2, 200.0)]

        release_mock = AsyncMock(return_value=True)
        with (
            _patch_async_session(session_factory),
            patch("backend.api.routes.execution.release_mode_session", release_mock),
        ):
            await drv._rd_release_own_session()

        release_mock.assert_awaited_once()
        _, kwargs = release_mock.call_args
        summary = kwargs["summary"]
        # peak 0→0 (decline 0), 0→500 (new peak), 500→200 (decline 300).
        assert summary["max_drawdown"] == pytest.approx(300.0)

    def test_start_resets_replay_pnl_tracking_state(self):
        """`start()`'s own reset block must clear the Sprint 28 tracking
        state on every new run, same cadence as `_results`/`_candles`."""
        import inspect
        from backend.api.algo.replay.driver import ReplayDriver
        src = inspect.getsource(ReplayDriver.start)
        results_idx = src.index("self._results = []")
        buckets_idx = src.index("self._replay_symbol_buckets = {}")
        cum_idx = src.index("self._replay_cumulative_pnl = 0.0")
        hist_idx = src.index("self._replay_pnl_history = []")
        assert results_idx < buckets_idx < cum_idx < hist_idx


# ---------------------------------------------------------------------------
# 7. `actions_sim._replay_paper_trade()` — notifies the driver ONLY on a
#    genuine FILLED fill.
# ---------------------------------------------------------------------------

class TestReplayPaperTradeNotifiesDriverOnFillOnly:
    @pytest.mark.asyncio
    async def test_filled_order_calls_record_replay_fill(self, session_factory):
        from backend.api.algo.actions_sim import _replay_paper_trade

        agent = MagicMock(slug="test-agent", id=1)
        fake_driver = MagicMock()

        with (
            _patch_async_session(session_factory),
            patch(
                "backend.api.algo.replay.driver.get_replay_driver",
                return_value=fake_driver,
            ),
            patch(
                "backend.api.algo.actions_sim._replay_quote_for",
                return_value=(99.0, 101.0),
            ),
            # `fake_driver` is a bare MagicMock, and MagicMock's own
            # numeric dunder defaults (`__float__` → 1.0) mean
            # `_replay_candle_volume_for()`'s reach into `fake_driver.
            # _quote_source._current_candles...` resolves to a usable
            # (if meaningless) numeric volume rather than cleanly
            # degrading to `None` — irrelevant to what THIS test
            # exercises, so pinned deterministically rather than left to
            # accidentally pass/fail on mock internals.
            patch(
                "backend.api.algo.actions_sim._replay_volume_check",
                return_value=(True, ""),
            ),
        ):
            await _replay_paper_trade(
                agent, "place_order",
                {"account": "REPLAY", "symbol": "X", "side": "BUY",
                 "quantity": 10, "exchange": "NFO"},
                {},
            )

        fake_driver.record_replay_fill.assert_called_once()
        _, kwargs = fake_driver.record_replay_fill.call_args
        assert kwargs["symbol"] == "X"
        assert kwargs["side"] == "BUY"
        assert kwargs["qty"] == 10
        assert kwargs["price"] == pytest.approx(101.0)  # BUY fills at ask

    @pytest.mark.asyncio
    async def test_unfilled_order_never_calls_record_replay_fill(
        self, session_factory,
    ):
        from backend.api.algo.actions_sim import _replay_paper_trade

        agent = MagicMock(slug="test-agent", id=1)
        fake_driver = MagicMock()

        with (
            _patch_async_session(session_factory),
            patch(
                "backend.api.algo.replay.driver.get_replay_driver",
                return_value=fake_driver,
            ),
            # Quote crossed the wrong way for a limit order → UNFILLED.
            patch(
                "backend.api.algo.actions_sim._replay_quote_for",
                return_value=(99.0, 101.0),
            ),
            patch(
                "backend.api.algo.actions_sim._replay_volume_check",
                return_value=(True, ""),
            ),
        ):
            await _replay_paper_trade(
                agent, "place_order",
                {"account": "REPLAY", "symbol": "X", "side": "BUY",
                 "quantity": 10, "exchange": "NFO", "price": 50.0},
                {},
            )

        fake_driver.record_replay_fill.assert_not_called()

    @pytest.mark.asyncio
    async def test_rejected_order_never_calls_record_replay_fill(
        self, session_factory,
    ):
        from backend.api.algo.actions_sim import _replay_paper_trade

        agent = MagicMock(slug="test-agent", id=1)
        fake_driver = MagicMock()

        with (
            _patch_async_session(session_factory),
            patch(
                "backend.api.algo.replay.driver.get_replay_driver",
                return_value=fake_driver,
            ),
            # Force the volume-sanity check to reject the order.
            patch(
                "backend.api.algo.actions_sim._replay_volume_check",
                return_value=(False, "too large"),
            ),
        ):
            await _replay_paper_trade(
                agent, "place_order",
                {"account": "REPLAY", "symbol": "X", "side": "BUY",
                 "quantity": 10, "exchange": "NFO"},
                {},
            )

        fake_driver.record_replay_fill.assert_not_called()

    @pytest.mark.asyncio
    async def test_db_write_failure_never_calls_record_replay_fill(
        self, session_factory,
    ):
        """If the `AlgoOrder` write itself fails, the driver must never
        be notified of a fill that was never actually persisted."""
        from backend.api.algo.actions_sim import _replay_paper_trade

        agent = MagicMock(slug="test-agent", id=1)
        fake_driver = MagicMock()

        with (
            patch(
                "backend.api.database.async_session",
                side_effect=RuntimeError("db down"),
            ),
            patch(
                "backend.api.algo.replay.driver.get_replay_driver",
                return_value=fake_driver,
            ),
            patch(
                "backend.api.algo.actions_sim._replay_quote_for",
                return_value=(99.0, 101.0),
            ),
            patch(
                "backend.api.algo.actions_sim._replay_volume_check",
                return_value=(True, ""),
            ),
        ):
            await _replay_paper_trade(
                agent, "place_order",
                {"account": "REPLAY", "symbol": "X", "side": "BUY",
                 "quantity": 10, "exchange": "NFO"},
                {},
            )

        fake_driver.record_replay_fill.assert_not_called()

    @pytest.mark.asyncio
    async def test_tracking_failure_never_blocks_the_committed_write(
        self, session_factory,
    ):
        """A `record_replay_fill()` exception must never propagate — the
        AlgoOrder row already committed successfully."""
        from backend.api.algo.actions_sim import _replay_paper_trade
        from sqlalchemy import select

        agent = MagicMock(slug="test-agent", id=1)
        fake_driver = MagicMock()
        fake_driver.record_replay_fill.side_effect = RuntimeError("tracker exploded")

        with (
            _patch_async_session(session_factory),
            patch(
                "backend.api.algo.replay.driver.get_replay_driver",
                return_value=fake_driver,
            ),
            patch(
                "backend.api.algo.actions_sim._replay_quote_for",
                return_value=(99.0, 101.0),
            ),
            patch(
                "backend.api.algo.actions_sim._replay_volume_check",
                return_value=(True, ""),
            ),
        ):
            await _replay_paper_trade(
                agent, "place_order",
                {"account": "REPLAY", "symbol": "X", "side": "BUY",
                 "quantity": 10, "exchange": "NFO"},
                {},
            )

        async with session_factory() as s:
            rows = (await s.execute(select(AlgoOrder))).scalars().all()
        assert len(rows) == 1
        assert rows[0].status == "FILLED"
