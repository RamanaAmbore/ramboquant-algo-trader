"""
Tests for Sprint 29 — persisted, downsampled equity curve.

Extends the Sprint 27/28 shared summary function
(`backend.api.algo.mode_session_summary.compute_session_summary()`) with a
new `equity_curve` key, built from the SAME `pnl_history` input Sprint 28's
`max_drawdown` already consumes — never a second, independently-sampled
series. No new DB column: `equity_curve` rides inside the existing
`ModeSession.summary` JSON blob (Sprint 27). The one new API surface is
`GET /api/admin/execution/sessions` exposing that same `summary` dict
verbatim per row (previously a confirmed gap — the list endpoint built its
own `ModeSessionInfo` struct with no `summary` field at all).

Uses the same real in-memory SQLite `ModeSession`/`AlgoOrder` fixture
convention as `test_mode_session_summary_sprint27.py` /
`test_mode_session_summary_sprint28.py` (copied, not imported, per that
file's own stated self-containment convention).
"""

from __future__ import annotations

from datetime import datetime, timedelta
from unittest.mock import patch

import pytest
import pytest_asyncio
from sqlalchemy import JSON, Column, DateTime, Integer, MetaData, String, Table, Text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from backend.api.algo.mode_session_summary import (
    _EQUITY_CURVE_MAX_POINTS,
    _downsample_pnl_history,
    _normalize_pnl_history_points,
    compute_session_summary,
)
from backend.api.models import AgentEvent, AlgoOrder, Base, ModeSession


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
            tables=[ModeSession.__table__, AlgoOrder.__table__, AgentEvent.__table__],
        )
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    yield factory
    await engine.dispose()


def _patch_async_session(factory):
    return patch("backend.api.database.async_session", new=factory)


BASE_T = datetime(2026, 1, 1, 10, 0, 0)


# ---------------------------------------------------------------------------
# 1. `_normalize_pnl_history_points()` — shared parsing helper.
# ---------------------------------------------------------------------------

class TestNormalizePnlHistoryPoints:
    def test_none_is_empty(self):
        assert _normalize_pnl_history_points(None) == []

    def test_empty_is_empty(self):
        assert _normalize_pnl_history_points([]) == []

    def test_plain_numbers_use_enumerate_index(self):
        assert _normalize_pnl_history_points([10.0, 20.0, 5.0]) == [
            (0, 10.0), (1, 20.0), (2, 5.0),
        ]

    def test_tuple_pairs_use_their_own_index(self):
        series = [(5, 1.0), (6, 2.0), (7, 3.0)]
        assert _normalize_pnl_history_points(series) == [
            (5, 1.0), (6, 2.0), (7, 3.0),
        ]

    def test_list_pairs_accepted_same_as_tuples(self):
        series = [[0, 1.0], [1, 2.0]]
        assert _normalize_pnl_history_points(series) == [(0, 1.0), (1, 2.0)]

    def test_unparseable_value_is_skipped(self):
        series = [(0, 1.0), (1, "nope"), (2, 3.0)]
        assert _normalize_pnl_history_points(series) == [(0, 1.0), (2, 3.0)]

    def test_empty_tuple_entry_is_skipped(self):
        series = [(0, 1.0), (), (2, 3.0)]
        assert _normalize_pnl_history_points(series) == [(0, 1.0), (2, 3.0)]


# ---------------------------------------------------------------------------
# 2. `_downsample_pnl_history()` — the downsampling algorithm itself.
# ---------------------------------------------------------------------------

class TestDownsamplePnlHistory:
    def test_none_input_is_empty_list(self):
        assert _downsample_pnl_history(None) == []

    def test_empty_input_is_empty_list(self):
        assert _downsample_pnl_history([]) == []

    def test_series_under_cap_returned_unchanged(self):
        series = [0.0, 100.0, 50.0, 150.0, 30.0, 200.0]
        out = _downsample_pnl_history(series, max_points=300)
        assert out == [[0, 0.0], [1, 100.0], [2, 50.0], [3, 150.0], [4, 30.0], [5, 200.0]]

    def test_series_exactly_at_cap_returned_unchanged(self):
        """Boundary: `len(points) == max_points` must take the
        'unchanged' branch, not the bucketing branch."""
        series = [float(i) for i in range(10)]
        out = _downsample_pnl_history(series, max_points=10)
        assert out == [[i, float(i)] for i in range(10)]

    def test_series_over_cap_is_downsampled_to_approximately_the_cap(self):
        series = [float(i) for i in range(1000)]
        out = _downsample_pnl_history(series, max_points=100)
        assert len(out) <= 100
        # Monotonically increasing input — every bucket's min and max
        # degenerate to its first and last element, so we should land
        # close to the full `max_points // 2` bucket pair count.
        assert len(out) > 50

    def test_output_is_chronologically_ordered(self):
        series = [float(i % 7) for i in range(500)]  # noisy, non-monotonic
        out = _downsample_pnl_history(series, max_points=50)
        indices = [p[0] for p in out]
        assert indices == sorted(indices)

    def test_sharp_dip_between_naive_stride_points_survives(self):
        """The concrete min/max-preservation proof this sprint's own
        brief calls out explicitly: construct a series where a single
        sharp dip sits BETWEEN two indices a naive `series[::stride]`
        would have sampled, and prove the dip point is NOT lost.

        1000 points, stride would be 1000//150=6 (for max_points=300,
        150 buckets) if we did `series[::6]` naively — so plant the
        dip at index 3, between stride samples 0 and 6. The series is
        otherwise flat at 1000.0 everywhere else, so the dip is the
        series' own global minimum and must appear in the bucket that
        contains index 3.
        """
        n = 1000
        series = [1000.0] * n
        dip_index = 3
        series[dip_index] = -999.0
        out = _downsample_pnl_history(series, max_points=300)

        # The dip value must be present in the downsampled output.
        values = [p[1] for p in out]
        assert -999.0 in values
        # And it must be attached to its real original index — never a
        # different, nearby index silently substituted for it.
        dip_points = [p for p in out if p[1] == -999.0]
        assert dip_points == [[dip_index, -999.0]]

        # Cross-check: a bare naive stride (series[::6]) would have
        # missed it entirely — proving this test is actually exercising
        # the real risk the bucketed approach avoids.
        naive_stride = n // (300 // 2)
        naive_sample_indices = set(range(0, n, naive_stride))
        assert dip_index not in naive_sample_indices

    def test_downsampled_global_min_max_matches_full_series(self):
        """Direct cross-check against `max_drawdown`'s own concern: the
        downsampled series' global min and max must EXACTLY equal the
        full series' global min and max, for a scripted series with a
        known dip and a known peak."""
        import random
        rng = random.Random(42)
        n = 2000
        series = [rng.uniform(-100.0, 100.0) for _ in range(n)]
        # Plant an unambiguous global min and max, each alone between
        # otherwise-unremarkable neighbours.
        series[777] = -5000.0
        series[1500] = 9999.0

        full_min = min(series)
        full_max = max(series)
        assert full_min == -5000.0
        assert full_max == 9999.0

        out = _downsample_pnl_history(series, max_points=250)
        out_values = [p[1] for p in out]
        assert min(out_values) == full_min
        assert max(out_values) == full_max

    def test_all_identical_values_no_min_max_special_case_breaks(self):
        series = [42.0] * 1000
        out = _downsample_pnl_history(series, max_points=100)
        assert len(out) <= 100
        assert all(p[1] == 42.0 for p in out)
        # Every bucket degenerates to ONE point (min index == max index
        # on a tie), never two duplicate points per bucket.
        assert len(out) <= 50

    def test_flat_bucket_emits_one_point_not_two(self):
        """A bucket whose min and max value land on the SAME index
        (ties resolve to the first occurrence for both `min()` and
        `max()`) must emit that point once, not twice. 6 points over
        the `max_points=4` cap → 2 buckets (`4 // 2`); each bucket is
        entirely flat, so each emits exactly 1 point → 2 total, never 4."""
        series = [5.0, 5.0, 5.0, 5.0, 5.0, 5.0]
        out = _downsample_pnl_history(series, max_points=4)
        assert len(out) == 2
        assert all(p[1] == 5.0 for p in out)

    def test_default_max_points_constant(self):
        assert _EQUITY_CURVE_MAX_POINTS == 300

    def test_tuple_shaped_input_preserved_through_downsampling(self):
        series = [(10, 1.0), (11, 50.0), (12, -30.0), (13, 80.0)]
        out = _downsample_pnl_history(series, max_points=300)
        assert out == [[10, 1.0], [11, 50.0], [12, -30.0], [13, 80.0]]

    def test_output_is_json_safe_lists_not_tuples(self):
        import json
        series = [float(i) for i in range(500)]
        out = _downsample_pnl_history(series, max_points=50)
        # Must round-trip through json without special handling —
        # tuples would silently become lists anyway, but this proves
        # the function itself never hands back a tuple-of-tuples.
        round_tripped = json.loads(json.dumps(out))
        assert round_tripped == out
        assert all(isinstance(p, list) for p in out)


# ---------------------------------------------------------------------------
# 3. `compute_session_summary()` — `equity_curve` key wiring.
# ---------------------------------------------------------------------------

class TestComputeSessionSummaryEquityCurveWiring:
    @pytest.mark.asyncio
    async def test_equity_curve_key_always_present_sim_style(self, session_factory):
        positions_rows = [{"tradingsymbol": "OPEN", "pnl": 10.0, "quantity": 1}]
        with _patch_async_session(session_factory):
            summary = await compute_session_summary(
                mode="sim", session_started_at=BASE_T,
                positions_rows=positions_rows,
                pnl_history=[0.0, 50.0, 20.0, 80.0],
            )
        assert "equity_curve" in summary
        assert summary["equity_curve"] == [[0, 0.0], [1, 50.0], [2, 20.0], [3, 80.0]]

    @pytest.mark.asyncio
    async def test_equity_curve_key_always_present_replay_style(self, session_factory):
        with _patch_async_session(session_factory):
            summary = await compute_session_summary(
                mode="replay", session_started_at=BASE_T,
                positions_rows=None,
                pnl_history=[(0, 0.0), (1, -50.0), (2, -100.0)],
            )
        assert "equity_curve" in summary
        assert summary["equity_curve"] == [[0, 0.0], [1, -50.0], [2, -100.0]]

    @pytest.mark.asyncio
    async def test_no_pnl_history_gives_empty_equity_curve_never_missing(
        self, session_factory,
    ):
        with _patch_async_session(session_factory):
            summary = await compute_session_summary(
                mode="sim", session_started_at=BASE_T, positions_rows=[],
            )
        assert "equity_curve" in summary
        assert summary["equity_curve"] == []

    @pytest.mark.asyncio
    async def test_empty_pnl_history_gives_empty_equity_curve(self, session_factory):
        with _patch_async_session(session_factory):
            summary = await compute_session_summary(
                mode="sim", session_started_at=BASE_T, positions_rows=[],
                pnl_history=[],
            )
        assert summary["equity_curve"] == []

    @pytest.mark.asyncio
    async def test_downsampled_output_global_min_max_matches_full_input(
        self, session_factory,
    ):
        """End-to-end through `compute_session_summary()` itself (not
        just the bare helper): a long, scripted series with a known dip
        and peak must survive into `equity_curve`'s own global min/max —
        the same guarantee `max_drawdown` already relies on from this
        exact input."""
        series = [float(i) for i in range(2000)]
        series[123] = -99999.0
        series[1999] = 88888.0
        with _patch_async_session(session_factory):
            summary = await compute_session_summary(
                mode="sim", session_started_at=BASE_T, positions_rows=[],
                pnl_history=series,
            )
        curve_values = [p[1] for p in summary["equity_curve"]]
        assert min(curve_values) == -99999.0
        assert max(curve_values) == 88888.0
        # And `max_drawdown`, computed from the SAME raw input, must be
        # consistent with a dip of that magnitude actually appearing
        # (peak reached at index 122 = 122.0, trough at index 123 =
        # -99999.0 → decline of 100121.0).
        assert summary["max_drawdown"] >= 100000.0

    @pytest.mark.asyncio
    async def test_regression_sprint28_keys_still_present_alongside_new_key(
        self, session_factory,
    ):
        """All of Sprint 27/28's existing keys remain, with `equity_curve`
        ADDED, never replacing or displacing any of them."""
        with _patch_async_session(session_factory):
            summary = await compute_session_summary(
                mode="sim", session_started_at=BASE_T, positions_rows=[],
                pnl_history=[1.0, 2.0],
            )
        for key in (
            "tick_index", "total_pnl_remaining", "total_fees",
            "net_pnl_remaining", "hung_positions", "regime",
            "win_count", "loss_count", "scratch_count", "max_drawdown",
            "equity_curve",
        ):
            assert key in summary


# ---------------------------------------------------------------------------
# 4. `GET /api/admin/execution/sessions` — `summary` field exposure.
# ---------------------------------------------------------------------------

class TestListSessionsExposesSummary:
    @pytest.mark.asyncio
    async def test_row_with_populated_summary_returns_it_verbatim(
        self, session_factory,
    ):
        from backend.api.routes import execution as execmod

        expected_summary = {
            "tick_index": 10, "total_pnl_remaining": 1000.0,
            "total_fees": 32.72, "net_pnl_remaining": 967.28,
            "hung_positions": 0, "regime": None,
            "win_count": 1, "loss_count": 0, "scratch_count": 0,
            "max_drawdown": 50.0,
            "equity_curve": [[0, 0.0], [1, 1000.0]],
        }
        async with session_factory() as s:
            row = ModeSession(
                mode="replay", owner="op", owner_role="admin",
                ended_at=BASE_T + timedelta(minutes=5), end_reason="released",
                summary=expected_summary,
            )
            s.add(row)
            await s.commit()
            await s.refresh(row)
            row_id = row.id

        with _patch_async_session(session_factory):
            resp = await execmod.ExecutionController.list_sessions.fn(None, limit=50)

        by_id = {r.id: r for r in resp.sessions}
        assert by_id[row_id].summary == expected_summary
        assert by_id[row_id].summary["equity_curve"] == [[0, 0.0], [1, 1000.0]]

    @pytest.mark.asyncio
    async def test_row_with_none_summary_returns_none_not_a_crash(
        self, session_factory,
    ):
        """A pre-Sprint-27 legacy row, or a paper/shadow session that
        never computed a summary, must degrade gracefully — never raise,
        never fabricate a value."""
        from backend.api.routes import execution as execmod

        async with session_factory() as s:
            row = ModeSession(mode="paper", owner="op", owner_role="admin")
            s.add(row)
            await s.commit()
            await s.refresh(row)
            row_id = row.id

        with _patch_async_session(session_factory):
            resp = await execmod.ExecutionController.list_sessions.fn(None, limit=50)

        by_id = {r.id: r for r in resp.sessions}
        assert by_id[row_id].summary is None

    @pytest.mark.asyncio
    async def test_mixed_rows_each_resolve_independently(self, session_factory):
        from backend.api.routes import execution as execmod

        async with session_factory() as s:
            r1 = ModeSession(mode="sim", owner="a", summary={"max_drawdown": 1.0})
            r2 = ModeSession(mode="shadow", owner="b", summary=None)
            s.add_all([r1, r2])
            await s.commit()
            await s.refresh(r1)
            await s.refresh(r2)

        with _patch_async_session(session_factory):
            resp = await execmod.ExecutionController.list_sessions.fn(None, limit=50)

        by_id = {r.id: r for r in resp.sessions}
        assert by_id[r1.id].summary == {"max_drawdown": 1.0}
        assert by_id[r2.id].summary is None
