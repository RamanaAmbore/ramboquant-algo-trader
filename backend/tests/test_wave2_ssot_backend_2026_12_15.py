"""Wave-2 SSOT items: is_commodity_exchange, registry-derived daily_book
segment, shared Kite-account filter, funds ?fresh=1 closed-session gate."""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from backend.shared.exchanges import COMMODITY_EXCHANGES, is_commodity_exchange


class TestIsCommodityExchange:
    def test_members(self):
        for c in COMMODITY_EXCHANGES:
            assert is_commodity_exchange(c)
        assert is_commodity_exchange("mcx") and is_commodity_exchange(" nco ")

    def test_non_members_and_none(self):
        for c in ("NSE", "NFO", "BCD", "CDS", "", None, "XYZ"):
            assert not is_commodity_exchange(c)


class TestKiteSegFromExchange:
    def test_mapping(self):
        from backend.api.algo.daily_snapshot import kite_seg_from_exchange as k
        assert k("NSE") == "equity" and k("BSE") == "equity" and k("MF") == "equity"
        assert k("NFO") == "derivatives" and k("BFO") == "derivatives"
        assert k("MCX") == "commodity" and k("NCO") == "commodity"
        assert k("CDS") == "currency" and k("BCD") == "currency"
        assert k("") == "equity" and k(None) == "equity" and k("ZZZ") == "equity"


class _Res:
    def __init__(self, rows): self._r = rows
    def scalars(self): return self
    def all(self): return self._r


class _Sess:
    def __init__(self, rows): self._r = rows
    async def execute(self, *a, **k): return _Res(self._r)


def _row(acct, broker):
    return SimpleNamespace(account=acct, broker_id=broker)


class TestKiteAccountsHelper:
    @pytest.mark.asyncio
    async def test_split(self):
        from backend.api.helpers.kite_accounts import active_kite_accounts
        rows = [_row("B", "kite"), _row("A", "zerodha_kite"), _row("D", "dhan")]
        assert await active_kite_accounts(_Sess(rows)) == (["A", "B"], 1)

    @pytest.mark.asyncio
    async def test_callers_use_helper(self):
        from backend.api import background
        from backend.api.algo import entry_baseline_reconcile as tr
        rows = [_row("A", "kite"), _row("D", "groww")]
        assert await background._pnl_gap_kite_accounts(_Sess(rows)) == ["A"]
        assert await tr._tr_kite_accounts(_Sess(rows)) == (["A"], 1)

    def test_select_filters_kite_ids(self):
        from backend.api.helpers.kite_accounts import active_kite_select
        sql = str(active_kite_select())
        assert "broker_id IN" in sql


class TestFundsFreshGate:
    @pytest.mark.asyncio
    async def test_allowed_when_open(self):
        from backend.api.helpers import snapshot_gate as sg
        with patch.object(sg, "_any_segment_open", return_value=True):
            assert await sg.fresh_live_call_allowed() is True

    @pytest.mark.asyncio
    async def test_closed_same_session_allowed(self):
        from backend.api.helpers import snapshot_gate as sg
        with patch.object(sg, "_any_segment_open", return_value=False), \
             patch.object(sg, "funds_same_trading_session_as_now",
                          new=AsyncMock(return_value=True)):
            assert await sg.fresh_live_call_allowed() is True

    @pytest.mark.asyncio
    async def test_closed_other_session_blocked(self):
        from backend.api.helpers import snapshot_gate as sg
        with patch.object(sg, "_any_segment_open", return_value=False), \
             patch.object(sg, "funds_same_trading_session_as_now",
                          new=AsyncMock(return_value=False)):
            assert await sg.fresh_live_call_allowed() is False

    def test_route_skips_invalidate_when_blocked(self):
        import inspect
        src = inspect.getsource(__import__("backend.api.routes.funds", fromlist=["x"]))
        assert "fresh_live_call_allowed()" in src
        assert src.index("fresh_live_call_allowed()") < src.index('invalidate("funds")')
