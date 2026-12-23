"""Positions-row LTP fallback in `_strategy_resolve_option_ltp` (idea from PR #22)."""

from __future__ import annotations

from unittest.mock import patch

import pytest

from backend.api.routes import options as _options_mod
from backend.api.routes.options import (
    StrategyLeg,
    StrategyRequest,
    _strategy_resolve_option_ltp,
)


# ── resolve_option_ltp: positions-row LTP between quote and avg_cost ──
# Issue seen on a short MCX call (idea from PR #22): with no broker quote
# the leg was priced at its entry premium (`avg_cost`), so IV was
# calibrated to the wrong price and the today-curve offset pushed a short
# leg's P&L above its max premium. Order under test:
#   override `ltp` -> broker quote -> `fallback_ltp` -> avg_cost -> estimate.

_PF_SYM = "GOLDM26DEC140000CE"
_PF_PARSED = {"strike": 140000.0, "opt_type": "CE"}


def _pf_resolve(leg, quote_resp=None):
    return _strategy_resolve_option_ltp(
        leg, _PF_SYM, _PF_PARSED, quote_resp or {},
        S_leg=135000.0, T_yrs=0.05, is_mcx=True,
    )


def test_fallback_ltp_beats_avg_cost_when_quote_missing():
    leg = StrategyLeg(symbol=_PF_SYM, qty=-40, avg_cost=314.5, fallback_ltp=40.5)
    assert _pf_resolve(leg) == (40.5, "position")


def test_broker_quote_beats_fallback_ltp():
    leg = StrategyLeg(symbol=_PF_SYM, qty=-40, avg_cost=314.5, fallback_ltp=40.5)
    with patch.object(_options_mod, "option_quote_key", return_value="MCX:" + _PF_SYM):
        ltp, src = _pf_resolve(leg, {"MCX:" + _PF_SYM: {"last_price": 42.0}})
    assert (ltp, src) == (42.0, "live")


def test_override_ltp_beats_fallback_ltp():
    leg = StrategyLeg(symbol=_PF_SYM, qty=-40, ltp=50.0, fallback_ltp=40.5)
    assert _pf_resolve(leg) == (50.0, "override")


@pytest.mark.parametrize("bad", [None, 0.0, -1.0])
def test_non_positive_fallback_ltp_falls_through_to_avg_cost(bad):
    leg = StrategyLeg(symbol=_PF_SYM, qty=-40, avg_cost=314.5, fallback_ltp=bad)
    assert _pf_resolve(leg) == (314.5, "avg_cost")


def test_cache_key_ignores_fallback_ltp():
    a = StrategyRequest(legs=[StrategyLeg(symbol=_PF_SYM, qty=-40, fallback_ltp=40.5)])
    b = StrategyRequest(legs=[StrategyLeg(symbol=_PF_SYM, qty=-40, fallback_ltp=41.0)])
    assert _options_mod._strategy_cache_key(a) == _options_mod._strategy_cache_key(b)
