"""#95 CFG-15: one index root -> spot ticker map (derivatives_symbols)."""
import asyncio

import pytest

from backend.api.algo.derivatives_symbols import index_spot, underlying_ltp_key


@pytest.mark.parametrize("root,spot", [
    ("NIFTY", ("NSE", "NIFTY 50")), ("BANKNIFTY", ("NSE", "NIFTY BANK")),
    ("FINNIFTY", ("NSE", "NIFTY FIN SERVICE")), ("SENSEX", ("BSE", "SENSEX")),
    ("nifty", ("NSE", "NIFTY 50")),
])
def test_index_spot_matches_previous_maps(root, spot):
    assert index_spot(root) == spot
    assert underlying_ltp_key(root) == f"{spot[0]}:{spot[1]}"


@pytest.mark.parametrize("root", ["RELIANCE", "GOLD", "", None])
def test_non_index_is_none(root):
    assert index_spot(root) is None


def test_hedge_hints_have_no_index_copy():
    from backend.api.routes import hedge_proxies as hp
    assert not {"NIFTY", "BANKNIFTY", "FINNIFTY"} & set(hp._TARGET_HINTS)
    assert hp._TARGET_HINTS["GOLD"] == ("MCX", "GOLD")


def test_underlying_block_uses_shared_spot(monkeypatch):
    from backend.api.algo import trade_fill_context as tc
    seen = []

    async def qb(sym, exch, d):
        seen.append((sym, exch))
        return {"ltp": 1}
    monkeypatch.setattr(tc, "_quote_block", qb)
    assert not hasattr(tc, "_ROOT_SPOT")
    out = asyncio.run(tc._underlying_block({"symbol": "NIFTY25APR22000CE"}, {}, None))
    assert seen == [("NIFTY 50", "NSE")] and out["source"] == "index_tick"
