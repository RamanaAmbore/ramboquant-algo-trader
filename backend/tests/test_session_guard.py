"""
`_session_guard()` is gone (#139, S8a): the ticker stop and the non-MCX unsubscribe it
recovered at start-up are the market cycle's `mcx_ticker_stop` / `nonmcx_unsub` tasks
(restart behaviour: test_market_cycle_day_end_characterisation_2026_12_29.py). What stays
here is the snapshot sentinel preload that start-up still runs.
"""

from __future__ import annotations

from unittest.mock import patch

import pytest


def test_start_up_recovery_is_left_to_the_market_cycle():
    import backend.api.background as bg
    for name in ("_session_guard", "_sg_recover_nonmcx_close", "_sg_recover_mcx_close",
                 "_ds_tick_nonmcx_unsub", "_ds_tick_mcx_stop"):
        assert not hasattr(bg, name), name


def test_the_sentinels_the_cycle_tasks_and_the_probe_use_exist():
    import backend.api.background as bg
    assert isinstance(bg._snapshot_fired_today, dict)
    assert hasattr(bg, "_unsub_nonmcx_done_global")
    assert hasattr(bg, "_ticker_stop_done_global")


# ---------------------------------------------------------------------------
# D1a-regression fix (2026-10-20): session-boundary-aware snapshot
# sentinels. Removing market_lifecycle's midnight double-fire (D1a) means
# snapshot_daily_book(target_date=None) now resolves a post-midnight write
# to the PRIOR trading session's date (via session_date_of) instead of a
# throwaway "tomorrow" date. Without this fix, a restart between 00:00
# and 08:00 IST recovering that already-settled prior-session row would
# find _snapshot_fired_today unseeded (bare-calendar-midnight window
# never matches a captured_at from before midnight) and re-fire the
# startup/SessionGuard snapshot onto it — clobbering its settled payload
# flag and ltp. These tests assert neither path fires in that scenario.
# ---------------------------------------------------------------------------

class _FakeSentinelRow:
    def __init__(self, has_non_mcx: bool, has_mcx: bool):
        self.has_non_mcx = has_non_mcx
        self.has_mcx = has_mcx


class _FakeSentinelResult:
    def __init__(self, row):
        self._row = row

    def one_or_none(self):
        return self._row


class _FakeSentinelSession:
    def __init__(self, row):
        self._row = row

    def __call__(self):
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def execute(self, *a, **k):
        return _FakeSentinelResult(self._row)


@pytest.mark.asyncio
async def test_preload_sentinels_finds_prior_session_row_after_midnight_restart():
    """A restart at 01:00 IST on D+1, recovering MCX's own ~23:45 D EOD
    write, must seed _snapshot_fired_today["MCX"] with D (the trading
    SESSION date), not fail to find the row at all (the bare-calendar-
    midnight window this replaces would miss it entirely)."""
    import backend.api.background as bg
    from datetime import datetime, date
    from zoneinfo import ZoneInfo

    bg._snapshot_fired_today["NON-MCX"] = None
    bg._snapshot_fired_today["MCX"] = None
    try:
        now = datetime(2026, 10, 20, 1, 0, tzinfo=ZoneInfo("Asia/Kolkata"))
        fake_session = _FakeSentinelSession(_FakeSentinelRow(has_non_mcx=True, has_mcx=True))
        with patch("backend.shared.helpers.date_time_utils.timestamp_indian", return_value=now), \
             patch("backend.api.database.async_session", fake_session):
            await bg._preload_snapshot_sentinels()
        assert bg._snapshot_fired_today["MCX"] == date(2026, 10, 19)
        assert bg._snapshot_fired_today["NON-MCX"] == date(2026, 10, 19)
    finally:
        bg._snapshot_fired_today["NON-MCX"] = None
        bg._snapshot_fired_today["MCX"] = None
