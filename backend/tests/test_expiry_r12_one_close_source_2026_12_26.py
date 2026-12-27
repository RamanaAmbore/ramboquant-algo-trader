"""#110 R12 (#98): one special-session source for the expiry close.

The hold deadline, the cycle trigger, the dead-man check, the terminal check,
the rejection-hold deadline and the readiness window all resolve the session
through `expiry_cycle_offsets` (`exchange_schedule` date override first, the
regular DST-aware session otherwise). Characterised first: the hold deadline
spelled the override-or-regular rule inline and the readiness window ignored
an override.
"""
import inspect
import re
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from zoneinfo import ZoneInfo

from backend.api.algo import chase as _chase  # noqa: F401  (import order)
from backend.api.algo import expiry, expiry_cycle_offsets as eo, expiry_cycle_trigger as trig
from backend.api.algo import expiry_deadman, expiry_readiness, expiry_terminal_check, order_release

IST = ZoneInfo("Asia/Kolkata")
DAY = date(2026, 12, 29)
ALGO = Path(expiry.__file__).parent


def _override(open_t=time(18, 0), close_t=time(19, 15), is_open=True, day=DAY):
    return SimpleNamespace(date=day, is_open=is_open, open_time=open_t, close_time=close_t)


def _special(rows):
    return patch.multiple("backend.api.helpers.exchange_clock",
                          _exchange_to_gate=lambda x: "MCX",
                          _effective_gate_rows_for_date=lambda gate, day: rows)


def test_an_override_row_wins_for_the_close_and_the_open():
    with _special([_override()]):
        assert eo.resolved_close_utc("MCX", DAY) == \
            datetime(2026, 12, 29, 19, 15, tzinfo=IST).astimezone(timezone.utc)
        assert eo.resolved_close_utc("MCX", DAY, regular=lambda: "never used") == \
            eo.special_session_close_utc("MCX", DAY)
        assert eo.resolved_open_time("MCX", DAY) == time(18, 0)
        assert expiry_readiness._mcx_open_time(DAY) == time(18, 0)


def test_without_an_override_the_regular_session_is_used():
    regular = datetime(2026, 12, 29, 23, 55, tzinfo=IST).astimezone(timezone.utc)
    for rows in ([], [_override(is_open=False)], [SimpleNamespace(date=None, is_open=True,
                                                                 open_time=time(9), close_time=time(23, 30))]):
        with _special(rows):
            assert eo.resolved_close_utc("MCX", DAY, regular=lambda: regular) == regular
            with patch("backend.api.algo.expiry._resolve_exchange_close_utc",
                       return_value=regular) as impl:
                assert eo.resolved_close_utc("MCX", DAY) == regular
                impl.assert_called_once_with("MCX", DAY)
            from backend.shared.helpers.date_time_utils import _widest_market_window
            assert eo.resolved_open_time("MCX", DAY) == _widest_market_window(DAY)[0]


def test_a_failing_schedule_lookup_falls_back_to_the_regular_session():
    with patch("backend.api.helpers.exchange_clock._exchange_to_gate",
               side_effect=RuntimeError("cache cold")):
        assert eo.special_session_close_utc("MCX", DAY) is None
        assert eo.resolved_close_utc("MCX", DAY, regular=lambda: "regular") == "regular"


def test_every_expiry_check_moves_with_the_override():
    with _special([_override()]):
        close = eo.resolved_close_utc("MCX", DAY)
        assert expiry._resolve_exchange_close_utc("MCX", DAY) == close        # rejection-hold deadline
        now = close - timedelta(minutes=9)
        assert expiry_terminal_check.phase_for(now, eo.resolved_close_utc("MCX", DAY)) == "urgent"


def test_consumers_read_the_one_helper():
    hold = inspect.getsource(expiry.ExpiryEngine._staged_hold_terms)
    assert "close_time = resolved_close_utc(" in hold and "special_session_close_utc(" not in hold
    for fn in (trig.expiry_cycle_trigger_once, expiry_deadman.expiry_deadman_check_once,
               expiry_terminal_check.expiry_terminal_check_once):
        assert "resolved_close_utc as close_resolver" in inspect.getsource(fn)
    assert "resolved_open_time" in inspect.getsource(expiry_readiness._mcx_open_time)
    assert "_resolve_exchange_close_utc(exchange)" in inspect.getsource(order_release._chase_released)


def test_no_other_module_reads_the_special_session_rows_for_the_close():
    """SSOT guard: a new expiry module must not spell its own override lookup."""
    allowed = {"expiry_cycle_offsets.py", "expiry.py"}
    pat = re.compile(r"special_session_close_utc\(|_effective_gate_rows_for_date\(")
    hits = sorted(p.name for p in ALGO.glob("expiry*.py")
                  if p.name not in allowed and pat.search(p.read_text()))
    assert hits == []
