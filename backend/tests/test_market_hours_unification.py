"""
D2 (2026-10-20) — unify all `is_market_open()` call sites through
`_segment_is_open()`.

Verified defect: six call sites used the legacy positional
`is_market_open(now, holidays, start, end, exchange=...)` form, never
passing `sessions=`/`evening_open_on_holidays=` — so an MCX evening
session on an equity (not MCX) holiday always read CLOSED via those
sites, disagreeing with the two already-correct callers
(`_segment_is_open` itself, `market_lifecycle._exchange_is_open`).

This file constructs one fixture — "MCX holiday evening, in-window"
(an MCX-calendar holiday, 18:00 IST, inside the 17:00-23:30 evening
session) — and asserts all 6 unified call sites agree: MCX reads OPEN.

Also covers the simulator.py `_build_segments` → `_get_segments` ImportError
regression found while implementing this fix (confirmed live via direct
import before this fix; see commit history).
"""
from __future__ import annotations

from datetime import date, datetime, time as dtime
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pytest

from backend.tests.session_rows import migrated

IST = ZoneInfo("Asia/Kolkata")

# MCX-holiday-evening fixture — 18:00 IST, a date we DECLARE as an MCX
# holiday via mock (no dependency on the real calendar), inside the
# 17:00-23:30 evening session window `evening_open_on_holidays` opens.
_FIXTURE_NOW = datetime(2026, 10, 22, 18, 0, tzinfo=IST)
_MCX_HOLIDAY_DATE = _FIXTURE_NOW.date()


def _fake_fetch_holidays(exchange: str) -> set:
    """MCX has a holiday today; NSE does not."""
    if exchange.upper() == "MCX":
        return {_MCX_HOLIDAY_DATE}
    return set()


@pytest.fixture(autouse=True)
def _patch_holiday_sources():
    """Patch at the ORIGIN module — every call site imports these names
    locally from `backend.brokers.broker_apis`, so one patch covers all
    6 unified sites uniformly."""
    with patch("backend.brokers.broker_apis.fetch_holidays", side_effect=_fake_fetch_holidays):
        yield


def _commodity_seg() -> dict:
    from backend.shared.helpers.utils import config as _cfg
    return (_cfg.get("market_segments", {}) or {}).get("commodity", {}) or {}


def _equity_seg() -> dict:
    from backend.shared.helpers.utils import config as _cfg
    return (_cfg.get("market_segments", {}) or {}).get("equity", {}) or {}


# ---------------------------------------------------------------------------
# Baseline — already-correct reference implementation.
# ---------------------------------------------------------------------------

def test_baseline_segment_is_open_mcx_evening_holiday():
    from backend.shared.helpers.date_time_utils import _segment_is_open
    assert _segment_is_open(_commodity_seg(), _FIXTURE_NOW) is True
    assert _segment_is_open(_equity_seg(), _FIXTURE_NOW) is False


# ---------------------------------------------------------------------------
# Site 1 — background._perf_probe_open_segments
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_perf_probe_open_segments_agrees():
    from backend.api.background import _perf_probe_open_segments

    mcx_gate = {"name": "MCX", "hours_start": dtime(8, 0), "hours_end": dtime(23, 30),
                "holiday_exchange": "MCX"}
    nse_gate = {"name": "NON-MCX", "hours_start": dtime(8, 0), "hours_end": dtime(15, 30),
                "holiday_exchange": "NSE"}
    open_segs = await _perf_probe_open_segments([mcx_gate, nse_gate], {}, _FIXTURE_NOW)
    open_names = {s["name"] for s in open_segs}
    assert "MCX" in open_names
    assert "NON-MCX" not in open_names


# ---------------------------------------------------------------------------
# Site 2 — background._watchdog_check_market_open
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_watchdog_check_market_open_agrees():
    from backend.api import background as bg

    with patch.object(bg, "timestamp_indian", return_value=_FIXTURE_NOW), \
         patch.object(bg, "_get_segments", return_value=[
             {"name": "MCX", "hours_start": dtime(8, 0), "hours_end": dtime(23, 30),
              "holiday_exchange": "MCX"},
             {"name": "NON-MCX", "hours_start": dtime(8, 0), "hours_end": dtime(15, 30),
              "holiday_exchange": "NSE"},
         ]):
        any_open = await bg._watchdog_check_market_open(
            holiday_cache={}, holiday_year_ref=[_FIXTURE_NOW.year],
            fetch_holidays=_fake_fetch_holidays,
        )
    assert any_open is True  # MCX open covers it


# ---------------------------------------------------------------------------
# Site 3 — routes/market._compute_market_status
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_compute_market_status_agrees():
    from backend.api.routes.market import _compute_market_status

    with patch("backend.api.routes.market.timestamp_indian", return_value=_FIXTURE_NOW):
        status = await _compute_market_status()
    assert status.mcx_open is True
    assert status.nse_open is False
    assert status.any_open is True


# ---------------------------------------------------------------------------
# Site 4 — routes/quote._qt_is_seg_open
# ---------------------------------------------------------------------------

def test_qt_is_seg_open_agrees():
    from backend.api.routes.quote import _qt_is_seg_open

    result = _qt_is_seg_open(_commodity_seg(), "MCX", _FIXTURE_NOW, _fake_fetch_holidays)
    assert result is True


def test_qt_is_seg_open_returns_none_for_non_matching_exchange():
    """Exchange-membership matching (unique to this call site) is preserved."""
    from backend.api.routes.quote import _qt_is_seg_open

    result = _qt_is_seg_open(_commodity_seg(), "NSE", _FIXTURE_NOW, _fake_fetch_holidays)
    assert result is None


# ---------------------------------------------------------------------------
# Site 5 & 6 — routes/simulator._market_hours_block_check / _markets_currently_open
# ---------------------------------------------------------------------------

def test_simulator_markets_currently_open_agrees():
    from backend.api.routes import simulator as sim
    from backend.api import background as bg

    with patch.object(bg, "_get_segments", return_value=[
            {"name": "MCX", "hours_start": dtime(8, 0), "hours_end": dtime(23, 30),
             "holiday_exchange": "MCX"},
            {"name": "NON-MCX", "hours_start": dtime(8, 0), "hours_end": dtime(15, 30),
             "holiday_exchange": "NSE"},
         ]), \
         patch("backend.shared.helpers.date_time_utils.timestamp_indian", return_value=_FIXTURE_NOW):
        assert sim._markets_currently_open() is True


def test_simulator_market_hours_block_check_agrees():
    """The 409 hard-block fires when MCX is open — this ALSO regression-
    tests the _build_segments -> _get_segments ImportError (confirmed
    live, every call, before this fix): pre-fix this raised ImportError
    (an unrelated exception) instead of the intended HTTPException(409)."""
    from backend.api.routes import simulator as sim
    from backend.api import background as bg
    from litestar.exceptions import HTTPException

    with patch("backend.shared.helpers.settings.get_bool", return_value=True), \
         patch.object(bg, "_get_segments", return_value=[
             {"name": "MCX", "hours_start": dtime(8, 0), "hours_end": dtime(23, 30),
              "holiday_exchange": "MCX"},
             {"name": "NON-MCX", "hours_start": dtime(8, 0), "hours_end": dtime(15, 30),
              "holiday_exchange": "NSE"},
         ]), \
         patch("backend.shared.helpers.date_time_utils.timestamp_indian", return_value=_FIXTURE_NOW):
        with pytest.raises(HTTPException) as exc_info:
            sim._market_hours_block_check()
    assert exc_info.value.status_code == 409


def test_simulator_market_hours_block_check_import_does_not_raise_importerror():
    """Direct regression test for the confirmed-live ImportError: calling
    this function must never raise ImportError (the pre-fix symptom),
    regardless of market state."""
    from backend.api.routes import simulator as sim
    try:
        sim._market_hours_block_check()
    except ImportError:
        pytest.fail("_market_hours_block_check must not raise ImportError")
    except Exception:
        pass  # any other outcome (409, or no-op) is fine for this test


# ---------------------------------------------------------------------------
# Site 6 (route) — routes/watchlist._movers_probe_market_state
# ---------------------------------------------------------------------------

def test_movers_probe_market_state_agrees():
    from backend.api.routes.watchlist import _movers_probe_market_state

    nse_open, mcx_open = _movers_probe_market_state(_FIXTURE_NOW)
    assert mcx_open is True
    assert nse_open is False


# ---------------------------------------------------------------------------
# Cross-site agreement — all 6 sites must agree MCX is open at the fixture.
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_all_six_sites_agree_mcx_open():
    from backend.api.background import _perf_probe_open_segments
    from backend.api.routes.market import _compute_market_status
    from backend.api.routes.quote import _qt_is_seg_open
    from backend.api.routes.watchlist import _movers_probe_market_state
    from backend.api.routes import simulator as sim
    from backend.api import background as bg

    mcx_gate = {"name": "MCX", "hours_start": dtime(8, 0), "hours_end": dtime(23, 30),
                "holiday_exchange": "MCX"}
    nse_gate = {"name": "NON-MCX", "hours_start": dtime(8, 0), "hours_end": dtime(15, 30),
                "holiday_exchange": "NSE"}

    verdicts = {}
    verdicts["perf_probe"] = bool(
        {s["name"] for s in await _perf_probe_open_segments([mcx_gate, nse_gate], {}, _FIXTURE_NOW)}
        & {"MCX"}
    )
    # _watchdog_check_market_open calls timestamp_indian() directly
    # (background.py:5809) and has no `now=` parameter — without
    # patching THIS module's own reference, it evaluates against the
    # REAL wall clock at whatever moment the test happens to run,
    # disagreeing with every other (correctly fixture-patched) verdict
    # purely by coincidence of real time. Confirmed live: this test
    # failed for real around IST midnight, when MCX's actual real-time
    # state differs from the fixture's intended "evening holiday open"
    # scenario (2026-10-20 fix).
    # `_watchdog_check_market_open` also calls `_get_segments()` directly
    # (background.py:7472) with no override param — unlike every other
    # verdict in this test, which either receives gate dicts as plain
    # arguments or has `_get_segments` explicitly patched (see the
    # simulator verdict below, and the isolated sibling test
    # `test_watchdog_check_market_open_agrees` above). Without patching
    # it here too, this call falls through to the REAL `_get_segments()`,
    # whose return value depends on ambient process state (the
    # `exchange_clock` cache another test file may have warmed earlier
    # in the same pytest process) rather than this test's own fixture —
    # confirmed via full-suite run: this exact verdict flipped to False
    # while every other of the 6 sites (fed the fixture gates directly)
    # agreed True. Patching it closes that isolation gap.
    with patch("backend.api.background.timestamp_indian", return_value=_FIXTURE_NOW), \
         patch.object(bg, "_get_segments", return_value=[mcx_gate, nse_gate]):
        verdicts["watchdog"] = await bg._watchdog_check_market_open(
            holiday_cache={}, holiday_year_ref=[_FIXTURE_NOW.year],
            fetch_holidays=_fake_fetch_holidays,
        )
    with patch("backend.api.routes.market.timestamp_indian", return_value=_FIXTURE_NOW):
        verdicts["market_status"] = (await _compute_market_status()).mcx_open
    verdicts["quote_seg"] = _qt_is_seg_open(
        _commodity_seg(), "MCX", _FIXTURE_NOW, _fake_fetch_holidays,
    )
    with patch.object(bg, "_get_segments", return_value=[mcx_gate, nse_gate]), \
         patch("backend.shared.helpers.date_time_utils.timestamp_indian", return_value=_FIXTURE_NOW):
        verdicts["simulator"] = sim._markets_currently_open()
    verdicts["movers"] = _movers_probe_market_state(_FIXTURE_NOW)[1]

    assert all(verdicts.values()), f"all 6 sites must agree MCX is open: {verdicts}"


# ---------------------------------------------------------------------------
# Regression: gate-shaped sites (_perf_probe_open_segments,
# _watchdog_check_market_open, simulator's two functions) must use the
# GATE's OWN hours_start/hours_end (exchange_schedule-sourced, per-date-
# accurate — a future DST-adjusted MCX close or Muhurat override row is
# read from the SAME source) — NEVER the YAML's static `sessions` list,
# which would silently discard that per-date accuracy.
# ---------------------------------------------------------------------------

# A deliberately NON-standard gate window (not matching YAML's 09:00-23:30
# commodity default) — if any site silently substitutes the YAML sessions
# list, this window stops mattering and the assertions below fail.
_NONSTANDARD_MCX_GATE = {
    "name": "MCX", "hours_start": dtime(6, 0), "hours_end": dtime(22, 0),
    "holiday_exchange": "MCX",
}
# 05:45 IST — inside the gate's own 06:00-22:00 window? No — BEFORE it.
# Used to prove the gate's own hours (not YAML's 09:00 start) gate the result.
_BEFORE_GATE_OPEN = datetime(2026, 10, 21, 5, 45, tzinfo=IST)  # ordinary weekday, no holiday
_AFTER_GATE_OPEN = datetime(2026, 10, 21, 6, 30, tzinfo=IST)


@pytest.mark.asyncio
async def test_perf_probe_open_segments_uses_gate_own_hours_not_yaml():
    from backend.api.background import _perf_probe_open_segments

    # Before the gate's own 06:00 open (but after YAML's 09:00 default
    # would have mattered) — must read CLOSED only because of the gate's
    # own window, proving YAML sessions aren't silently substituted in.
    closed = await _perf_probe_open_segments([_NONSTANDARD_MCX_GATE], {}, _BEFORE_GATE_OPEN)
    assert closed == []

    opened = await _perf_probe_open_segments([_NONSTANDARD_MCX_GATE], {}, _AFTER_GATE_OPEN)
    assert len(opened) == 1


@pytest.mark.asyncio
async def test_watchdog_check_market_open_uses_gate_own_hours_not_yaml():
    from backend.api import background as bg

    with patch.object(bg, "timestamp_indian", return_value=_BEFORE_GATE_OPEN), \
         patch.object(bg, "_get_segments", return_value=[_NONSTANDARD_MCX_GATE]):
        closed = await bg._watchdog_check_market_open(
            holiday_cache={}, holiday_year_ref=[_BEFORE_GATE_OPEN.year],
            fetch_holidays=_fake_fetch_holidays,
        )
    assert closed is False

    with patch.object(bg, "timestamp_indian", return_value=_AFTER_GATE_OPEN), \
         patch.object(bg, "_get_segments", return_value=[_NONSTANDARD_MCX_GATE]):
        opened = await bg._watchdog_check_market_open(
            holiday_cache={}, holiday_year_ref=[_AFTER_GATE_OPEN.year],
            fetch_holidays=_fake_fetch_holidays,
        )
    assert opened is True


def test_simulator_markets_currently_open_uses_gate_own_hours_not_yaml():
    from backend.api.routes import simulator as sim
    from backend.api import background as bg

    with patch.object(bg, "_get_segments", return_value=[_NONSTANDARD_MCX_GATE]), \
         patch("backend.shared.helpers.date_time_utils.timestamp_indian", return_value=_BEFORE_GATE_OPEN):
        assert sim._markets_currently_open() is False

    with patch.object(bg, "_get_segments", return_value=[_NONSTANDARD_MCX_GATE]), \
         patch("backend.shared.helpers.date_time_utils.timestamp_indian", return_value=_AFTER_GATE_OPEN):
        assert sim._markets_currently_open() is True


def test_perf_probe_open_segments_source_never_passes_sessions_kwarg():
    """Source-level guard — the gate-shaped sites must never pass the
    bare `sessions=` kwarg to is_market_open (that would substitute the
    YAML's static window for the gate's own per-date-accurate one).
    Scoped with a word-boundary regex."""
    import inspect
    import re
    from backend.api import background as bg

    pattern = re.compile(r"(?<![A-Za-z_])sessions=")

    for fn in (bg._perf_probe_open_segments, bg._watchdog_check_market_open):
        src = inspect.getsource(fn)
        assert not pattern.search(src), (
            f"{fn.__name__} must not pass sessions= — it would override "
            f"the gate's own exchange_schedule-sourced hours_start/hours_end"
        )

    from backend.api.routes import simulator as sim
    for fn in (sim._market_hours_block_check, sim._markets_currently_open):
        src = inspect.getsource(fn)
        assert not pattern.search(src)


# ---------------------------------------------------------------------------
# D3 (2026-10-20) — `_ae_segment_flags` (the Phase-23 order/chase/basket/
# template-attach/agent market-open gate) now routes through
# `is_market_open()` with sessions=/evening_open_on_holidays= instead of a
# blind hours_start/hours_end comparison. Live incident: an MCX evening
# holiday session's ONLY path to ever read "open" was the live Kite
# bellwether probe fallback.
# ---------------------------------------------------------------------------


def test_ae_segment_flags_mcx_evening_holiday_open_without_probe():
    """MCX genuinely open in its evening (holiday) session must read open
    WITHOUT depending on the live Kite bellwether probe at all. The probe
    is mocked to raise AND call-counted — proving it's never consulted
    for this deterministic branch (the exact live-reported bug: the
    pre-fix code's ONLY path to "open" here was the probe)."""
    from backend.api.algo.agent_engine import _ae_segment_flags
    from backend.shared.helpers import market_probe

    def _boom(exchange):
        raise RuntimeError("probe must not be called for this deterministic path")

    with patch.object(market_probe, "probe_market_active", side_effect=_boom) as mock_probe:
        flags = _ae_segment_flags("commodity", _commodity_seg(), _FIXTURE_NOW)

    assert flags["mcx_open"] is True, flags
    assert mock_probe.call_count == 0, (
        "the evening-holiday-open verdict must never consult the probe"
    )


def test_ae_segment_flags_minutes_since_open_anchored_to_evening_not_window_start():
    """minutes_since_mcx_open must anchor to the 17:00 evening-open time,
    not the session window's 09:00 start — else it reports ~540 at 18:00
    instead of ~60 (the literal pre-fix defect named in the incident)."""
    from backend.api.algo.agent_engine import _ae_segment_flags

    flags = _ae_segment_flags("commodity", _commodity_seg(), _FIXTURE_NOW)
    assert flags["mcx_open"] is True
    mins = flags["minutes_since_mcx_open"]
    assert mins < 120, f"minutes_since_mcx_open should be ~60 (anchored to 17:00), got {mins}"
    assert mins == 60, f"expected exactly 60 minutes since 17:00 at 18:00 IST, got {mins}"


def test_ae_segment_flags_equity_holiday_unaffected():
    """Equity segment (evening_open_on_holidays=False) must stay closed
    on the same MCX-only holiday fixture — scope check, no cross-talk."""
    from backend.api.algo.agent_engine import _ae_segment_flags

    flags = _ae_segment_flags("equity", _equity_seg(), _FIXTURE_NOW)
    assert flags["nse_open"] is False
    assert flags["minutes_since_nse_open"] == 0


# ---------------------------------------------------------------------------
# D6 (2026-10-20) — `_ae_segment_flags` special-session-aware `_closed` /
# `minutes_since_*` fix. `is_open` (via `is_market_open()`) is already
# correct for all 3 cases below; only the matched-window / had-session-today
# bookkeeping was wrong.
# ---------------------------------------------------------------------------

# A plain weekday, not in the MCX-holiday fixture above (2026-10-22) and not
# an NSE holiday either — isolates these cases from the evening-holiday
# branch entirely.
_PLAIN_WEEKDAY = date(2026, 11, 5)


def test_ae_segment_flags_zero_width_override_reports_neither_open_nor_closed():
    """Case 1: an MCX evening-closed holiday (zero-width override row) at
    23:45 must report mcx_open=False AND mcx_closed=False — no session
    ran today at all, so neither flag should be True. Pre-fix:
    had_session_today derived from evening_open_on_holidays (True),
    wrongly reporting mcx_closed=True alongside mcx_open=False."""
    from backend.api.algo.agent_engine import _ae_segment_flags

    now = datetime(2026, 11, 5, 23, 45, tzinfo=IST)
    zero_width_row = [{"date": _PLAIN_WEEKDAY, "start": dtime(0, 0), "end": dtime(0, 0)}]

    with patch("backend.api.helpers.exchange_clock._CACHE",
               migrated({"MCX": zero_width_row})):
        flags = _ae_segment_flags("commodity", _commodity_seg(), now)

    assert flags["mcx_open"] is False
    assert flags["mcx_closed"] is False, (
        f"no session ran today (zero-width override) — neither flag "
        f"should be True, got {flags}"
    )


def test_ae_segment_flags_special_session_anchors_minutes_since_open_to_its_own_start():
    """Case 2: a Muhurat-style special session (18:15-19:15) on an
    otherwise normal weekday, checked at 18:30, must anchor
    minutes_since_nse_open to 18:15 (15 min), not the regular 09:15
    session start (~555 min)."""
    from backend.api.algo.agent_engine import _ae_segment_flags

    now = datetime(2026, 11, 5, 18, 30, tzinfo=IST)
    muhurat_row = [{"date": _PLAIN_WEEKDAY, "start": dtime(18, 15), "end": dtime(19, 15)}]

    with patch("backend.api.helpers.exchange_clock._CACHE",
               migrated({"NSE": muhurat_row})):
        flags = _ae_segment_flags("equity", _equity_seg(), now)

    assert flags["nse_open"] is True
    assert flags["minutes_since_nse_open"] == 15, (
        f"expected 15 (anchored to the override's own 18:15 start), "
        f"got {flags['minutes_since_nse_open']}"
    )


def test_ae_segment_flags_special_session_past_regular_close_not_double_flagged():
    """Case 3: a special session (16:00-19:00) on an otherwise normal
    weekday, checked at 18:30 (after the regular 15:30 close but still
    inside the override window), must report nse_open=True AND
    nse_closed=False — not both True simultaneously."""
    from backend.api.algo.agent_engine import _ae_segment_flags

    now = datetime(2026, 11, 5, 18, 30, tzinfo=IST)
    extended_row = [{"date": _PLAIN_WEEKDAY, "start": dtime(16, 0), "end": dtime(19, 0)}]

    with patch("backend.api.helpers.exchange_clock._CACHE",
               migrated({"NSE": extended_row})):
        flags = _ae_segment_flags("equity", _equity_seg(), now)

    assert flags["nse_open"] is True
    assert flags["nse_closed"] is False, (
        f"still inside the override window (ends 19:00) — nse_closed "
        f"must not also be True, got {flags}"
    )


def test_symbol_exchange_open_nco_mapped_to_commodity_segment():
    """`NCO` was missing from `_EXCHANGE_TO_SEGMENT` — `_segment_for_exchange`
    returned None for it, so `_symbol_exchange_open("NCO", ctx)` always
    returned False regardless of `ctx["mcx_open"]`, unconditionally
    rejecting every NCO order/basket/GTT-wing/chase as "market closed".
    Every other call site in the app (~25) already treats NCO identically
    to MCX — fixed by adding the mapping entry."""
    from backend.api.algo.agent_engine import _symbol_exchange_open

    assert _symbol_exchange_open("NCO", {"mcx_open": True, "nse_open": False}) is True
    assert _symbol_exchange_open("NCO", {"mcx_open": False, "nse_open": True}) is False
    # MCX itself must be unaffected by the fix.
    assert _symbol_exchange_open("MCX", {"mcx_open": True, "nse_open": False}) is True




# ---------------------------------------------------------------------------
# D3 Step 3 — ticket-placement 409 message mentions the evening-session
# override for segments configured with evening_open_on_holidays=True.
# ---------------------------------------------------------------------------


def test_ticket_closed_market_detail_mentions_evening_session_for_mcx():
    from backend.api.routes.orders_place import _ticket_closed_market_detail

    msg = _ticket_closed_market_detail("MCX", "CRUDEOILM26NOVFUT")
    assert "MCX" in msg
    assert "evening" in msg.lower(), f"MCX detail should mention its evening session: {msg}"


def test_ticket_closed_market_detail_equity_has_no_evening_mention():
    from backend.api.routes.orders_place import _ticket_closed_market_detail

    msg = _ticket_closed_market_detail("NSE", "RELIANCE")
    assert "NSE" in msg
    assert "evening" not in msg.lower(), f"NSE (no evening override) should not mention it: {msg}"


def test_ticket_closed_market_detail_stays_reasonably_short():
    from backend.api.routes.orders_place import _ticket_closed_market_detail

    msg = _ticket_closed_market_detail("MCX", "CRUDEOILM26NOVFUT")
    assert len(msg) < 200, f"detail message should stay short, got {len(msg)} chars: {msg}"
