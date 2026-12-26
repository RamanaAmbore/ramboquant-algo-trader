"""#81 DRV-24 / #93 CFG-13: one backend symbol-root grammar (derivatives_symbols)."""
import pytest

from backend.api.algo.derivatives_symbols import fut_root, symbol_root


@pytest.mark.parametrize("sym,root", [
    ("CRUDEOIL26JUNFUT", "CRUDEOIL"), ("usdinr25mayfut", "USDINR"),
    ("M&M26DECFUT", "M&M"), ("GOLDM25DECFUT", "GOLDM"),
])
def test_fut_root_monthly(sym, root):
    assert fut_root(sym) == root


@pytest.mark.parametrize("sym", ["USDINR26710FUT", "NIFTY25APR22000CE", "RELIANCE", "", None])
def test_fut_root_rejects_non_monthly_futures(sym):
    assert fut_root(sym) is None


@pytest.mark.parametrize("sym,root", [
    ("CRUDEOIL26JUN6000CE", "CRUDEOIL"), ("GOLD", "GOLD"), ("M&M", "M&M"),
    ("GOLDPETAL26JUNFUT", "GOLDPETAL"), ("", ""), (None, ""),
])
def test_symbol_root(sym, root):
    assert symbol_root(sym) == root


def test_lot1_exemption_uses_shared_root(monkeypatch):
    from backend.api.algo import actions_preflight as ap
    monkeypatch.setattr(ap, "_LOT1_COMMODITY_ROOTS", frozenset({"GOLD"}))
    monkeypatch.setattr(ap, "is_commodity_exchange", lambda e: True)
    assert ap._lot_size_unknown_is_exempt("MCX", "GOLD26JUNFUT")
    assert not ap._lot_size_unknown_is_exempt("MCX", "GOLDM26JUNFUT")


@pytest.mark.asyncio
async def test_root_of_passthrough_for_non_futures():
    from backend.api.algo.symbol_resolver import root_of
    assert await root_of("NIFTY25APR22000CE", "MCX") == "NIFTY25APR22000CE"
    assert await root_of("USDINR26710FUT", "CDS") == "USDINR26710FUT"
    assert await root_of("RELIANCE", "NSE") == "RELIANCE"
