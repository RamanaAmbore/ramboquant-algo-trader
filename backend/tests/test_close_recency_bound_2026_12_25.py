"""GAP-05 / OBS-03 / GAP-10 (#25 Sprint 5): the prior-session close lookup is
bounded by the exchange's last completed session (older batch still used but
flagged price_estimated); the daily_book upsert fills a NULL prev_close only."""
from __future__ import annotations

from datetime import date, datetime, timedelta
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pandas as pd

from backend.api.helpers import session_bound as sb

IST = ZoneInfo("Asia/Kolkata")


def _weekday_only():
    return patch.object(sb, "is_session_day", lambda ex, d: d.weekday() < 5)


def test_last_completed_session_skips_weekend():
    now = datetime(2026, 12, 21, 10, 0, tzinfo=IST)  # Monday
    with _weekday_only():
        assert sb.last_completed_session("NFO", now) == date(2026, 12, 18)  # Friday


def test_last_completed_session_skips_holiday():
    now = datetime(2026, 12, 23, 10, 0, tzinfo=IST)  # Wednesday
    with patch.object(sb, "is_session_day", lambda ex, d: d != date(2026, 12, 22)):
        assert sb.last_completed_session("NFO", now) == date(2026, 12, 21)


def _raw():
    return pd.DataFrame([
        {"account": "AC1", "tradingsymbol": "OLD", "exchange": "MCX"},
        {"account": "AC1", "tradingsymbol": "FRESH", "exchange": "MCX"},
        {"account": "AC2", "tradingsymbol": "NOBATCH", "exchange": "NFO"},
    ])


def test_reopened_position_with_old_batch_is_flagged_but_value_kept():
    """OBS-03: batch from 12-16, position re-opened 12-23 -> flagged."""
    now = datetime(2026, 12, 24, 10, 0, tzinfo=IST)  # Thursday; last completed = 12-23
    raw = _raw()
    raw["prev_close"] = [4483.5, 100.0, 5.0]
    ref_at = {
        ("AC1", "OLD"): datetime(2026, 12, 16, 23, 45, tzinfo=IST),
        ("AC1", "FRESH"): datetime(2026, 12, 23, 23, 45, tzinfo=IST),
    }
    with _weekday_only():
        idx = sb.flag_stale_close(raw, ref_at, now)
    assert idx == [0]
    assert list(raw["price_estimated"]) == [True, False, False]
    assert raw.at[0, "prev_close"] == 4483.5  # never blanked


def test_mcx_after_midnight_batch_counts_as_prior_session():
    now = datetime(2026, 12, 24, 10, 0, tzinfo=IST)
    raw = _raw().iloc[[1]].reset_index(drop=True)
    ref_at = {("AC1", "FRESH"): datetime(2026, 12, 24, 0, 15, tzinfo=IST)}  # session 12-23
    with _weekday_only():
        assert sb.stale_close_indices(raw, ref_at, now) == []


def test_only_restricts_scan_and_empty_inputs():
    now = datetime(2026, 12, 24, 10, 0, tzinfo=IST)
    raw = _raw()
    ref_at = {("AC1", "OLD"): now - timedelta(days=10)}
    with _weekday_only():
        assert sb.stale_close_indices(raw, ref_at, now, only=[1, 2]) == []
        assert sb.stale_close_indices(raw, {}, now) == []
        assert sb.stale_close_indices(raw.iloc[0:0], ref_at, now) == []


def test_is_session_day_fails_open_to_weekday_without_cache():
    from backend.api.helpers import exchange_clock as ec
    with patch.object(ec, "_CACHE", []):
        assert sb.is_session_day("NFO", date(2026, 12, 21)) is True
        assert sb.is_session_day("NFO", date(2026, 12, 20)) is False


def test_is_session_day_reads_calendar_rows():
    from types import SimpleNamespace
    from backend.api.helpers import exchange_clock as ec
    with patch.object(ec, "_CACHE", [object()]), \
         patch.object(ec, "_exchange_to_gate", lambda e: "MCX"), \
         patch.object(ec, "_effective_gate_rows_for_date",
                      lambda g, d: [SimpleNamespace(open_time=None)]):
        assert sb.is_session_day("MCX", date(2026, 12, 21)) is False


def test_upsert_fills_null_prev_close_only():
    from backend.api.algo.daily_snapshot_upsert import _UPSERT_SQL
    sql = str(_UPSERT_SQL)
    assert "WHEN daily_book.prev_close IS NULL OR daily_book.prev_close <= 0" in sql
    assert "COALESCE(NULLIF(EXCLUDED.prev_close, 0), daily_book.prev_close)" in sql
    assert "ELSE daily_book.prev_close" in sql  # a held value is never overwritten


def test_positions_override_flags_stale_batch_end_to_end():
    import asyncio
    from unittest.mock import AsyncMock
    from backend.api.routes import positions as pos
    raw = pd.DataFrame([{
        "account": "AC1", "tradingsymbol": "OLD", "exchange": "NFO", "prev_close": 0.0,
        "last_price": 110.0, "quantity": 10, "day_change_val": 0.0, "day_change": 0.0,
        "pnl": 0.0, "average_price": 100.0,
    }])
    old_at = datetime.now(IST) - timedelta(days=12)

    async def fake_fetch(r, cutoff):
        r.attrs["_snapshot_ref_at"] = {("AC1", "OLD"): old_at}
        return {("AC1", "OLD"): 105.0}, {}, {}, {}

    with patch.object(pos, "_fetch_snapshot_close_map", fake_fetch), \
         patch.object(pos, "_apply_second_pass_fallback", AsyncMock(return_value=[])), \
         patch("backend.api.helpers.exchange_clock.settlement_cutoff_for",
               AsyncMock(return_value=datetime.now(IST))), \
         patch.object(pos, "recompute_row_percentages", lambda *a, **k: None), \
         patch.object(pos, "_backfill_prev_settlement_pnl", lambda *a, **k: None), \
         _weekday_only():
        asyncio.run(pos._override_stale_close_from_snapshot(raw))
    assert raw.at[0, "prev_close"] == 105.0
    assert bool(raw.at[0, "price_estimated"]) is True
