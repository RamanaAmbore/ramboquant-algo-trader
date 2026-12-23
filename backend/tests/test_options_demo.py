"""
FIX 3 — Options demo cannot probe live broker positions

Tests for the /api/options/analytics demo-mode gate
(`_analytics_validate_request`, called first by `OptionsController.analytics`).

The analytics endpoint rejects mode=live for demo sessions (anonymous
visitors on prod) to prevent account-data leakage. Demo may use 'sim' or
'hypothetical' modes only. The gate is exercised directly: it is a pure
function of (mode, request.state.is_demo, symbol), so no broker, DB or
controller instantiation is involved.
"""

from types import SimpleNamespace

import pytest
from litestar.exceptions import HTTPException

from backend.api.routes.options_quote_helpers import _analytics_validate_request

SYMBOL = "NIFTY25APR22000CE"


def _request(is_demo: bool):
    return SimpleNamespace(state=SimpleNamespace(is_demo=is_demo))


def test_options_live_mode_demo_rejected():
    """mode=live with a demo session -> 403 "Demo: read-only."."""
    with pytest.raises(HTTPException) as exc_info:
        _analytics_validate_request("live", _request(True), SYMBOL)
    assert exc_info.value.status_code == 403
    assert "Demo: read-only" in exc_info.value.detail


def test_options_sim_mode_demo_allowed():
    """mode=sim bypasses the demo gate and returns the normalised symbol."""
    assert _analytics_validate_request("sim", _request(True), SYMBOL.lower()) == SYMBOL


def test_options_live_mode_admin_allowed():
    """Admin (is_demo=False) may use mode=live."""
    assert _analytics_validate_request("live", _request(False), SYMBOL) == SYMBOL


def test_options_hypothetical_mode_demo_allowed():
    """hypothetical (operator-typed symbol, no broker position read) is safe for demo."""
    assert _analytics_validate_request("hypothetical", _request(True), SYMBOL) == SYMBOL


def test_options_invalid_mode_400_and_missing_symbol_400():
    """Unknown mode and empty symbol are 400s, checked after the mode/demo gates."""
    with pytest.raises(HTTPException) as e1:
        _analytics_validate_request("bogus", _request(False), SYMBOL)
    assert e1.value.status_code == 400
    with pytest.raises(HTTPException) as e2:
        _analytics_validate_request("sim", _request(False), "")
    assert e2.value.status_code == 400
