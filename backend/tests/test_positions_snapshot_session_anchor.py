"""Regression tests for the `_positions_snapshot` `latest_batch.cutoff_ts`
session-anchor fix (2026-09 Day P&L audit round 3, item #1).

Bug: the round-2 fix computed `cutoff_ts` from the batch's own `date`
COLUMN (`date + 08:00 IST`). The snapshot writer
(`daily_snapshot.py:snapshot_daily_book`) stamps `date` from the wall-clock
calendar day at write time, not the trading session captured. A
close_settled write that fires just after midnight IST (e.g. MCX close
23:30 + a settled-offset that crosses midnight) gets `date` = the NEXT
calendar day — so the date-based `cutoff_ts` (next day's 08:00) sits a
full day later than it should, and an EARLIER SAME-SESSION row (e.g. that
day's own 16:00 IST NSE close_settled write) slips through the
`captured_at < cutoff_ts` baseline test and gets picked as "baseline" —
base_pnl ≈ current total_pnl, collapsing Day P&L to ~0. Combined with the
qty!=0 baseline filter (audit item #5), a flat row falling out of the
anchored batch can push base_pnl all the way to 0, inflating Day P&L by
the full lifetime total.

Fix: derive `cutoff_ts` purely from `captured_at` — the 08:00 IST start
of the `[08:00, next 08:00)` trading-day window `captured_at` itself
falls into — never from the `date` column.

Covers all four real patterns confirmed in prod:
  1. Normal 15:46 non-MCX close-reset write (same-day, no midnight cross)
  2. Normal 23:46 MCX close-reset write (same-day, no midnight cross)
  3. Same-day-date post-midnight write (rare)
  4. Next-day-date post-midnight write (the actual bug trigger)
"""

from __future__ import annotations

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

IST = ZoneInfo("Asia/Kolkata")


def _session_anchor_cutoff_ts(captured_at_ist: datetime) -> datetime:
    """Pure-Python mirror of the SQL fix in `_positions_snapshot`'s
    `latest_batch` CTE:

        (date_trunc('day', (captured_at AT TIME ZONE 'Asia/Kolkata')
          - INTERVAL '8 hours') + INTERVAL '8 hours') AT TIME ZONE 'Asia/Kolkata'

    Returns the 08:00 IST boundary of the trading-day window that
    `captured_at_ist` falls into.
    """
    shifted = captured_at_ist - timedelta(hours=8)
    day_start = shifted.replace(hour=0, minute=0, second=0, microsecond=0)
    return day_start + timedelta(hours=8)


def _date_column_cutoff_ts(captured_at_ist: datetime, date_column_day: datetime) -> datetime:
    """Pure-Python mirror of the OLD (buggy, round-2) formula:
    `date + 08:00 IST`, using the batch's own `date` COLUMN rather than
    `captured_at`."""
    return date_column_day.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(hours=8)


# ---------------------------------------------------------------------------
# Pure formula — four real prod patterns
# ---------------------------------------------------------------------------

class TestSessionAnchorFormula:
    def test_normal_non_mcx_close_write_same_day(self):
        """Pattern 1: normal 15:46 IST non-MCX close-reset write, no
        midnight crossing — cutoff_ts anchors to that same day's 08:00."""
        captured_at = datetime(2026, 9, 21, 15, 46, 0, tzinfo=IST)  # Monday
        cutoff = _session_anchor_cutoff_ts(captured_at)
        assert cutoff == datetime(2026, 9, 21, 8, 0, 0, tzinfo=IST)

    def test_normal_mcx_close_write_same_day(self):
        """Pattern 2: normal 23:46 IST MCX close-reset write, no midnight
        crossing — cutoff_ts anchors to that same day's 08:00."""
        captured_at = datetime(2026, 9, 21, 23, 46, 0, tzinfo=IST)  # Monday
        cutoff = _session_anchor_cutoff_ts(captured_at)
        assert cutoff == datetime(2026, 9, 21, 8, 0, 0, tzinfo=IST)

    def test_same_day_date_post_midnight_write(self):
        """Pattern 3: rare same-day-date post-midnight write (captured_at
        just after midnight, e.g. 00:05 IST) — cutoff_ts still anchors
        purely off captured_at, landing on the PRIOR calendar day's 08:00
        (the window [prior_day 08:00, this_day 08:00) that 00:05 falls
        into), regardless of what the `date` column says."""
        captured_at = datetime(2026, 9, 21, 0, 5, 0, tzinfo=IST)  # Monday 00:05
        cutoff = _session_anchor_cutoff_ts(captured_at)
        assert cutoff == datetime(2026, 9, 20, 8, 0, 0, tzinfo=IST)  # Sunday 08:00

    def test_next_day_date_post_midnight_write_the_bug_trigger(self):
        """Pattern 4 (the actual bug trigger): MCX close_settled fires at
        Saturday 00:00:19 IST (Friday 23:30 close + 30 min settled-offset
        crosses midnight), `date` column stamped Saturday. The
        captured_at-derived cutoff_ts must resolve to FRIDAY's 08:00 —
        the start of the session this write's data actually belongs to —
        not Saturday's 08:00 (what the old date-column formula produced)."""
        captured_at = datetime(2026, 9, 19, 0, 0, 19, tzinfo=IST)  # Saturday 00:00:19
        cutoff = _session_anchor_cutoff_ts(captured_at)
        assert cutoff == datetime(2026, 9, 18, 8, 0, 0, tzinfo=IST)  # Friday 08:00

        # Demonstrate the OLD formula's divergence: date column = Saturday.
        old_cutoff = _date_column_cutoff_ts(
            captured_at, date_column_day=datetime(2026, 9, 19, 0, 0, 0, tzinfo=IST)
        )
        assert old_cutoff == datetime(2026, 9, 19, 8, 0, 0, tzinfo=IST)  # Saturday 08:00
        assert old_cutoff != cutoff, (
            "the old date-column cutoff_ts and the new captured_at-derived "
            "cutoff_ts must diverge for a next-day-date post-midnight write "
            "— that divergence is exactly the bug"
        )


# ---------------------------------------------------------------------------
# SQL source guards
# ---------------------------------------------------------------------------

class TestSqlSourceUsesCapturedAtNotDateColumn:
    def test_latest_batch_cutoff_ts_derived_from_captured_at(self):
        import inspect
        from backend.api.routes import positions as positions_mod

        src = inspect.getsource(positions_mod._positions_snapshot)
        assert "_SESSION_ANCHOR_CUTOFF_TS_SQL" in src, (
            "latest_batch.cutoff_ts must be built from the shared "
            "_SESSION_ANCHOR_CUTOFF_TS_SQL constant (captured_at-derived), "
            "not an inline copy that can silently drift from it"
        )
        assert "(captured_at AT TIME ZONE 'Asia/Kolkata') - INTERVAL '8 hours'" in (
            positions_mod._SESSION_ANCHOR_CUTOFF_TS_SQL
        ), (
            "_SESSION_ANCHOR_CUTOFF_TS_SQL must derive cutoff_ts from "
            "captured_at, not the `date` column"
        )
        assert "date::timestamp + INTERVAL '8 hours'" not in src, (
            "the old date-column-based cutoff_ts formula must be fully "
            "removed — it self-collides with earlier same-session rows "
            "on any post-midnight close_settled write"
        )

    def test_fetch_snapshot_close_map_baseline_half_unaffected_by_date_column(self):
        """`_fetch_snapshot_close_map` / `_fetch_baseline_pnl_map` already
        anchor `cutoff_ts` to a fixed `:today_08` / `:baseline_cutoff`
        bind param (never the `date` column), so they were never exposed
        to this specific self-collision — confirm that contract still
        holds after the `_positions_snapshot` fix."""
        import inspect
        from backend.api.routes import positions as positions_mod

        snap_src = inspect.getsource(positions_mod._fetch_snapshot_close_map)
        baseline_src = inspect.getsource(positions_mod._fetch_baseline_pnl_map)
        for src in (snap_src, baseline_src):
            assert "date::timestamp" not in src
            assert "date_column" not in src
