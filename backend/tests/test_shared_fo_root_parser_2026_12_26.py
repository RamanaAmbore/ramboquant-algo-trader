"""#66 (DRV-09): one backend root parser for agent/alert per-underlying P&L.

Characterisation: ordinary roots resolve exactly as before; '&' roots
(M&M) now resolve to the same root the UI's decomposeSymbol gives.
"""
import pandas as pd
import pytest

from backend.api.algo.derivatives import fo_root, parse_tradingsymbol
from backend.shared.helpers.summarise import breakdown_positions_by_underlying
from backend.shared.helpers.genai_api import _extract_underlying

ORDINARY = [
    ("NIFTY25APR22000CE", "NIFTY"),
    ("BANKNIFTY25APRFUT", "BANKNIFTY"),
    ("RELIANCE25APR2800CE", "RELIANCE"),
    ("CRUDEOIL25JUN5000PE", "CRUDEOIL"),
    ("GOLDM25DECFUT", "GOLDM"),
    ("NIFTY2542422000CE", "NIFTY"),   # weekly
]


@pytest.mark.parametrize("sym,root", ORDINARY)
def test_ordinary_roots_unchanged(sym, root):
    assert fo_root(sym) == root
    assert (parse_tradingsymbol(sym) or {}).get("root") == root


@pytest.mark.parametrize("sym", ["M&M25DECFUT", "M&M25DEC3000CE", "M&M2542430000PE"])
def test_ampersand_root(sym):
    assert fo_root(sym) == "M&M"
    assert _extract_underlying(sym) == "M&M"


def test_cash_equity_has_no_fo_root():
    assert fo_root("RELIANCE") is None
    assert fo_root("") is None
    assert _extract_underlying("RELIANCE") == "RELIANCE"


def test_per_underlying_breakdown_groups_ampersand_root():
    df = pd.DataFrame([
        {"account": "A", "tradingsymbol": "M&M25DECFUT", "pnl": -100.0},
        {"account": "A", "tradingsymbol": "M&M25DEC3000CE", "pnl": -50.0},
        {"account": "A", "tradingsymbol": "NIFTY25APR22000CE", "pnl": 10.0},
    ])
    out = {r["underlying"]: r for r in breakdown_positions_by_underlying(df, top_n=5)}
    assert out["M&M"]["pnl"] == -150.0 and out["M&M"]["count"] == 2
    assert out["NIFTY"]["pnl"] == 10.0


def test_nfo_spot_anchor_roots_use_shared_parser(monkeypatch):
    from backend.api.background_tasks import perf_refresh as pr
    pairs = [("M&M25DEC3000CE", "NFO"), ("NIFTY25APR22000CE", "NFO")]
    seen = []
    import backend.api.algo.derivatives as d
    monkeypatch.setattr(d, "underlying_ltp_key", lambda r: (seen.append(r) or "NSE:" + r))
    pr._add_nfo_spot_anchors(pairs)
    assert set(seen) == {"M&M", "NIFTY"}
