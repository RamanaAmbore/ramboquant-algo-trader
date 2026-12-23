"""Breakevens must not drift with spot (idea from PR #19).

The strategy-analytics breakevens used to be linear-interpolated on a
spot-centred 51-point grid; a zero that sits in a cell holding a strike
kink moved with every spot tick. They are now root-found on the exact
expiry P&L function.
"""
import pytest

from backend.api.algo.derivatives import (
    find_breakevens, multileg_breakevens, multileg_payoff_curve,
)


def _call(strike, qty, px, **kw):
    return dict(kind="opt", strike=float(strike), opt_type="CE", qty=qty,
                entry_price=float(px), T_years=0.05, sigma=0.2, **kw)


def _put(strike, qty, px, **kw):
    return dict(kind="opt", strike=float(strike), opt_type="PE", qty=qty,
                entry_price=float(px), T_years=0.05, sigma=0.2, **kw)


SPOTS = (119000.0, 119500.0, 120000.0, 120300.0, 121000.0)


def test_grid_interpolation_drifts_on_this_geometry():
    # Documents the defect: the curve-based helper moves with spot.
    legs = [_call(120000, 1, 100)]
    seen = {tuple(find_breakevens(multileg_payoff_curve(
        legs, S=S, span_pct=0.05, points=51, eval_T=0.05))) for S in SPOTS}
    assert len(seen) > 1


def test_long_call_be_exact_and_spot_stable():
    legs = [_call(120000, 1, 100)]
    for S in SPOTS:
        assert multileg_breakevens(legs, S=S, span_pct=0.05, eval_T=0.05) \
            == [pytest.approx(120100.0, abs=1e-6)]


def test_long_put_be_exact():
    legs = [_put(120000, 1, 100)]
    for S in (119000.0, 120000.0, 120900.0):
        assert multileg_breakevens(legs, S=S, span_pct=0.05, eval_T=0.05) \
            == [pytest.approx(119900.0, abs=1e-6)]


def test_iron_condor_two_bes_stable():
    legs = [_put(118000, 1, 50), _put(119000, -1, 300),
            _call(121000, -1, 300), _call(122000, 1, 50)]
    # net credit 500 -> BEs 118500 and 121500
    for S in (119800.0, 120000.0, 120400.0):
        be = multileg_breakevens(legs, S=S, span_pct=0.05, eval_T=0.05)
        assert be == [pytest.approx(118500.0, abs=1e-6),
                      pytest.approx(121500.0, abs=1e-6)]


def test_mcx_scale_ratio_moves_kink():
    # leg priced at S*scale; kink sits at K/scale in chart-spot space.
    legs = [_call(120000, 1, 100, scale_ratio=1.01)]
    be = multileg_breakevens(legs, S=118500.0, span_pct=0.05, eval_T=0.05)
    assert be == [pytest.approx(120100.0 / 1.01, abs=0.01)]


def test_future_and_no_crossing():
    fut = dict(kind="fut", qty=1, entry_price=100.0)
    assert multileg_breakevens([fut], S=100.0, span_pct=0.05, eval_T=None) \
        == [pytest.approx(100.0, abs=1e-6)]
    assert multileg_breakevens([], S=100.0, span_pct=0.05, eval_T=None) == []
    # call spread always profitable inside window -> no BE
    legs = [_call(100, 1, 1), _call(200, -1, 1)]
    assert multileg_breakevens(legs, S=150.0, span_pct=0.02, eval_T=0.05) == []
