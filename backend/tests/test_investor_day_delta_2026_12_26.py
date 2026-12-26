"""#77 DRV-20: one LP day-delta formula; characterised against the old inline copies."""
import asyncio
from datetime import date
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from backend.api.algo.investor_day_delta import day_delta_vs_prior
from backend.api.algo.investor_units import slice_value


def _ev(uid, units, d):
    e = MagicMock()
    e.user_id, e.units_delta, e.event_date, e.event_type, e.amount = uid, units, d, "subscription", 0
    return e


EVENTS = [_ev(1, 10.0, date(2026, 1, 1)), _ev(2, 30.0, date(2026, 1, 1)), _ev(1, 5.0, date(2026, 6, 1))]
PRIOR = SimpleNamespace(nav=800000.0, as_of_date=date(2026, 12, 24))


def _legacy(user_id, all_events, share_now, prior):
    ue = [e for e in all_events if e.user_id == user_id]
    pv, _ = slice_value(ue, all_events, float(prior.nav), as_of=prior.as_of_date)
    d = share_now - pv
    return d, (d / pv if pv else None)


@pytest.mark.parametrize("uid,share", [(1, 330000.0), (2, 600000.0), (3, 0.0)])
def test_matches_legacy_formula(uid, share):
    assert day_delta_vs_prior(uid, EVENTS, share, PRIOR) == _legacy(uid, EVENTS, share, PRIOR)


def test_zero_prior_gives_none_pct():
    assert day_delta_vs_prior(3, EVENTS, 10.0, PRIOR) == (10.0, None)


def test_routes_delegate():
    from backend.api.routes import nav, investor
    u = SimpleNamespace(id=1)
    now = {"nav_share": 330000.0}
    exp = _legacy(1, EVENTS, 330000.0, PRIOR)
    assert asyncio.run(nav._compute_day_delta_share([None, PRIOR], u, EVENTS, now)) == exp
    assert asyncio.run(nav._compute_day_delta_share([None], u, EVENTS, now)) == (None, None)
    assert asyncio.run(investor._compute_portal_day_delta(None, u, EVENTS, now, PRIOR)) == exp
