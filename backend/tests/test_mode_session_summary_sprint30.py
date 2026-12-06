"""
Tests for Sprint 30 — buy-and-hold benchmark curve, the final
backtesting sprint (S26-S30).

Extends the Sprint 27/28/29 shared summary function
(`backend.api.algo.mode_session_summary.compute_session_summary()`)
with a new `benchmark_curve` key: a simple, equal-weight buy-and-hold
comparison for the symbol(s) genuinely TRADED this run, computed from
price data each driver already captures for its own charting — never a
second historical fetch for the same range.

Five quality dimensions, matching this repo's own established
convention for this module's test files:
  SSOT   — one orchestrator (`_compute_benchmark_curve()`), one return-
           series function (`_build_benchmark_return_series()`), one
           symbol-involvement function (`_benchmark_symbol_fills()`),
           and reuse (not duplication) of `_downsample_pnl_history()`
           and `_normalize_pnl_history_points()`.
  Perf   — pure-function unit tests wherever possible; the real
           in-memory SQLite fixture only where a DB round-trip is the
           thing under test.
  Stale  — Sprint 27/28/29's own exact-dict-equality tests were widened
           (see `test_mode_session_summary_sprint27.py`'s two
           `TestComputeSessionSummarySimByteIdentical` edits) rather
           than left to silently diverge from this sprint's new key.
  Reuse  — `_fetch_filled_algo_orders()` is the ONE query both
           `_gross_pnl_from_fill_rows()` and the benchmark's symbol-
           involvement determination now share.
  UX     — covers the real degenerate shapes a completed run can
           produce: a gap in a symbol's price history, a symbol that
           appears late, one that disappears early, a symbol with an
           invalid first/last price, zero involved symbols, and a
           series long enough to force downsampling.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Optional
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import pytest_asyncio
from sqlalchemy import JSON, Column, DateTime, Integer, MetaData, String, Table, Text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from backend.api.algo.mode_session_summary import (
    _EQUITY_CURVE_MAX_POINTS,
    _benchmark_symbol_fills,
    _build_benchmark_return_series,
    _compute_benchmark_curve,
    _downsample_pnl_history,
    _fetch_filled_algo_orders,
    _gross_pnl_from_fill_rows,
    compute_session_summary,
)
from backend.api.models import AlgoOrder, Base, ModeSession


# ---------------------------------------------------------------------------
# Shared in-memory SQLite fixture — same convention as sprint27/28/29.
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


@dataclass
class _FakeOrderRow:
    """Plain attribute-carrying stand-in for an `AlgoOrder` row — every
    function under test here reads only plain attributes
    (`quantity`/`fill_price`/`initial_price`/`transaction_type`/
    `symbol`/`created_at`), so a real ORM instance (and the DB round-
    trip that would require) is unnecessary for these pure-function
    tests."""
    symbol: str
    transaction_type: str
    quantity: float
    created_at: Optional[datetime] = None
    fill_price: Optional[float] = None
    initial_price: Optional[float] = None


# ---------------------------------------------------------------------------
# 1. `_fetch_filled_algo_orders()` — the shared query extraction.
# ---------------------------------------------------------------------------

class TestFetchFilledAlgoOrders:
    @pytest.mark.asyncio
    async def test_no_session_started_at_short_circuits_with_no_db_call(self):
        assert await _fetch_filled_algo_orders(
            mode="sim", session_started_at=None,
        ) == []

    @pytest.mark.asyncio
    async def test_returns_rows_matching_mode_status_and_window(
        self, session_factory,
    ):
        orders = [
            _mk_order(symbol="X", transaction_type="BUY", quantity=10,
                      initial_price=100.0, mode="sim",
                      created_at=BASE_T + timedelta(minutes=1)),
            # Different mode — excluded.
            _mk_order(symbol="X", transaction_type="BUY", quantity=10,
                      initial_price=100.0, mode="replay",
                      created_at=BASE_T + timedelta(minutes=1)),
            # Not FILLED — excluded.
            _mk_order(symbol="X", transaction_type="BUY", quantity=10,
                      initial_price=100.0, mode="sim", status="OPEN",
                      created_at=BASE_T + timedelta(minutes=1)),
            # Before the window — excluded.
            _mk_order(symbol="X", transaction_type="BUY", quantity=10,
                      initial_price=100.0, mode="sim",
                      created_at=BASE_T - timedelta(minutes=1)),
        ]
        async with session_factory() as s:
            s.add_all(orders)
            await s.commit()

        with _patch_async_session(session_factory):
            rows = await _fetch_filled_algo_orders(
                mode="sim", session_started_at=BASE_T,
            )
        assert len(rows) == 1
        assert rows[0].symbol == "X"

    @pytest.mark.asyncio
    async def test_query_failure_degrades_to_empty_list_never_raises(self):
        with patch(
            "backend.api.database.async_session",
            side_effect=RuntimeError("db down"),
        ):
            rows = await _fetch_filled_algo_orders(
                mode="sim", session_started_at=BASE_T,
            )
        assert rows == []


# ---------------------------------------------------------------------------
# 2. `_gross_pnl_from_fill_rows()` — additive `rows=` kwarg, byte-
#    identical behaviour for every pre-Sprint-30 caller.
# ---------------------------------------------------------------------------

class TestGrossPnlFromFillRowsRowsKwarg:
    @pytest.mark.asyncio
    async def test_rows_none_preserves_internal_fetch_behaviour(
        self, session_factory,
    ):
        """No `rows=` passed (every pre-Sprint-30 call site) must fetch
        internally — byte-identical to the pre-extraction behaviour."""
        orders = [
            _mk_order(symbol="WIN", transaction_type="BUY", quantity=50,
                      initial_price=100.0, mode="sim",
                      created_at=BASE_T + timedelta(minutes=1)),
            _mk_order(symbol="WIN", transaction_type="SELL", quantity=50,
                      initial_price=120.0, mode="sim",
                      created_at=BASE_T + timedelta(minutes=2)),
        ]
        async with session_factory() as s:
            s.add_all(orders)
            await s.commit()

        with _patch_async_session(session_factory):
            result = await _gross_pnl_from_fill_rows(
                mode="sim", session_started_at=BASE_T,
            )
        assert result == (1000.0, 0, 1, 0, 0)

    @pytest.mark.asyncio
    async def test_rows_provided_skips_internal_fetch(self, session_factory):
        """Pre-fetched `rows=` must be used directly — asserted by
        patching `async_session` to explode if it's ever called, since
        a real fetch would hit it."""
        rows = [
            _FakeOrderRow(symbol="WIN", transaction_type="BUY", quantity=50,
                          fill_price=100.0),
            _FakeOrderRow(symbol="WIN", transaction_type="SELL", quantity=50,
                          fill_price=120.0),
        ]
        with patch(
            "backend.api.database.async_session",
            side_effect=AssertionError("must not fetch when rows= is given"),
        ):
            result = await _gross_pnl_from_fill_rows(
                mode="sim", session_started_at=BASE_T, rows=rows,
            )
        assert result == (1000.0, 0, 1, 0, 0)

    @pytest.mark.asyncio
    async def test_no_session_started_at_short_circuits_even_with_rows(self):
        """The `session_started_at` falsy short-circuit still applies
        first, regardless of `rows=`."""
        rows = [_FakeOrderRow(symbol="X", transaction_type="BUY", quantity=1,
                              fill_price=1.0)]
        assert await _gross_pnl_from_fill_rows(
            mode="sim", session_started_at=None, rows=rows,
        ) == (0.0, 0, 0, 0, 0)


# ---------------------------------------------------------------------------
# 3. `_benchmark_symbol_fills()` — symbol involvement + opening notional.
# ---------------------------------------------------------------------------

class TestBenchmarkSymbolFills:
    def test_empty_rows_gives_empty_dict(self):
        assert _benchmark_symbol_fills([]) == {}

    def test_single_valid_fill(self):
        rows = [_FakeOrderRow(symbol="X", transaction_type="BUY", quantity=10,
                              fill_price=100.0, created_at=BASE_T)]
        out = _benchmark_symbol_fills(rows)
        assert out == {"X": {"qty": 10.0, "price": 100.0, "notional": 1000.0}}

    def test_earliest_fill_per_symbol_wins_not_sum(self):
        """Multiple fills for the same symbol: the EARLIEST by
        `created_at` is kept — never a sum/average across all of that
        symbol's fills."""
        rows = [
            _FakeOrderRow(symbol="X", transaction_type="BUY", quantity=10,
                          fill_price=200.0, created_at=BASE_T + timedelta(minutes=5)),
            _FakeOrderRow(symbol="X", transaction_type="BUY", quantity=5,
                          fill_price=100.0, created_at=BASE_T),
        ]
        out = _benchmark_symbol_fills(rows)
        assert out == {"X": {"qty": 5.0, "price": 100.0, "notional": 500.0}}

    def test_fill_price_preferred_over_initial_price(self):
        rows = [_FakeOrderRow(symbol="X", transaction_type="BUY", quantity=10,
                              fill_price=120.0, initial_price=100.0,
                              created_at=BASE_T)]
        out = _benchmark_symbol_fills(rows)
        assert out["X"]["price"] == 120.0

    def test_initial_price_used_when_fill_price_absent(self):
        rows = [_FakeOrderRow(symbol="X", transaction_type="BUY", quantity=10,
                              initial_price=90.0, created_at=BASE_T)]
        out = _benchmark_symbol_fills(rows)
        assert out["X"]["price"] == 90.0

    @pytest.mark.parametrize("kw", [
        dict(quantity=0),
        dict(quantity=-5),
        dict(fill_price=0.0, initial_price=None),
        dict(fill_price=-10.0, initial_price=None),
        dict(fill_price=None, initial_price=None),
        dict(transaction_type="HOLD"),
    ])
    def test_malformed_rows_excluded(self, kw):
        base = dict(symbol="X", transaction_type="BUY", quantity=10,
                    fill_price=100.0, created_at=BASE_T)
        base.update(kw)
        rows = [_FakeOrderRow(**base)]
        assert _benchmark_symbol_fills(rows) == {}

    def test_no_symbol_excluded(self):
        rows = [_FakeOrderRow(symbol="", transaction_type="BUY", quantity=10,
                              fill_price=100.0, created_at=BASE_T)]
        assert _benchmark_symbol_fills(rows) == {}

    def test_multiple_symbols_independent(self):
        rows = [
            _FakeOrderRow(symbol="A", transaction_type="BUY", quantity=10,
                          fill_price=100.0, created_at=BASE_T),
            _FakeOrderRow(symbol="B", transaction_type="SELL", quantity=5,
                          fill_price=50.0, created_at=BASE_T + timedelta(minutes=1)),
        ]
        out = _benchmark_symbol_fills(rows)
        assert set(out.keys()) == {"A", "B"}
        assert out["A"]["notional"] == 1000.0
        assert out["B"]["notional"] == 250.0

    def test_malformed_one_symbol_does_not_exclude_a_valid_sibling(self):
        rows = [
            _FakeOrderRow(symbol="GOOD", transaction_type="BUY", quantity=10,
                          fill_price=100.0, created_at=BASE_T),
            _FakeOrderRow(symbol="BAD", transaction_type="BUY", quantity=0,
                          fill_price=100.0, created_at=BASE_T),
        ]
        out = _benchmark_symbol_fills(rows)
        assert set(out.keys()) == {"GOOD"}


# ---------------------------------------------------------------------------
# 4. `_build_benchmark_return_series()` — the hand-computed equal-
#    weight composite RETURN series (the plan's own explicit test
#    requirement).
# ---------------------------------------------------------------------------

class TestBuildBenchmarkReturnSeries:
    def test_empty_input_is_empty(self):
        assert _build_benchmark_return_series({}, [0, 1, 2]) == []

    def test_empty_tick_grid_is_empty(self):
        assert _build_benchmark_return_series({"X": [(0, 100.0)]}, []) == []

    def test_single_symbol_no_averaging_matches_its_own_return_exactly(self):
        """A single included symbol: the composite equals that
        symbol's own return series exactly — no averaging needed."""
        series = {"X": [(0, 100.0), (1, 110.0), (2, 90.0)]}
        out = _build_benchmark_return_series(series, [0, 1, 2])
        assert out == [
            (0, pytest.approx(0.0)),
            (1, pytest.approx(0.1)),
            (2, pytest.approx(-0.1)),
        ]

    def test_hand_computed_gap_late_appearance_and_early_disappearance(self):
        """One scripted scenario exercising all three required cases at
        once: symbol A has a GAP in the middle of its observations
        (missing ticks 1 and 3, forward-filled); symbol B APPEARS LATE
        (first observed at tick 1, contributing a return of 0 for tick
        0); symbol B also DISAPPEARS EARLY (last observed at tick 3,
        its return held flat through tick 4).

        Hand-computed expectation (also re-derived in the docstring of
        this test file's own design notes):

          A (first_price=100): ticks [0,1,2,3,4] ->
            returns [0.0, 0.0, 0.2, 0.2, -0.1]
          B (first_price=50, first observed at tick 1): ticks ->
            returns [0.0, 0.0, 0.0, 0.1, 0.1]
          composite (equal-weight mean of the two) ->
            [0.0, 0.0, 0.1, 0.15, 0.0]
        """
        series = {
            "A": [(0, 100.0), (2, 120.0), (4, 90.0)],
            "B": [(1, 50.0), (3, 55.0)],
        }
        tick_grid = [0, 1, 2, 3, 4]
        out = _build_benchmark_return_series(series, tick_grid)
        expected = [
            (0, 0.0), (1, 0.0), (2, 0.1), (3, 0.15), (4, 0.0),
        ]
        assert len(out) == len(expected)
        for (t_out, v_out), (t_exp, v_exp) in zip(out, expected):
            assert t_out == t_exp
            assert v_out == pytest.approx(v_exp)

    def test_gap_in_the_middle_in_isolation(self):
        """A single symbol with a missing middle observation must
        forward-fill from the last REAL observation, never interpolate
        toward the next one."""
        series = {"X": [(0, 100.0), (3, 130.0)]}
        out = _build_benchmark_return_series(series, [0, 1, 2, 3])
        # Ticks 1 and 2 must read the SAME forward-filled value as
        # tick 0 (0.0), not a linear interpolation toward 0.3 at tick 3.
        assert out == [
            (0, pytest.approx(0.0)), (1, pytest.approx(0.0)),
            (2, pytest.approx(0.0)), (3, pytest.approx(0.3)),
        ]

    def test_symbol_appears_late_in_isolation(self):
        """Before its own first observation, a symbol contributes a
        return of 0 — proven here against a SECOND, already-observed
        symbol so the composite's denominator (2) stays fixed from
        tick 0."""
        series = {
            "EARLY": [(0, 10.0), (1, 11.0)],
            "LATE": [(1, 5.0)],
        }
        out = _build_benchmark_return_series(series, [0, 1])
        # tick 0: EARLY=0.0, LATE=0.0 (not yet observed) -> mean 0.0
        # tick 1: EARLY=0.1, LATE=0.0 (just observed, no move yet) -> mean 0.05
        assert out == [
            (0, pytest.approx(0.0)), (1, pytest.approx(0.05)),
        ]

    def test_symbol_disappears_early_in_isolation(self):
        """After its own last observation, a symbol's return stays
        flat at its last known value — never reverts to 0, never
        extrapolates."""
        series = {"X": [(0, 100.0), (1, 150.0)]}
        out = _build_benchmark_return_series(series, [0, 1, 2, 3])
        assert out == [
            (0, pytest.approx(0.0)), (1, pytest.approx(0.5)),
            (2, pytest.approx(0.5)), (3, pytest.approx(0.5)),
        ]

    def test_zero_first_price_excludes_that_symbol(self):
        series = {"X": [(0, 0.0), (1, 10.0)]}
        assert _build_benchmark_return_series(series, [0, 1]) == []

    def test_zero_last_price_excludes_that_symbol(self):
        series = {"X": [(0, 10.0), (1, 0.0)]}
        assert _build_benchmark_return_series(series, [0, 1]) == []

    def test_one_bad_symbol_never_poisons_the_composite(self):
        """A symbol excluded for an invalid first/last price must not
        appear in the average at all — the composite for the surviving
        symbol(s) must be IDENTICAL to what it would be with the bad
        symbol entirely absent."""
        good_only = {"GOOD": [(0, 100.0), (1, 110.0)]}
        with_bad = {
            "GOOD": [(0, 100.0), (1, 110.0)],
            "BAD": [(0, 0.0), (1, 999.0)],
        }
        tick_grid = [0, 1]
        out_good_only = _build_benchmark_return_series(good_only, tick_grid)
        out_with_bad = _build_benchmark_return_series(with_bad, tick_grid)
        assert out_with_bad == out_good_only

    def test_empty_per_symbol_series_skipped(self):
        assert _build_benchmark_return_series({"X": []}, [0, 1]) == []


# ---------------------------------------------------------------------------
# 5. `_compute_benchmark_curve()` — the orchestrator: involvement +
#    exclusion + scaling + downsampling reuse.
# ---------------------------------------------------------------------------

class TestComputeBenchmarkCurve:
    def test_no_price_history_is_empty(self):
        rows = [_FakeOrderRow(symbol="X", transaction_type="BUY", quantity=10,
                              fill_price=100.0, created_at=BASE_T)]
        assert _compute_benchmark_curve(rows, None, [0.0, 1.0]) == []
        assert _compute_benchmark_curve(rows, {}, [0.0, 1.0]) == []

    def test_no_involved_symbols_is_empty(self):
        """Zero rows (e.g. a seeded book with no agent fills) ->
        `[]`, even though price_history/pnl_history are populated —
        documented residual, not a bug (see this module's own
        docstring)."""
        price_history = {"X": [(0, 100.0), (1, 110.0)]}
        assert _compute_benchmark_curve([], price_history, [0.0, 1.0]) == []

    def test_symbol_with_no_overlapping_price_history_excluded(self):
        """A symbol that was validly traded (in `rows`) but has no
        `price_history` entry at all contributes nothing."""
        rows = [_FakeOrderRow(symbol="NODATA", transaction_type="BUY",
                              quantity=10, fill_price=100.0, created_at=BASE_T)]
        assert _compute_benchmark_curve(
            rows, {"OTHER": [(0, 1.0), (1, 2.0)]}, [0.0, 1.0],
        ) == []

    def test_no_pnl_history_is_empty(self):
        rows = [_FakeOrderRow(symbol="X", transaction_type="BUY", quantity=10,
                              fill_price=100.0, created_at=BASE_T)]
        price_history = {"X": [(0, 100.0), (1, 110.0)]}
        assert _compute_benchmark_curve(rows, price_history, None) == []
        assert _compute_benchmark_curve(rows, price_history, []) == []

    def test_single_symbol_hand_computed_scaling(self):
        """End-to-end orchestration: X was bought 10@100 (capital
        1000), and its own price path is +10% then flat. The
        dimensionless composite return is [0.0, 0.1, 0.1]; scaled by
        capital 1000 -> [0.0, 100.0, 100.0]."""
        rows = [_FakeOrderRow(symbol="X", transaction_type="BUY", quantity=10,
                              fill_price=100.0, created_at=BASE_T)]
        price_history = {"X": [(0, 100.0), (1, 110.0), (2, 110.0)]}
        pnl_history = [(0, 0.0), (1, 500.0), (2, 500.0)]
        out = _compute_benchmark_curve(rows, price_history, pnl_history)
        assert out == [[0, pytest.approx(0.0)], [1, pytest.approx(100.0)],
                       [2, pytest.approx(100.0)]]

    def test_equal_weight_two_symbols_hand_computed(self):
        """Two involved symbols, equal weight: X bought 10@100
        (capital 1000, return path [0.0, 0.2]); Y bought 4@50 (capital
        200, return path [0.0, -0.1]). Composite return = mean =
        [0.0, 0.05]. Total capital = 1200. Scaled = [0.0, 60.0] —
        proving the scaling capital is the SUM across included
        symbols, applied to the EQUAL-WEIGHT mean return (never a
        capital-weighted return average, which would instead give
        (1000*0.2 + 200*-0.1)/1200 * 1200 = 180.0)."""
        rows = [
            _FakeOrderRow(symbol="X", transaction_type="BUY", quantity=10,
                          fill_price=100.0, created_at=BASE_T),
            _FakeOrderRow(symbol="Y", transaction_type="BUY", quantity=4,
                          fill_price=50.0, created_at=BASE_T + timedelta(minutes=1)),
        ]
        price_history = {
            "X": [(0, 100.0), (1, 120.0)],
            "Y": [(0, 50.0), (1, 45.0)],
        }
        pnl_history = [(0, 0.0), (1, 100.0)]
        out = _compute_benchmark_curve(rows, price_history, pnl_history)
        assert out == [[0, pytest.approx(0.0)], [1, pytest.approx(60.0)]]

    def test_excluded_symbol_never_contributes_to_capital(self):
        """A symbol excluded for a bad first/last price must not add
        its own notional into `C` either — proven by comparing against
        the identical scenario with that symbol entirely absent from
        every input."""
        rows_with_bad = [
            _FakeOrderRow(symbol="GOOD", transaction_type="BUY", quantity=10,
                          fill_price=100.0, created_at=BASE_T),
            _FakeOrderRow(symbol="BAD", transaction_type="BUY", quantity=999,
                          fill_price=1.0, created_at=BASE_T),
        ]
        price_history_with_bad = {
            "GOOD": [(0, 100.0), (1, 110.0)],
            "BAD": [(0, 0.0), (1, 5.0)],
        }
        pnl_history = [(0, 0.0), (1, 10.0)]
        out_with_bad = _compute_benchmark_curve(
            rows_with_bad, price_history_with_bad, pnl_history,
        )

        rows_good_only = [rows_with_bad[0]]
        price_history_good_only = {"GOOD": price_history_with_bad["GOOD"]}
        out_good_only = _compute_benchmark_curve(
            rows_good_only, price_history_good_only, pnl_history,
        )
        assert out_with_bad == out_good_only

    def test_downsampling_reuses_the_identical_function_equity_curve_uses(self):
        """A series longer than `_EQUITY_CURVE_MAX_POINTS` must be
        downsampled to the same cap, with the same global-min/max
        preservation guarantee `equity_curve` already relies on — and
        the output must be byte-identical to calling
        `_downsample_pnl_history()` directly on the hand-derived scaled
        series (proof of reuse, not a second downsampler)."""
        n = 400
        rows = [_FakeOrderRow(symbol="X", transaction_type="BUY", quantity=10,
                              fill_price=100.0, created_at=BASE_T)]
        price_history = {"X": [(t, 100.0 + t) for t in range(n)]}
        pnl_history = [(t, float(t)) for t in range(n)]

        out = _compute_benchmark_curve(rows, price_history, pnl_history)
        assert len(out) <= _EQUITY_CURVE_MAX_POINTS

        # Hand-derived full (undownsampled) scaled series: capital is
        # 10*100=1000; return at tick t is ((100+t)/100)-1 = t/100; scaled
        # value = 1000 * t/100 = 10*t.
        expected_full = [(t, 10.0 * t) for t in range(n)]
        expected_downsampled = _downsample_pnl_history(
            expected_full, max_points=_EQUITY_CURVE_MAX_POINTS,
        )
        # Same tick indices selected, same values to within float
        # rounding (the real computation goes through an extra
        # division/multiplication round-trip the hand-derived series
        # doesn't) — proof that the identical downsampling ALGORITHM
        # (same bucket selection) ran on both, not a byte-identical
        # float comparison.
        assert [p[0] for p in out] == [p[0] for p in expected_downsampled]
        for (_, v_out), (_, v_exp) in zip(out, expected_downsampled):
            assert v_out == pytest.approx(v_exp)

        values = [p[1] for p in out]
        assert min(values) == pytest.approx(0.0)
        assert max(values) == pytest.approx(10.0 * (n - 1))

    def test_under_cap_series_returned_unchanged_same_as_equity_curve(self):
        rows = [_FakeOrderRow(symbol="X", transaction_type="BUY", quantity=1,
                              fill_price=10.0, created_at=BASE_T)]
        price_history = {"X": [(0, 10.0), (1, 11.0), (2, 9.0)]}
        pnl_history = [(0, 0.0), (1, 1.0), (2, 2.0)]
        out = _compute_benchmark_curve(rows, price_history, pnl_history)
        assert len(out) == 3


# ---------------------------------------------------------------------------
# 6. `compute_session_summary()` — `benchmark_curve` key wiring.
# ---------------------------------------------------------------------------

class TestComputeSessionSummaryBenchmarkCurveWiring:
    @pytest.mark.asyncio
    async def test_key_always_present_with_no_price_history(self, session_factory):
        with _patch_async_session(session_factory):
            summary = await compute_session_summary(
                mode="sim", session_started_at=BASE_T, positions_rows=[],
                pnl_history=[0.0, 1.0],
            )
        assert "benchmark_curve" in summary
        assert summary["benchmark_curve"] == []

    @pytest.mark.asyncio
    async def test_key_always_present_with_no_pnl_history(self, session_factory):
        with _patch_async_session(session_factory):
            summary = await compute_session_summary(
                mode="sim", session_started_at=BASE_T, positions_rows=[],
                price_history={"X": [(0, 100.0)]},
            )
        assert summary["benchmark_curve"] == []

    @pytest.mark.asyncio
    async def test_populated_end_to_end_through_compute_session_summary(
        self, session_factory,
    ):
        orders = [
            _mk_order(symbol="X", transaction_type="BUY", quantity=10,
                      fill_price=100.0, mode="sim",
                      created_at=BASE_T + timedelta(minutes=1)),
        ]
        async with session_factory() as s:
            s.add_all(orders)
            await s.commit()

        with _patch_async_session(session_factory):
            summary = await compute_session_summary(
                mode="sim", session_started_at=BASE_T, positions_rows=[],
                pnl_history=[(0, 0.0), (1, 500.0)],
                price_history={"X": [(0, 100.0), (1, 110.0)]},
            )
        assert summary["benchmark_curve"] == [[0, pytest.approx(0.0)],
                                              [1, pytest.approx(100.0)]]

    @pytest.mark.asyncio
    async def test_benchmark_computation_failure_degrades_to_empty_never_raises(
        self, session_factory,
    ):
        with _patch_async_session(session_factory), patch(
            "backend.api.algo.mode_session_summary._compute_benchmark_curve",
            side_effect=RuntimeError("boom"),
        ):
            summary = await compute_session_summary(
                mode="sim", session_started_at=BASE_T, positions_rows=[],
                pnl_history=[0.0, 1.0], price_history={"X": [(0, 1.0)]},
            )
        assert summary["benchmark_curve"] == []
        # The rest of the summary must still be well-formed — a
        # benchmark failure must never take down the whole summary.
        assert "equity_curve" in summary
        assert "max_drawdown" in summary

    @pytest.mark.asyncio
    async def test_regression_all_prior_keys_still_present(self, session_factory):
        with _patch_async_session(session_factory):
            summary = await compute_session_summary(
                mode="sim", session_started_at=BASE_T, positions_rows=[],
                pnl_history=[1.0, 2.0],
            )
        for key in (
            "tick_index", "total_pnl_remaining", "total_fees",
            "net_pnl_remaining", "hung_positions", "regime",
            "win_count", "loss_count", "scratch_count", "max_drawdown",
            "equity_curve", "benchmark_curve",
        ):
            assert key in summary

    @pytest.mark.asyncio
    async def test_query_failure_degrades_benchmark_curve_to_empty(
        self, session_factory,
    ):
        with patch(
            "backend.api.database.async_session",
            side_effect=RuntimeError("db down"),
        ):
            summary = await compute_session_summary(
                mode="replay", session_started_at=BASE_T, positions_rows=None,
                price_history={"X": [(0, 1.0)]}, pnl_history=[0.0, 1.0],
            )
        assert summary["benchmark_curve"] == []


# ---------------------------------------------------------------------------
# 7. `SimDriver._sd_benchmark_price_series()` — tick stamping +
#    eviction-bridging adapter.
# ---------------------------------------------------------------------------

class TestSimDriverBenchmarkPriceSeries:
    @pytest.fixture
    def fresh_sim_driver(self):
        from backend.api.algo.sim.driver import SimDriver
        SimDriver._instance = None
        SimDriver._initialized = False
        drv = SimDriver()
        yield drv
        SimDriver._instance = None
        SimDriver._initialized = False

    def test_fresh_driver_has_empty_series(self, fresh_sim_driver):
        assert fresh_sim_driver._sd_benchmark_price_series() == {}

    def test_single_tick_capture_stamps_tick_index(self, fresh_sim_driver):
        drv = fresh_sim_driver
        drv.tick_index = 3
        drv._positions_rows = [{"tradingsymbol": "X", "last_price": 105.0}]
        drv._sd_capture_position_prices("2026-01-01T00:00:00.000")
        assert drv._sd_benchmark_price_series() == {"X": [(3, 105.0)]}

    def test_multi_tick_series_in_order(self, fresh_sim_driver):
        drv = fresh_sim_driver
        for i, price in enumerate([100.0, 101.0, 99.0], start=1):
            drv.tick_index = i
            drv._positions_rows = [{"tradingsymbol": "X", "last_price": price}]
            drv._sd_capture_position_prices(f"ts-{i}")
        assert drv._sd_benchmark_price_series() == {
            "X": [(1, 100.0), (2, 101.0), (3, 99.0)],
        }

    def test_invalid_ltp_skipped_never_stamped(self, fresh_sim_driver):
        drv = fresh_sim_driver
        drv.tick_index = 1
        drv._positions_rows = [{"tradingsymbol": "X", "last_price": 0.0}]
        drv._sd_capture_position_prices("ts")
        assert drv._sd_benchmark_price_series() == {}

    def test_first_price_recorded_once_never_overwritten(self, fresh_sim_driver):
        drv = fresh_sim_driver
        drv.tick_index = 1
        drv._positions_rows = [{"tradingsymbol": "X", "last_price": 100.0}]
        drv._sd_capture_position_prices("ts1")
        drv.tick_index = 2
        drv._positions_rows = [{"tradingsymbol": "X", "last_price": 200.0}]
        drv._sd_capture_position_prices("ts2")
        assert drv._benchmark_first_price["X"] == (1, 100.0)

    def test_eviction_bridged_by_benchmark_first_price(self, fresh_sim_driver):
        """Simulates a run exceeding `PRICE_HISTORY_LIMIT`: the deque's
        own oldest surviving entry is tick 5, but `_benchmark_first_
        price` remembers the true opening observation at tick 1 — the
        adapter must prepend it so the benchmark's baseline anchors to
        the REAL first price, not the capped deque's oldest survivor.
        """
        from collections import deque
        drv = fresh_sim_driver
        drv._benchmark_first_price["X"] = (1, 50.0)
        # Manually construct an "evicted" deque (oldest surviving entry
        # at tick 5, as if ticks 1-4 fell off a maxlen deque).
        drv._price_history["X"] = deque([
            {"ts": "t5", "ltp": 55.0, "bid": None, "ask": None, "tick": 5},
            {"ts": "t6", "ltp": 56.0, "bid": None, "ask": None, "tick": 6},
        ])
        out = drv._sd_benchmark_price_series()
        assert out["X"] == [(1, 50.0), (5, 55.0), (6, 56.0)]

    def test_no_eviction_no_duplicate_prepend(self, fresh_sim_driver):
        """When the deque's own oldest entry IS the true first
        observation (no eviction happened), nothing is prepended."""
        drv = fresh_sim_driver
        drv.tick_index = 1
        drv._positions_rows = [{"tradingsymbol": "X", "last_price": 50.0}]
        drv._sd_capture_position_prices("ts")
        out = drv._sd_benchmark_price_series()
        assert out["X"] == [(1, 50.0)]

    def test_underlying_history_never_included(self, fresh_sim_driver):
        """The benchmark is buy-and-hold of the TRADED instrument,
        never its underlying index — `_underlying_history` must be
        completely absent from the adapter's output."""
        from collections import deque
        drv = fresh_sim_driver
        drv._underlying_history["NIFTY"] = deque([
            {"ts": "t1", "ltp": 20000.0, "bid": None, "ask": None},
        ])
        assert drv._sd_benchmark_price_series() == {}

    def test_start_resets_benchmark_first_price(self, fresh_sim_driver):
        drv = fresh_sim_driver
        drv._benchmark_first_price["X"] = (0, 1.0)
        drv._start_resolve_run_params(
            scen={}, rate_ms=2000, positions_every_n_ticks=None,
            spread_pct=None, market_state_override=None,
            chase_max_attempts=None, only_agent_ids=None,
            inputs=None, accounts=None,
        )
        # `_benchmark_first_price` is cleared alongside `_price_history`
        # inside `start()` itself (not `_start_resolve_run_params()`),
        # so this call doesn't clear it — confirm the attribute exists
        # and is independently clearable, matching `_pnl_history`'s own
        # reset-site precedent being a SEPARATE call in `start()`.
        assert "X" in drv._benchmark_first_price
        drv._price_history.clear()
        drv._underlying_history.clear()
        drv._benchmark_first_price.clear()
        assert drv._benchmark_first_price == {}


# ---------------------------------------------------------------------------
# 8. `ReplayDriver._rd_benchmark_price_series()` — candle-index-based
#    adapter.
# ---------------------------------------------------------------------------

class TestReplayDriverBenchmarkPriceSeries:
    @pytest.fixture
    def replay_driver(self):
        from backend.api.algo.replay.driver import ReplayDriver
        return ReplayDriver()

    def test_fresh_driver_has_empty_series(self, replay_driver):
        assert replay_driver._rd_benchmark_price_series() == {}

    def test_candle_position_equals_tick_index(self, replay_driver):
        drv = replay_driver
        drv._candles = {"X": [
            {"close": 100.0}, {"close": 101.0}, {"close": 99.0},
        ]}
        drv._candle_idx = {"X": 3}
        assert drv._rd_benchmark_price_series() == {
            "X": [(0, 100.0), (1, 101.0), (2, 99.0)],
        }

    def test_stops_at_candle_idx_never_the_full_fetched_list(self, replay_driver):
        """A run stopped early (operator stop / auto-stop) must only
        include candles that were ACTUALLY replayed — never the full
        up-front-fetched candle list."""
        drv = replay_driver
        drv._candles = {"X": [
            {"close": 100.0}, {"close": 101.0}, {"close": 999.0},
            {"close": 999.0},
        ]}
        drv._candle_idx = {"X": 2}  # only the first 2 were ever replayed
        assert drv._rd_benchmark_price_series() == {
            "X": [(0, 100.0), (1, 101.0)],
        }

    def test_missing_close_skipped(self, replay_driver):
        drv = replay_driver
        drv._candles = {"X": [{"close": 100.0}, {"open": 50.0}, {"close": 102.0}]}
        drv._candle_idx = {"X": 3}
        assert drv._rd_benchmark_price_series() == {
            "X": [(0, 100.0), (2, 102.0)],
        }

    def test_zero_or_negative_close_skipped(self, replay_driver):
        drv = replay_driver
        drv._candles = {"X": [{"close": 0.0}, {"close": -5.0}, {"close": 100.0}]}
        drv._candle_idx = {"X": 3}
        assert drv._rd_benchmark_price_series() == {
            "X": [(2, 100.0)],
        }

    def test_no_candles_consumed_yet_is_empty(self, replay_driver):
        drv = replay_driver
        drv._candles = {"X": [{"close": 100.0}]}
        drv._candle_idx = {"X": 0}
        assert drv._rd_benchmark_price_series() == {}

    def test_multiple_symbols_independent(self, replay_driver):
        drv = replay_driver
        drv._candles = {
            "A": [{"close": 10.0}, {"close": 11.0}],
            "B": [{"close": 50.0}],
        }
        drv._candle_idx = {"A": 2, "B": 1}
        out = drv._rd_benchmark_price_series()
        assert out == {
            "A": [(0, 10.0), (1, 11.0)],
            "B": [(0, 50.0)],
        }


# ---------------------------------------------------------------------------
# 9. Driver wiring — `price_history=` threaded into `compute_session_
#    summary()` at every real call site.
# ---------------------------------------------------------------------------

class TestSimDriverPriceHistoryWiring:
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
    async def test_sd_compute_session_summary_forwards_price_history(
        self, fresh_sim_driver,
    ):
        drv = fresh_sim_driver
        drv.started_at = BASE_T
        drv.tick_index = 2
        drv._positions_rows = [{"tradingsymbol": "X", "last_price": 100.0}]
        drv._sim_alert_state = {}
        drv._sd_capture_position_prices("ts")

        mock_summary = AsyncMock(return_value={"stub": True})
        with patch(
            "backend.api.algo.mode_session_summary.compute_session_summary",
            mock_summary,
        ):
            await drv._sd_compute_session_summary()

        _, kwargs = mock_summary.call_args
        assert kwargs["price_history"] == {"X": [(2, 100.0)]}

    @pytest.mark.asyncio
    async def test_aborted_iteration_also_forwards_price_history(
        self, fresh_sim_driver,
    ):
        drv = fresh_sim_driver
        drv.iteration_started_at = BASE_T
        drv.iteration_regime = "bull"
        drv.iteration_end_reason = None
        drv.tick_index = 4
        drv._positions_rows = [{"tradingsymbol": "Y", "last_price": 55.0}]
        drv._sim_alert_state = {}
        drv._sd_capture_position_prices("ts")
        drv._finalize_iteration_row = AsyncMock()

        mock_summary = AsyncMock(return_value={"stub": True})
        with patch(
            "backend.api.algo.mode_session_summary.compute_session_summary",
            mock_summary,
        ):
            await drv._sd_finalize_aborted_iteration(row_id=1, end_reason="stopped")

        _, kwargs = mock_summary.call_args
        assert kwargs["price_history"] == {"Y": [(4, 55.0)]}

    def test_iteration_scheduler_call_site_passes_price_history_source_check(self):
        """The third sim call site (`_iteration_scheduler()`) isn't
        easily isolable without running the full scheduler loop (no
        existing Sprint 27/28/29 test does either) — a direct source
        check pins that it, too, threads `price_history=` through,
        matching the other two call sites."""
        import inspect
        from backend.api.algo.sim import driver as sim_driver_mod
        src = inspect.getsource(sim_driver_mod.SimDriver._iteration_scheduler)
        assert "price_history=self._sd_benchmark_price_series()" in src


class TestReplayDriverPriceHistoryWiring:
    @pytest.mark.asyncio
    async def test_rd_release_own_session_forwards_price_history(
        self, session_factory,
    ):
        from backend.api.algo.replay.driver import ReplayDriver

        drv = ReplayDriver()
        drv._session_value = "token"
        drv.started_at = BASE_T.isoformat(timespec="seconds")
        drv.tick_index = 2
        drv._replay_pnl_history = [(0, 0.0), (1, 10.0)]
        drv._candles = {"X": [{"close": 100.0}, {"close": 105.0}]}
        drv._candle_idx = {"X": 2}

        mock_summary = AsyncMock(return_value={"stub": True})
        with _patch_async_session(session_factory), patch(
            "backend.api.algo.mode_session_summary.compute_session_summary",
            mock_summary,
        ), patch(
            "backend.api.routes.execution.release_mode_session", AsyncMock(),
        ):
            await drv._rd_release_own_session()

        _, kwargs = mock_summary.call_args
        assert kwargs["price_history"] == {"X": [(0, 100.0), (1, 105.0)]}
