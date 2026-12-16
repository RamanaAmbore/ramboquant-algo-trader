"""Preflight: a shortfall computed against a different wallet is an advisory, never a blocker.

Live case (2026-12-16, ZG0790): GOLDM-29DEC26-124000-CE SELL 2 lots on top of an
existing short GOLDM book. Kite basket margin required 262,856; the commodity wallet is
disabled so available came from the equity wallet net 141,002; the broker accepted the order.
"""
import pytest

from backend.api.algo import actions_preflight as pf


async def _run(wallet, segment, required=262_856.0, net=141_002.0, enabled=True):
    res = ({"enabled": enabled, "net": net, "_wallet": wallet}, None)
    return await pf._preflight_handle_positive_margin(
        required, res, segment, "ZG0790", 20, exchange="MCX", lot_size=1,
    )


@pytest.mark.asyncio
async def test_wallet_mismatch_is_advisory_not_blocker():
    blockers, diag = await _run("equity", "commodity")
    assert blockers == []
    assert diag["margin_shortfall"] is None
    assert diag["available_margin"] is None          # None, never 0
    assert "broker has the final say" in diag["margin_advisory"]
    assert "262,856" in diag["margin_advisory"] and "141,002" in diag["margin_advisory"]


@pytest.mark.asyncio
async def test_same_wallet_real_shortfall_still_blocks():
    blockers, diag = await _run("commodity", "commodity")
    assert [b["code"] for b in blockers] == ["MARGIN_SHORTFALL"]
    assert "exceeds available" in blockers[0]["reason"]
    assert "margin_advisory" not in diag


@pytest.mark.asyncio
async def test_wallet_mismatch_with_enough_funds_has_no_advisory():
    blockers, diag = await _run("equity", "commodity", required=100_000.0)
    assert blockers == []
    assert "margin_advisory" not in diag
    assert diag["available_margin"] == 141_002.0


@pytest.mark.asyncio
async def test_equity_order_equity_wallet_unchanged():
    blockers, _ = await _run("equity", "equity")
    assert [b["code"] for b in blockers] == ["MARGIN_SHORTFALL"]


def test_wallet_mismatch_helper_no_wallet_key_is_not_mismatch():
    assert pf._preflight_wallet_mismatch(({"net": 1}, None), "commodity") is False


import pytest as _pytest_mb


@_pytest_mb.fixture(autouse=True)
def _margin_gate_enforced(monkeypatch):
    """These tests assert the HARD margin gate; the default (2026-12-16) is advisory-only,
    so opt in via preflight.margin_blocks_placement (default behaviour: test_preflight_margin_never_blocks_2026_12_16.py)."""
    from backend.shared.helpers import settings as _s
    _orig = _s.get_bool
    monkeypatch.setattr(_s, "get_bool", lambda k, d=False: True if k == "preflight.margin_blocks_placement" else _orig(k, d))
