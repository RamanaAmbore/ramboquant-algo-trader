"""Audit 2026-12-17: holdings skip_ltp closed guard, peek_raw accessor."""
from __future__ import annotations

import inspect

import pytest


def test_peek_raw_reads_ssot_cache_without_private_access():
    from backend.shared.helpers.ssot_fetch import ssot_fetch, peek_raw

    @ssot_fetch(mode="coalesce", key="k")
    def fn(force_refresh=False):
        return {"v": 1}

    assert peek_raw(fn, "k") is None
    first = fn()
    assert peek_raw(fn, "k") is first
    fn._invalidate("k")
    assert peek_raw(fn, "k") is None


def test_peek_raw_tolerates_unwrapped_callable():
    from backend.shared.helpers.ssot_fetch import peek_raw
    assert peek_raw(lambda: 1, "x") is None


def test_positions_route_uses_peek_raw_not_private_cache():
    import backend.api.routes.positions as p
    src = inspect.getsource(p)
    assert "._result_cache" not in src
    assert "peek_raw(broker_apis._fetch_positions_cached" in src


def test_holdings_skip_ltp_gated_on_segment_open():
    import backend.api.routes.holdings as h
    src = inspect.getsource(h)
    assert "_skip_ltp_live" in src
    assert "_any_segment_open" in src
    assert "if skip_ltp:\n                resp = await _broker_fn()" not in src


@pytest.mark.asyncio
@pytest.mark.parametrize("exch,expect_call", [("BCD", True), ("NCO", True), ("NFO", True), ("NSE", False)])
async def test_preflight_instruments_gate_uses_registry(exch, expect_call):
    from backend.api.algo import actions_preflight as pf
    from backend.api import cache

    class B:
        calls = 0

        def instruments(self, e):
            B.calls += 1
            return []

    cache.invalidate(f"{pf._PREFLIGHT_INSTR_CACHE_PREFIX}ACC:{exch}")
    await pf._preflight_fetch_instruments(B(), exch, 10, "ACC")
    assert (B.calls > 0) is expect_call


@pytest.mark.parametrize("exch,unsupported", [
    ("BFO", True), ("NCO", True), ("CDS", True), ("BCD", True),
    ("NFO", False), ("MCX", False), ("NSE", False), ("bcd", True), (None, False),
])
def test_expiry_unsupported_exchange_derived_from_registry(exch, unsupported):
    from backend.api.algo.expiry import _exp_is_unsupported_exchange
    assert _exp_is_unsupported_exchange(exch) is unsupported


def test_expiry_unsupported_set_covers_every_registry_fo_exchange_not_routed():
    from backend.api.algo.expiry import _EXP_UNSUPPORTED_EXCHANGES
    from backend.shared.exchanges import FO_EXCHANGES
    assert _EXP_UNSUPPORTED_EXCHANGES | {"NFO", "MCX"} == set(FO_EXCHANGES)
