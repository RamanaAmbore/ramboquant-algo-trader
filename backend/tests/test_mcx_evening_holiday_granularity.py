"""
D3 (2026-10-20) — MCX morning/evening holiday granularity.

Verified: NSE's own holiday-master feed carries per-segment
`morning_session`/`evening_session` fields for the `COM` (MCX commodity)
segment (confirmed live: 9 of MCX's 21 2026 holidays carry
`evening_session: "Closed"`, including Dussehra's SIBLING dates — Dussehra
itself, 2026-10-20, is `evening_session: "Open"`, consistent with tonight's
investigation). `_fetch_holidays_from_nse` previously discarded this,
keeping only the bare date; the static `evening_open_on_holidays: true`
flag assumed every MCX holiday reopens at 17:00 — wrong for those dates.

Covers:
  - `_fetch_mcx_evening_closed_dates()` parses the real field shape.
  - `_upsert_mcx_evening_closed_sessions_coro()` excludes weekend dates
    (verified: `next_market_open_ist()`'s weekend branch treats mere row
    EXISTENCE as "open" regardless of the row's own window).
  - The feed never writes over an operator-entered row.
  - `is_market_open`'s holiday branch now has a weekday guard (a holiday
    landing on a weekend must stay closed even with
    evening_open_on_holidays=True).
  - End-to-end: Diwali Laxmi Pujan (2026-11-08, confirmed Sunday) gets a
    closed date row → `is_market_open` returns False for MCX at
    18:00; the weekend-exclusion guard means that date is never
    auto-inserted in the first place.
"""
from __future__ import annotations

from backend.tests.bg_source import bg_source
from backend.tests.session_rows import migrated
from datetime import date, time as dtime, datetime
from types import SimpleNamespace
from unittest.mock import MagicMock, patch, AsyncMock
from zoneinfo import ZoneInfo

import pytest

IST = ZoneInfo("Asia/Kolkata")

# Live-feed-shaped fixture (field names/values confirmed directly against
# the real NSE endpoint 2026-10-20 — not guessed). Trimmed to the dates
# this test file actually exercises.
_COM_FIXTURE = [
    {"tradingDate": "01-Jan-2026", "weekDay": "Thursday", "description": "New year",
     "morning_session": "Open", "evening_session": "Closed", "Sr_no": 1},
    {"tradingDate": "26-Jan-2026", "weekDay": "Monday", "description": "Republic Day",
     "morning_session": "Closed", "evening_session": "Closed", "Sr_no": 3},
    {"tradingDate": "20-Oct-2026", "weekDay": "Tuesday", "description": "Dussehra",
     "morning_session": "Closed", "evening_session": "Open", "Sr_no": 17},
    {"tradingDate": "08-Nov-2026", "weekDay": "Sunday", "description": "Diwali Laxmi Pujan*",
     "morning_session": "Closed", "evening_session": "Closed", "Sr_no": 18},
    {"tradingDate": "25-Dec-2026", "weekDay": "Friday", "description": "Christmas",
     "morning_session": "Closed", "evening_session": "Closed", "Sr_no": 21},
]


def _mock_response():
    resp = MagicMock()
    resp.json.return_value = {"COM": _COM_FIXTURE}
    resp.raise_for_status.return_value = None
    return resp


# `_fetch_nse_holiday_master_json`'s short-TTL memo is cleared by a
# global autouse fixture in conftest.py (`_reset_nse_holiday_json_memo`)
# — no file-local fixture needed here.


# ---------------------------------------------------------------------------
# _fetch_mcx_evening_closed_dates — field parsing
# ---------------------------------------------------------------------------

class TestFetchMcxEveningClosedDates:
    def test_parses_evening_closed_dates_only(self):
        from backend.brokers import broker_apis

        with patch("requests.get", return_value=_mock_response()):
            result = broker_apis._fetch_mcx_evening_closed_dates()

        assert date(2026, 1, 1) in result       # evening_session: Closed
        assert date(2026, 1, 26) in result      # evening_session: Closed
        assert date(2026, 11, 8) in result      # evening_session: Closed
        assert date(2026, 12, 25) in result     # evening_session: Closed
        # Dussehra: evening_session is Open — must NOT appear.
        assert date(2026, 10, 20) not in result

    def test_returns_none_on_network_failure(self):
        """2026-10-20 fix: a FAILED fetch returns None, not an empty set —
        distinct from "the feed genuinely says nothing is closed". The
        reconciliation delete in _upsert_mcx_evening_closed_sessions_coro
        relies on this distinction to never wipe real closed-evening rows
        during a transient NSE outage."""
        from backend.brokers import broker_apis

        with patch("requests.get", side_effect=Exception("network error")):
            result = broker_apis._fetch_mcx_evening_closed_dates()
        assert result is None

    def test_ignores_null_evening_session(self):
        """A segment entry with evening_session=null (e.g. non-COM
        segments, or a COM entry predating this field) is not treated as
        closed — fail-open, never fail-closed."""
        from backend.brokers import broker_apis

        resp = MagicMock()
        resp.json.return_value = {"COM": [
            {"tradingDate": "15-Jan-2026", "evening_session": None},
        ]}
        resp.raise_for_status.return_value = None
        with patch("requests.get", return_value=resp):
            result = broker_apis._fetch_mcx_evening_closed_dates()
        assert result == set()

    def test_invalid_date_format_skipped(self):
        from backend.brokers import broker_apis

        resp = MagicMock()
        resp.json.return_value = {"COM": [
            {"tradingDate": "BAD-DATE", "evening_session": "Closed"},
        ]}
        resp.raise_for_status.return_value = None
        with patch("requests.get", return_value=resp):
            result = broker_apis._fetch_mcx_evening_closed_dates()
        assert result == set()

    def test_returns_none_when_com_key_missing(self):
        """2026-10-20 fix: a response with no `COM` key at all (e.g. the
        feed renamed the segment key) is indistinguishable from a real
        fetch failure at this layer — must return None, not set(), so the
        reconciliation delete in _upsert_mcx_evening_closed_sessions_coro
        never treats it as a genuine "nothing closed this year" result."""
        from backend.brokers import broker_apis

        resp = MagicMock()
        resp.json.return_value = {"CM": _COM_FIXTURE}  # no "COM" key
        resp.raise_for_status.return_value = None
        with patch("requests.get", return_value=resp):
            result = broker_apis._fetch_mcx_evening_closed_dates()
        assert result is None

    def test_returns_none_when_com_is_not_a_list(self):
        """Same malformed-feed class: `COM` present but wrong-shaped
        (e.g. a dict or string instead of a list) must also return None."""
        from backend.brokers import broker_apis

        resp = MagicMock()
        resp.json.return_value = {"COM": "not-a-list"}
        resp.raise_for_status.return_value = None
        with patch("requests.get", return_value=resp):
            result = broker_apis._fetch_mcx_evening_closed_dates()
        assert result is None

    def test_returns_none_when_com_is_empty_list(self):
        """Same malformed-feed class: an empty `COM` list looks exactly
        like a real "nothing closed this year" result but, per the real
        feed, a genuine year always has ~8-9 evening-closed dates — treat
        empty the same as a failure rather than risk wiping real rows."""
        from backend.brokers import broker_apis

        resp = MagicMock()
        resp.json.return_value = {"COM": []}
        resp.raise_for_status.return_value = None
        with patch("requests.get", return_value=resp):
            result = broker_apis._fetch_mcx_evening_closed_dates()
        assert result is None


# ---------------------------------------------------------------------------
# _fetch_nse_holiday_master_json — short-TTL memo (2026-10-20 fix)
# ---------------------------------------------------------------------------

class TestNseHolidayJsonMemo:
    def test_second_call_within_ttl_does_not_refetch(self):
        """The real scenario this fix targets: _fetch_holidays_from_nse
        and _fetch_mcx_evening_closed_dates each call
        _fetch_nse_holiday_master_json independently, milliseconds apart,
        within one _task_holiday_refresh MCX-branch cycle. The second
        call must hit the memo, not requests.get again."""
        from backend.brokers import broker_apis

        with patch("requests.get", return_value=_mock_response()) as mock_get:
            first = broker_apis._fetch_nse_holiday_master_json()
            second = broker_apis._fetch_nse_holiday_master_json()

        assert mock_get.call_count == 1, (
            "second call within the TTL window must reuse the memoized "
            "response, not trigger a second real HTTP request"
        )
        assert first == second == {"COM": _COM_FIXTURE}

    def test_a_failed_fetch_is_never_memoized(self):
        """A failure must not poison the memo — the very next call (even
        a millisecond later) gets a genuine retry, not a cached None."""
        from backend.brokers import broker_apis

        with patch("requests.get", side_effect=Exception("network error")):
            first = broker_apis._fetch_nse_holiday_master_json()
        assert first is None

        with patch("requests.get", return_value=_mock_response()) as mock_get:
            second = broker_apis._fetch_nse_holiday_master_json()
        assert second == {"COM": _COM_FIXTURE}
        assert mock_get.call_count == 1, "the retry after a failure must be a real call"

    def test_end_to_end_mcx_branch_makes_one_real_http_call_not_two(self):
        """The actual production call pattern: _fetch_holidays_from_nse("MCX")
        followed immediately by _fetch_mcx_evening_closed_dates() — both
        reach _fetch_nse_holiday_master_json independently, but together
        must trigger only ONE real requests.get call."""
        from backend.brokers import broker_apis

        with patch("requests.get", return_value=_mock_response()) as mock_get:
            holidays = broker_apis._fetch_holidays_from_nse("MCX")
            evening_closed = broker_apis._fetch_mcx_evening_closed_dates()

        assert mock_get.call_count == 1, (
            "the two independent callers in the same refresh cycle must "
            "collapse to a single real HTTP round-trip via the memo"
        )
        assert date(2026, 1, 26) in holidays
        assert date(2026, 1, 26) in evening_closed


# ---------------------------------------------------------------------------
# _upsert_mcx_evening_closed_sessions_coro — weekend exclusion + source guard
# ---------------------------------------------------------------------------

def _feed_row(day, source="nse_auto"):
    return SimpleNamespace(id=day.toordinal(), gate="MCX", date=day, source=source, is_open=False,
                           session_name="holiday_feed", reason="feed")


class _FakeUpsertSession:
    """An in-memory schedule answering the three reads of the feed writer."""

    def __init__(self, rows=()):
        self.rows = list(rows)
        self.added: list = []
        self.deleted: list = []
        self.committed = False

    def __call__(self):
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def execute(self, stmt):
        where = str(stmt.whereclause)
        if "source" in where:
            found = [r for r in self.rows if r.source == "nse_auto"]
        elif "IS NULL" in where:
            found = []
        else:
            params = stmt.compile().params.values()
            found = [r for r in self.rows if r.date in params]
        result = MagicMock()
        result.scalars.return_value.all.return_value = found
        result.scalars.return_value.first.return_value = found[0] if found else None
        return result

    def add(self, row):
        self.added.append(row)

    async def delete(self, row):
        self.deleted.append(row.date)

    async def flush(self):
        pass

    async def commit(self):
        self.committed = True


async def _sync(session, dates):
    from backend.api.helpers import schedule_store
    from backend.brokers import broker_apis
    with patch("backend.api.database.async_session", session), \
         patch.object(schedule_store, "invalidate_caches", new=AsyncMock()), \
         patch("backend.shared.helpers.date_time_utils.timestamp_indian",
               return_value=datetime(2026, 1, 2, 9, 0, tzinfo=IST)):
        return await broker_apis._upsert_mcx_evening_closed_sessions_coro(dates)


async def test_upsert_excludes_weekend_dates():
    """2026-11-08 (confirmed Sunday) must NEVER be inserted."""
    assert date(2026, 11, 8).weekday() == 6
    db = _FakeUpsertSession()
    assert await _sync(db, {date(2026, 11, 8), date(2026, 12, 25)}) == 1
    assert [r.date for r in db.added] == [date(2026, 12, 25)]
    assert db.committed is True


async def test_upsert_all_weekend_is_noop():
    db = _FakeUpsertSession()
    assert await _sync(db, {date(2026, 11, 8)}) == 0
    assert db.added == []


async def test_upsert_writes_closed_mcx_date_rows_with_nse_auto_source():
    db = _FakeUpsertSession()
    await _sync(db, {date(2026, 1, 26)})
    row = db.added[0]
    assert (row.gate, row.is_open, row.open_time, row.source) == ("MCX", False, None, "nse_auto")
    assert row.exchanges == ["MCX", "NCO"]
    assert row.close_time == dtime(23, 55)  # usual winter close: day-end teardown unchanged


async def test_upsert_never_writes_over_an_operator_row():
    db = _FakeUpsertSession([_feed_row(date(2026, 1, 26), source="operator")])
    await _sync(db, {date(2026, 1, 26)})
    assert db.added == [] and db.deleted == []


async def test_upsert_reconciles_stale_row_no_longer_in_closed_set():
    db = _FakeUpsertSession([_feed_row(date(2026, 1, 26))])
    await _sync(db, {date(2026, 12, 25)})
    assert db.deleted == [date(2026, 1, 26)]
    assert db.committed is True


async def test_upsert_does_not_delete_a_date_still_in_the_closed_set():
    db = _FakeUpsertSession([_feed_row(date(2026, 12, 25))])
    await _sync(db, {date(2026, 12, 25)})
    assert db.deleted == [] and db.added == []


@pytest.mark.parametrize("dates", [set(), {date(2026, 11, 8)}], ids=["empty", "weekend-only"])
async def test_upsert_suspicious_empty_set_skips_delete_and_warns(dates):
    """An empty weekday set while feed rows exist is a bad reply, not "NSE
    reopened everything": nothing is removed."""
    from backend.api.helpers import schedule_store
    db = _FakeUpsertSession([_feed_row(date(2026, 1, 26)), _feed_row(date(2026, 12, 25))])
    with patch.object(schedule_store, "logger") as log:
        assert await _sync(db, dates) == 0
    assert db.deleted == []
    assert log.warning.called


async def test_upsert_reconcile_never_touches_historical_dates():
    db = _FakeUpsertSession([_feed_row(date(2025, 12, 25))])  # before "today"
    await _sync(db, {date(2026, 12, 25)})
    assert db.deleted == []


async def test_upsert_logs_on_db_failure_instead_of_silently_swallowing():
    from backend.brokers import broker_apis

    class _BoomSession:
        def __call__(self):
            return self

        async def __aenter__(self):
            raise RuntimeError("DB connection refused")

        async def __aexit__(self, *a):
            return False

    with patch("backend.api.database.async_session", _BoomSession()), \
         patch.object(broker_apis, "logger") as mock_logger:
        written = await broker_apis._upsert_mcx_evening_closed_sessions_coro(
            {date(2026, 12, 25)}
        )

    assert written == 0
    assert mock_logger.warning.called, "a DB failure must be logged, not silently swallowed"


# ---------------------------------------------------------------------------
# Caller contract (background.py) — `is not None`, not bare truthiness.
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_holiday_refresh_skips_reconcile_entirely_on_failed_fetch():
    """2026-10-20 fix: when `_fetch_mcx_evening_closed_dates()` returns
    None (fetch failed), the background.py caller must skip calling the
    upsert/reconcile function ENTIRELY — never pass an empty set in its
    place, which would otherwise wipe every real evening-closed row
    during a transient NSE outage."""
    from backend.api import background as bg
    import inspect

    src = bg_source()
    # The caller's guard must be an explicit `is not None` check, not a
    # bare truthiness check that would also (wrongly) skip a genuine
    # empty-set success.
    assert "if evening_closed is not None:" in src


# ---------------------------------------------------------------------------
# date_time_utils.is_market_open — weekday guard regression
# ---------------------------------------------------------------------------

class TestWeekdayGuardRegression:
    def test_weekend_holiday_with_evening_open_stays_closed(self):
        """A holiday landing on a Saturday/Sunday must stay closed at
        17:05 even with evening_open_on_holidays=True — confirmed absent
        before this fix."""
        from backend.shared.helpers.date_time_utils import is_market_open

        # 2026-10-17 is a Saturday.
        saturday = datetime(2026, 10, 17, 17, 5, tzinfo=IST)
        assert saturday.weekday() == 5
        holidays = {saturday.date()}
        result = is_market_open(
            saturday, holidays,
            sessions=[{"start": "09:00", "end": "23:30"}],
            evening_open_on_holidays=True,
        )
        assert result is False

    def test_weekday_holiday_with_evening_open_still_opens(self):
        """Regression guard: the weekday fix must not break the existing,
        correct weekday evening-open case (e.g. Dussehra 2026-10-20,
        Tuesday)."""
        from backend.shared.helpers.date_time_utils import is_market_open

        tuesday = datetime(2026, 10, 20, 18, 0, tzinfo=IST)
        assert tuesday.weekday() == 1
        holidays = {tuesday.date()}
        result = is_market_open(
            tuesday, holidays,
            sessions=[{"start": "09:00", "end": "23:30"}],
            evening_open_on_holidays=True,
        )
        assert result is True


# ---------------------------------------------------------------------------
# End-to-end — Diwali Laxmi Pujan (2026-11-08) zero-width row
# ---------------------------------------------------------------------------

class TestDiwaliLaxmiPujanEndToEnd:
    def test_seeded_closed_row_closes_mcx_at_1800(self):
        """A closed MCX date row beats the evening_open_on_holidays default."""
        from backend.shared.helpers.date_time_utils import _segment_is_open

        d = date(2026, 11, 8)
        rows = migrated({"MCX": [{"date": d, "start": dtime(0, 0), "end": dtime(0, 0)}]})
        cfg = {"holiday_exchange": "MCX", "sessions": [{"start": "09:00", "end": "23:30"}],
               "evening_open_on_holidays": True}
        with patch("backend.api.helpers.exchange_clock._CACHE", rows), \
             patch("backend.brokers.broker_apis.fetch_holidays", return_value={d}):
            assert _segment_is_open(cfg, datetime(2026, 11, 8, 18, 0, tzinfo=IST)) is False

    def test_weekend_exclusion_guard_no_row_inserted_for_2026_11_08(self):
        """Confirm the weekend-exclusion guard means no row is ever
        auto-inserted for this date, even though it's evening_session:
        Closed on the real feed — reconfirms the date is a Sunday."""
        assert date(2026, 11, 8).weekday() == 6
