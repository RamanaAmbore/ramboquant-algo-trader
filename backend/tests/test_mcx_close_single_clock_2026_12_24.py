"""One MCX close clock (#25 OBS-01): every former 23:30 literal follows
the exchange_schedule MCX row, falling back to the DST rule (23:30 in US
daylight saving, 23:55 otherwise), never a bare 23:30."""
from datetime import date, datetime, time, timedelta
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from backend.shared.helpers import date_time_utils as dtu

WINTER = date(2026, 12, 23)
SUMMER = date(2026, 7, 15)


def _row(close):
    return SimpleNamespace(gate="MCX", date=None, close_time=close, snapshot_time=None)


@pytest.mark.parametrize("d,expected", [(WINTER, time(23, 55)), (SUMMER, time(23, 30))])
def test_rule_and_resolver_agree_without_a_row(d, expected):
    assert dtu.mcx_dst_rule_close_time(d) == expected
    with patch("backend.api.helpers.exchange_clock._CACHE", []):
        assert dtu.mcx_close_time(d) == expected


def test_resolver_follows_the_schedule_row():
    from backend.api.helpers import exchange_clock as ec
    with patch.object(ec, "_CACHE", [_row(time(23, 40))]), \
         patch.object(ec, "_effective_gate_rows_for_date", return_value=[_row(time(23, 40))]):
        assert dtu.mcx_close_time(WINTER) == time(23, 40)


@pytest.mark.parametrize("d,expected", [(WINTER, time(23, 55)), (SUMMER, time(23, 30))])
def test_widest_window_ends_at_the_mcx_close(d, expected):
    with patch("backend.api.helpers.exchange_clock._CACHE", []):
        assert dtu._widest_market_window(d) == (time(9, 0), expected)


def test_probe_window_covers_winter_23_40():
    """GAP-78: the holiday probe was suppressed 23:30-23:55 in winter."""
    now = datetime(2026, 12, 23, 23, 40)
    with patch("backend.api.helpers.exchange_clock._CACHE", []), \
         patch("backend.shared.helpers.market_probe.probe_market_active", return_value=True):
        # Wednesday-ish: force the calendar-closed branch with a holiday set
        assert dtu.is_trading_day(WINTER, holiday_set={WINTER}, exchange="MCX", now=now) is True


@pytest.mark.parametrize("d,expected", [(WINTER, time(23, 55)), (SUMMER, time(23, 30))])
def test_calendar_gate_default_close_is_the_rule(d, expected):
    from backend.brokers.service import calendar_gate as cg
    assert cg._mcx_gate_default_close(d) == expected
    assert not hasattr(cg, "_MCX_GATE_DEFAULT_CLOSE")


def test_get_nearest_time_default_window_end_follows_close():
    from backend.shared.helpers import utils
    fake = datetime(2026, 12, 23, 23, 50, tzinfo=dtu.ZoneInfo("Asia/Kolkata"))
    with patch.object(utils, "timestamp_indian", return_value=fake), \
         patch("backend.api.helpers.exchange_clock._CACHE", []):
        # 23:50 is inside the winter window (to 23:55): rounded label, not the
        # fixed-23:30 fallback label.
        assert utils.get_nearest_time(interval=10).endswith("23:50")


@pytest.mark.parametrize("raw", ["auto", "", "23:35"])
def test_visitor_report_clock_auto(raw):
    from backend.shared.helpers.date_time_utils import mcx_report_clock as _visitor_report_clock
    with patch("backend.api.helpers.exchange_clock._CACHE", []):   # hermetic: no schedule row from an earlier test
        assert _visitor_report_clock(raw, WINTER) == (0, 0)
        assert _visitor_report_clock(raw, SUMMER) == (23, 35)


def test_visitor_report_clock_explicit_and_invalid():
    from backend.shared.helpers.date_time_utils import mcx_report_clock as _visitor_report_clock
    assert _visitor_report_clock("17:00", WINTER) == (17, 0)
    with pytest.raises(ValueError):
        _visitor_report_clock("25:00", WINTER)


def test_market_status_fallback_close_follows_clock():
    from backend.api.background_tasks import market_status as ms
    with patch("backend.api.helpers.exchange_clock._CACHE", []), \
         patch.object(dtu, "mcx_close_time", return_value=time(23, 55)):
        segs = ms._get_segments()
    assert next(s for s in segs if s["name"] == "MCX")["hours_end"] == time(23, 55)


def test_session_cycle_last_resort_is_the_rule():
    from backend.api.background_tasks import session_cycle as sc
    with patch("backend.api.helpers.exchange_clock._effective_gate_rows", side_effect=RuntimeError), \
         patch("backend.api.algo.derivatives.mcx_non_agri_close_time", side_effect=RuntimeError):
        assert sc._ticker_window_end(WINTER) == time(23, 55)
        assert sc._ticker_window_end(SUMMER) == time(23, 30)


@pytest.mark.parametrize("d,expected", [(WINTER, time(23, 55)), (SUMMER, time(23, 30))])
def test_expiry_default_close_is_dst_aware(d, expected):
    from backend.api.algo import expiry
    with patch("backend.api.helpers.exchange_clock._CACHE", []), \
         patch.object(expiry, "config", {"market_segments": {}}):
        assert expiry._resolve_segment_close_times(d) == (time(15, 30), expected)
