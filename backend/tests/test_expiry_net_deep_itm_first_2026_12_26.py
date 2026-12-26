"""#124 (MCX expiry audit G16): netting pairs the DEEP in-the-money legs first,
so the residual left to close is the shallower set.

Each fixture is first run under the old |theta| DESC key (characterisation:
the deep leg was the one left over), then under the shipped depth key.
"""

from datetime import date
from unittest.mock import patch

import pytest

import backend.api.algo.expiry as expiry
from backend.api.algo.expiry import ExpiryEngine, FuturePosition, OptionPosition, _best_opt_partner
from backend.api.algo.expiry_net_priority import itm_depth, net_priority

SPOT = 100000.0


def _opt(strike, typ, qty, theta, moneyness="ITM", spot=SPOT):
    return OptionPosition(
        account="ZX0000", tradingsymbol=f"GOLDM26DEC{int(strike)}{typ}", exchange="MCX",
        instrument_type=typ, underlying="GOLDM", strike=float(strike), expiry=date(2026, 12, 31),
        quantity=qty, product="NRML", ltp=1.0, underlying_ltp=spot, moneyness=moneyness, theta=theta)


def _net(options, futures=()):
    ExpiryEngine._net_commodity_group(None, options, list(futures))
    return {int(o.strike): o.residual_qty for o in options}


def _old_theta_key(o, qty=None):
    return (abs(o.theta or 0.0),)


def _walk_fixture():
    # two long CEs compete for one short CE; theta is largest near the money
    return [_opt(90000, "CE", 1, -1.0), _opt(98000, "CE", 1, -9.0), _opt(95000, "CE", -1, -5.0)]


def _partner_fixture():
    # one deep short CE, two long CE partners (one deep, one shallow)
    return [_opt(90000, "CE", -1, -1.0), _opt(92000, "CE", 1, -2.0), _opt(99000, "CE", 1, -9.0)]


def test_characterise_old_theta_order_left_the_deep_leg_open():
    with patch.object(expiry, "net_priority", _old_theta_key):
        assert _net(_walk_fixture()) == {90000: 1, 98000: 0, 95000: 0}
        assert _net(_partner_fixture()) == {90000: 0, 92000: 1, 99000: 0}


def test_walk_order_nets_the_deep_leg_and_leaves_the_shallow_one():
    assert _net(_walk_fixture()) == {90000: 0, 98000: 1, 95000: 0}


def test_partner_choice_prefers_the_deeper_partner():
    assert _net(_partner_fixture()) == {90000: 0, 92000: 0, 99000: 1}


def test_ladder_residual_is_the_shallowest_set():
    opts = [_opt(k, "CE", 1, -t) for k, t in ((88000, 1), (91000, 2), (94000, 4), (97000, 7), (99000, 9))]
    opts += [_opt(93000, "CE", -1, -3.0), _opt(96000, "CE", -1, -6.0), _opt(89000, "CE", -1, -1.5)]
    res = _net(opts)
    assert {k for k, v in res.items() if v != 0} == {97000, 99000}   # the two shallowest longs
    assert all(v == 1 for k, v in res.items() if v != 0)


def test_put_depth_is_measured_from_the_put_side():
    # long PE deep (strike far above spot) and shallow, one short PE
    opts = [_opt(110000, "PE", 1, -1.0), _opt(101000, "PE", 1, -9.0), _opt(105000, "PE", -1, -5.0)]
    assert _net(opts) == {110000: 0, 101000: 1, 105000: 0}


def test_depth_is_normalised_by_strike_and_sign_blind():
    assert itm_depth(_opt(90000, "CE", 1, 0)) == pytest.approx(10000 / 90000)
    assert itm_depth(_opt(90000, "CE", -1, 0)) == itm_depth(_opt(90000, "CE", 1, 0))
    assert itm_depth(_opt(110000, "PE", 1, 0)) == pytest.approx(10000 / 110000)
    assert itm_depth(_opt(110000, "CE", 1, 0)) < 0                      # OTM sorts after ITM
    assert itm_depth(_opt(90000, "CE", 1, 0, spot=0.0)) < itm_depth(_opt(150000, "CE", 1, 0))


def test_ties_break_on_theta_then_quantity():
    a, b = _opt(95000, "CE", 1, -2.0), _opt(95000, "CE", 1, -5.0)
    assert net_priority(b) > net_priority(a)
    c, d = _opt(95000, "CE", 2, -2.0), _opt(95000, "CE", 5, -2.0)
    assert net_priority(d) > net_priority(c)
    assert net_priority(c, qty=9) > net_priority(d)                     # remaining qty wins over position qty


def test_pair_rules_and_ntm_exclusion_are_unchanged():
    # same type same sign is never a pair
    assert _net([_opt(90000, "CE", 1, -1.0), _opt(95000, "CE", 1, -5.0)]) == {90000: 1, 95000: 1}
    # rule 3: long CE + long PE
    assert _net([_opt(90000, "CE", 1, -1.0), _opt(110000, "PE", 1, -1.0)]) == {90000: 0, 110000: 0}
    # an NTM leg never nets a different contract, from either side
    ntm = [_opt(90000, "CE", 1, -1.0), _opt(99900, "CE", -1, -9.0, moneyness="NTM")]
    assert _net(ntm) == {90000: 1, 99900: -1}
    # ... but its own mirror contract still nets
    same = [_opt(99900, "CE", 1, -9.0, moneyness="NTM"), _opt(99900, "CE", -1, -9.0, moneyness="NTM")]
    a, b = same
    ExpiryEngine._net_commodity_group(None, same, [])
    assert (a.residual_qty, b.residual_qty) == (0, 0)


def test_best_opt_partner_contract_when_no_partner():
    a = _opt(90000, "CE", 1, -1.0)
    assert _best_opt_partner(a, [a], {id(a): 1}) == (None, -1.0)
    b = _opt(95000, "CE", -1, -5.0)
    assert _best_opt_partner(a, [a, b], {id(a): 1, id(b): -1}) == (b, 5.0)


def test_futures_offset_still_applies_when_no_option_partner():
    fut = FuturePosition.__new__(FuturePosition)
    fut.quantity = -1
    a = _opt(90000, "CE", 1, -1.0)
    with patch.object(expiry, "_best_fut_partner", return_value=(fut, 1.0)):
        ExpiryEngine._net_commodity_group(None, [a], [fut])
    assert a.residual_qty == 0
