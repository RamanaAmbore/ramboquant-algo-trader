"""Operator 2026-12-16: a margin estimate never blocks placement (broker's place_order is the authority).
Default: the would-be blocker becomes diagnostics.margin_advisory; setting preflight.margin_blocks_placement=true restores the gate."""
import pytest
from backend.api.algo import actions_preflight as ap


async def _emit(monkeypatch, enforce_setting):
    from backend.shared.helpers import settings as s
    orig = s.get_bool
    monkeypatch.setattr(s, "get_bool", lambda k, d=False: enforce_setting if k == "preflight.margin_blocks_placement" else orig(k, d))
    blockers, diag = [], {}
    await ap._preflight_emit_margin_blocker(
        blockers, diag,
        {"code": "MARGIN_SHORTFALL", "reason": "Required margin ₹1 exceeds available ₹0"},
        margin_ctx={"is_dhan_groww": False, "enforce": True, "side": "SELL"},
        account="A", symbol="X", exchange="MCX", qty=10)
    return blockers, diag


@pytest.mark.asyncio
async def test_default_never_blocks(monkeypatch):
    blockers, diag = await _emit(monkeypatch, False)
    assert blockers == []
    assert "exceeds available" in diag["margin_advisory"]
    assert diag["margin_would_block"][0]["code"] == "MARGIN_SHORTFALL"


@pytest.mark.asyncio
async def test_setting_restores_gate(monkeypatch):
    blockers, diag = await _emit(monkeypatch, True)
    assert [b["code"] for b in blockers] == ["MARGIN_SHORTFALL"]
    assert "margin_advisory" not in diag
