"""PR #20 follow-up: a chain is built from ONE exchange per root (MCX over NCO),
on both /chain-snapshot and chain-quotes (including the cold instruments_chain
fallback that hands the full instruments cache to the sym-map builder)."""
from types import SimpleNamespace
from unittest.mock import patch

import pytest

EXP = "2099-01-29"


def _inst(s, e, t, k, x=EXP, u="GOLD", ls=100):
    return SimpleNamespace(s=s, e=e, t=t, k=k, x=x, u=u, ls=ls)


def _resp():
    # NCO rows deliberately listed AFTER the MCX rows (last-write-wins would pick them)
    mcx = [_inst("GOLD99JANFUT1CE", "MCX", "CE", 100000), _inst("GOLD99JANFUT1PE", "MCX", "PE", 100000)]
    mcx_only_strike = [_inst("GOLD99JAN200CE", "MCX", "CE", 200000)]
    nco = [_inst("GOLD99JANFUT1CE", "NCO", "CE", 100000), _inst("GOLD99JANFUT1PE", "NCO", "PE", 100000),
           _inst("GOLD99JAN300CE", "NCO", "CE", 300000)]
    return SimpleNamespace(items=mcx + mcx_only_strike + nco)


@pytest.mark.asyncio
async def test_chain_snapshot_uses_primary_exchange_only():
    from backend.api.routes.options_helpers import _chain_snapshot_instruments
    with patch("backend.api.cache.peek", return_value=_resp()):
        sym_by_strike, _atm, _win = await _chain_snapshot_instruments("GOLD", EXP, 100000.0, 5)
    assert sorted(sym_by_strike) == [100000.0, 200000.0]  # NCO-only 300000 excluded


def test_chain_quotes_sym_map_uses_primary_exchange_only():
    from backend.api.routes.options_chain_helpers import _chain_quotes_build_sym_map
    m, _exp = _chain_quotes_build_sym_map(_resp(), "GOLD", EXP)
    assert sorted(m) == [100000.0, 200000.0]
    assert all(side["e"] == "MCX" for sides in m.values() for side in sides.values() if side["sym"])


def test_nco_alone_still_resolves_and_blank_exchange_kept():
    from backend.api.routes.options_chain_helpers import _chain_quotes_build_sym_map
    only_nco = SimpleNamespace(items=[_inst("GOLD99JAN1CE", "NCO", "CE", 1)])
    m, _ = _chain_quotes_build_sym_map(only_nco, "GOLD", EXP)
    assert list(m) == [1.0]
    blank = SimpleNamespace(items=[_inst("GOLD99JAN1CE", "", "CE", 1)])
    m, _ = _chain_quotes_build_sym_map(blank, "GOLD", EXP)
    assert list(m) == [1.0]


def test_expiry_list_not_polluted_by_nco():
    from backend.api.routes.options_chain_helpers import _chain_quotes_build_sym_map
    items = _resp().items + [_inst("GOLD99FEB1CE", "NCO", "CE", 1, x="2099-02-26")]
    _m, exps = _chain_quotes_build_sym_map(SimpleNamespace(items=items), "GOLD", "")
    assert exps == [EXP]
