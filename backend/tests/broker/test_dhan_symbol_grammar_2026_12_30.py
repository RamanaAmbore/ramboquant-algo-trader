"""Dhan symbol patterns use the shared root grammar, '&' included (#81, #93)."""
from __future__ import annotations

import pytest

from backend.api.algo.derivatives_symbols import parse_tradingsymbol
from backend.brokers.adapters.dhan_symbols import _dhan_to_kite_symbol, _mcx_root_symbol


@pytest.mark.parametrize("raw,kite,root", [
    ("M&M-30Jun2026-3000-CE", "M&M26JUN3000CE", "M&M"),
    ("M&M-Jun2026-3000-PE", "M&M26JUN3000PE", "M&M"),
    ("M&M-30Jun2026-FUT", "M&M26JUNFUT", "M&M"),
    ("M&MFIN-Jun2026-FUT", "M&MFIN26JUNFUT", "M&MFIN"),
])
def test_ampersand_roots_convert_and_parse_with_shared_grammar(raw, kite, root):
    assert _dhan_to_kite_symbol(raw) == kite
    assert parse_tradingsymbol(kite)["root"] == root


@pytest.mark.parametrize("symbol,root", [
    ("CRUDEOIL26DECFUT", "CRUDEOIL"),
    ("goldm26dec72000ce", "GOLDM"),
    ("M&M26DECFUT", "M&M"),
    ("GOLD", ""),        # no digit after the root: not an F&O shape
    ("M&M", ""),
    ("26DECFUT", ""),
    ("", ""),
    (None, ""),
])
def test_mcx_root_symbol(symbol, root):
    assert _mcx_root_symbol(symbol) == root
