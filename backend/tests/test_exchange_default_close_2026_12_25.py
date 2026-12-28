"""GAP-80/#39: close-time readers use the exchange_schedule default row, YAML is the
cold-cache fallback. Equivalence matrix old(YAML) vs new across cold/warm cache, weekday,
weekend, holiday-override, special-session and winter-DST dates."""
from __future__ import annotations

from datetime import date, time
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from backend.api.helpers import exchange_clock as ec
from backend.api.helpers.exchange_default_close import default_close_time
from backend.shared.helpers import date_time_utils as dtu

NON_MCX = ["NSE", "BSE", "NFO", "BFO", "CDS"]


def _row(gate, exchanges, close, d=None, open_=time(8, 0)):
    return SimpleNamespace(gate=gate, exchanges=exchanges, date=d, open_time=open_, close_time=close,
                           weekdays=[0, 1, 2, 3, 4])


def _seed(non_mcx_close=time(15, 30), extra=()):
    return [_row("NON-MCX", NON_MCX, non_mcx_close), _row("MCX", ["MCX"], time(23, 30)), *extra]


DATES = [date(2026, 12, 21),   # weekday
         date(2026, 12, 26),   # weekend
         date(2026, 12, 25),   # holiday-ish
         date(2026, 11, 8),    # special-session style Sunday
         date(2026, 12, 1)]    # US winter (MCX 23:55)


@pytest.fixture(autouse=True)
def _clean():
    dtu.clear_close_time_cache()
    yield
    dtu.clear_close_time_cache()


def _old(exch, d):
    with patch.object(ec, "_CACHE", []):
        dtu.clear_close_time_cache()
        return dtu.close_time_for_exchange(exch, d)


@pytest.mark.parametrize("d", DATES)
@pytest.mark.parametrize("exch", NON_MCX + ["MCX", "NCO", "BCD"])
def test_warm_seed_equals_cold_yaml(exch, d):
    cold = _old(exch, d)
    dtu.clear_close_time_cache()
    with patch.object(ec, "_CACHE", _seed()):
        assert dtu.close_time_for_exchange(exch, d) == cold


@pytest.mark.parametrize("exch", ["NSE", "BSE"])
def test_edited_default_row_is_the_new_source(exch):
    with patch.object(ec, "_CACHE", _seed(time(15, 0))):
        assert dtu.close_time_for_exchange(exch, date(2026, 12, 21)) == (15, 0)
        assert dtu.close_time_for_exchange("CDS", date(2026, 12, 21)) == (17, 0)  # #142


@pytest.mark.parametrize("exch", ["NFO", "BFO"])
def test_fo_close_comes_from_derivatives_hours_not_the_cash_row(exch):
    with patch.object(ec, "_CACHE", _seed(time(15, 0))):  # #140
        assert dtu.close_time_for_exchange(exch, date(2026, 12, 21)) == (15, 45)


def test_mcx_keeps_the_dst_rule_regardless_of_row():
    with patch.object(ec, "_CACHE", _seed()):
        assert dtu.close_time_for_exchange("MCX", date(2026, 12, 1)) == (23, 55)
        assert dtu.close_time_for_exchange("MCX", date(2026, 7, 1)) == (23, 30)


def test_override_rows_never_change_default_close():
    ov = _row("NON-MCX", ["NSE"], time(19, 15), d=date(2026, 12, 21), open_=time(18, 15))
    holiday = _row("NON-MCX", NON_MCX, None, d=date(2026, 12, 25), open_=None)
    with patch.object(ec, "_CACHE", _seed(extra=(ov, holiday))):
        assert default_close_time("NSE") == time(15, 30)


def test_cold_cache_and_no_gate_return_none():
    with patch.object(ec, "_CACHE", []):
        assert default_close_time("NSE") is None
    with patch.object(ec, "_CACHE", _seed()):
        assert default_close_time("BCD") is None and default_close_time("") is None


def test_helper_never_raises():
    with patch.object(ec, "_CACHE", [object()]):
        assert default_close_time("NSE") is None


def test_expiry_equity_close_follows_row_and_falls_back():
    import backend.api.algo.expiry as ex
    d = date(2026, 12, 21)
    with patch.object(ec, "_CACHE", []):
        cold = ex._resolve_segment_close_times(d)
    assert cold[0] == time(15, 30)
    with patch.object(ec, "_CACHE", _seed()):
        assert ex._resolve_segment_close_times(d) == cold
    with patch.object(ec, "_CACHE", _seed(time(15, 10))):
        e, m = ex._resolve_segment_close_times(d)
        assert e == time(15, 10) and m == cold[1]
