"""MCX per-leg scale_ratio: a leg whose scaling future IS the spot anchor
contract gets exactly 1.0 (cached future price vs live S must not drift).
"""
from __future__ import annotations

import asyncio
import time

import pytest

from backend.api.routes import options as opt
from backend.api.routes.options import (
    StrategyLeg, StrategyRequest, _strategy_mcx_scale_ratios,
    _strategy_validate_and_parse,
)
from backend.api.routes.options_strategy_helpers import _mcx_leg_scale_ratio

FUT = "CRUDEOIL27JANFUT"
LEG = "CRUDEOIL27JAN5000CE"


@pytest.fixture(autouse=True)
def _clean_cache():
    opt._MCX_FUT_CACHE.clear()
    yield
    opt._MCX_FUT_CACHE.clear()


def _run(anchor, *, S=5010.0, cached=5000.0, underlying="CRUDEOIL", kwargs=None):
    req = StrategyRequest(legs=[StrategyLeg(symbol=LEG, qty=-1, ltp=10.0,
                                            expiry="2027-01-19")])
    parsed = _strategy_validate_and_parse(req)
    opt._mcx_fut_cache_put(underlying, 2027, 1, FUT, cached)
    extra = {} if anchor is None and kwargs is None else {"anchor_contract": anchor}
    return asyncio.run(_strategy_mcx_scale_ratios(
        req, parsed, underlying, S, object(), **extra))


def test_drift_reproduced_without_anchor():
    # Old behaviour: cached 5000 / live 5010 != 1 for the very anchor contract.
    assert _run(None)[LEG] == pytest.approx(5000.0 / 5010.0)


def test_same_contract_is_exactly_one_regardless_of_cache():
    for cached in (4000.0, 5000.0, 5010.0, 6100.0):
        assert _run(FUT, cached=cached)[LEG] == 1.0


@pytest.mark.parametrize("anchor", [
    "MCX:CRUDEOIL27JANFUT", "  crudeoil27janfut ", "mcx:CrudeOil27JanFut\n", FUT.lower(),
])
def test_anchor_variants_match(anchor):
    assert _run(anchor)[LEG] == 1.0


def test_different_contract_unchanged():
    assert _run("CRUDEOIL27FEBFUT")[LEG] == pytest.approx(5000.0 / 5010.0)


def test_no_anchor_old_behaviour():
    assert _run(None)[LEG] == pytest.approx(5000.0 / 5010.0)
    assert _run("")[LEG] == pytest.approx(5000.0 / 5010.0)


def test_nonpositive_spot_fallback_unchanged():
    assert _run(FUT, S=0.0) == {}


def test_nonpositive_leg_price_still_one():
    assert _mcx_leg_scale_ratio(FUT, 0.0, 5010.0, None) == 1.0
    assert _mcx_leg_scale_ratio("X", -1.0, 5010.0, "Y") == 1.0


def test_helper_unit():
    assert _mcx_leg_scale_ratio("MCX:A", 99.0, 10.0, " a ") == 1.0
    assert _mcx_leg_scale_ratio("A", 99.0, 10.0, "B") == pytest.approx(9.9)
    assert _mcx_leg_scale_ratio("A", 99.0, 10.0, None) == pytest.approx(9.9)


def test_non_mcx_never_calls_scale_ratios():
    import inspect
    src = inspect.getsource(opt.OptionsController._strategy_analytics_impl)
    assert "if _is_commodity:" in src and "anchor_contract=_spot_anchor" in src
