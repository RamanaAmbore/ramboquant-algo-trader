"""price_estimated on the NAV figure surfaces (GAP-06/62).

`/api/auth/firm-nav` (public) and `/api/nav/by-account` (rows + TOTAL) carry
the same flag NavRow derives from the ESTIMATED marker, through one helper.
"""
from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.api.algo.nav_estimated import any_estimated
from backend.api.routes import auth as auth_mod
from backend.api.routes.nav import NavController, _nav_build_account_rows, _nav_build_total_row

_EST = "ESTIMATED: holdings batch is from session 2026-12-18, older than the last trading session"
_BY = {"A1": {"nav": 10.0}, "B2": {"nav": 5.0}}


def test_helper_markers():
    assert any_estimated([_EST]) is True
    assert any_estimated(["x", _EST]) is True
    assert any_estimated(["holdings_snapshot: no snapshot available"]) is False
    assert any_estimated([]) is False
    assert any_estimated(None) is False
    assert any_estimated([None, 5]) is False


def test_rows_and_total_flag():
    rows = _nav_build_account_rows(_BY, True, True)
    assert all(r.price_estimated for r in rows)
    assert _nav_build_total_row(rows).price_estimated is True
    clean = _nav_build_account_rows(_BY, True)
    assert not any(r.price_estimated for r in clean)
    assert _nav_build_total_row(clean).price_estimated is False


def _req():
    r = MagicMock()
    r.state.token_payload = {}
    r.headers = {}
    return r


@pytest.mark.asyncio
@pytest.mark.parametrize("errors,expected", [([_EST], True), ([], False)])
async def test_by_account_route(errors, expected):
    snap = {"nav": 15.0, "errors": errors, "by_account": _BY}
    with patch("backend.api.algo.nav.compute_firm_nav", AsyncMock(return_value=snap)), \
         patch("backend.api.auth_guard.should_mask_accounts", return_value=False), \
         patch("backend.api.routes.nav._nav_scoped_accounts", AsyncMock(side_effect=lambda r, b: b)):
        resp = await NavController.nav_by_account.fn(
            self=None, request=_req())
    assert resp.total.price_estimated is expected
    assert all(r.price_estimated is expected for r in resp.rows)


@pytest.mark.asyncio
@pytest.mark.parametrize("errors,expected", [([_EST], True), ([], False)])
async def test_firm_nav_public_flag(errors, expected):
    auth_mod._NAV_CACHE.update(ts=0.0, value=None)
    snap = {"nav": 100.0, "errors": errors, "understated": []}
    with patch("backend.api.algo.nav.compute_firm_nav", AsyncMock(return_value=snap)), \
         patch("backend.api.helpers.snapshot_gate._any_segment_open", return_value=False), \
         patch.object(auth_mod, "_auth_nav_closed_hours_fallback",
                      AsyncMock(return_value=(1.0, 2.0, "2026-12-24T00:00:00+00:00"))):
        out = await auth_mod.AuthController.get_firm_nav_public.fn(self=None)
    assert out["price_estimated"] is expected
    assert set(out) == {"firm_nav", "firm_day_pnl", "firm_cum_pnl", "as_of", "stale", "price_estimated"}
    auth_mod._NAV_CACHE.update(ts=0.0, value=None)
