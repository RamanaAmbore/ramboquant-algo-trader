"""Parity fixtures for the Dhan/Groww market-status probe after the shared
tail (`market_status_from_response`, `flat_status_row`, `discover_sdk_method`)
moved into `_adapter_common`. Each case pins the pre-extraction answer."""
from __future__ import annotations

from unittest.mock import patch

import pytest

from backend.brokers.adapters import _adapter_common as ac
from backend.brokers.adapters import dhan as dhan_mod
from backend.brokers.adapters import groww as groww_mod


def _dhan(resp):
    b = object.__new__(dhan_mod.DhanBroker)
    with patch.object(dhan_mod.DhanBroker, "_call_market_status_sdk", return_value=resp):
        return dhan_mod.DhanBroker.market_status.__wrapped__(b, "MCX") \
            if hasattr(dhan_mod.DhanBroker.market_status, "__wrapped__") \
            else b.market_status("MCX")


def _groww(resp, exch="NFO"):
    b = object.__new__(groww_mod.GrowwBroker)
    with patch.object(groww_mod.GrowwBroker, "_call_market_status_sdk", return_value=resp):
        fn = groww_mod.GrowwBroker.market_status
        fn = getattr(fn, "__wrapped__", fn)
        return fn(b, exch)


@pytest.mark.parametrize("resp,expected", [
    (None, None),
    ({"data": [{"exchangeSegment": "MCX_COMM", "status": "OPEN"}]}, True),
    ({"data": [{"exchangeSegment": "MCX_COMM", "status": "CLOSED"}]}, False),
    ({"MCX_COMM": {"status": True}}, True),
    ({"mcx_comm": "closed"}, False),
    ("garbage", None),
])
def test_dhan_probe_parity(resp, expected):
    assert _dhan(resp) == expected


@pytest.mark.parametrize("resp,expected", [
    (None, None),
    ({"data": [{"segment": "NSE_FO", "status": "ACTIVE"}]}, True),
    ({"data": [{"segment": "NSE_FO", "trading_status": "Y"}]}, True),
    ({"data": [{"segment": "NSE_FO", "status": "CLOSED"}]}, False),
    ({"data": {"NFO": {"status": True}}}, True),
    ({"NSE_FNO": "no"}, False),
    ([1, 2], None),
])
def test_groww_probe_parity(resp, expected):
    assert _groww(resp) == expected


def test_unmapped_exchange_is_none():
    assert _groww({"data": []}, exch="ZZZ") is None


def test_flat_status_row_shapes():
    assert ac.flat_status_row({"A": {"x": 1}}, "A", "seg") == {"seg": "A", "x": 1}
    assert ac.flat_status_row({"a": "OPEN"}, "A", "segment") == {"segment": "A", "status": "OPEN"}
    assert ac.flat_status_row({"A": 5}, "A", "seg") is None
    assert ac.flat_status_row({}, "A", "seg") is None


def test_discover_sdk_method():
    class S:
        market_status = None
        get_exchange_status = staticmethod(lambda: 1)
    assert ac.discover_sdk_method(S, ("get_market_status", "market_status", "get_exchange_status")) == "get_exchange_status"
    assert ac.discover_sdk_method(S, ("nope",)) is None


def test_call_market_status_sdk_helper_shared():
    """The shared SDK-call helper: discover on one handle, invoke on another,
    None on miss and on failure (Dhan + Groww adapters both delegate here)."""
    import logging
    from types import SimpleNamespace
    from backend.brokers.adapters import _adapter_common as _ac
    log = logging.getLogger("t")
    raw = SimpleNamespace(market_status=lambda: "raw")
    proxy = SimpleNamespace(market_status=lambda: {"ok": 1})
    names = ("get_market_status", "market_status", "get_exchange_status")
    assert _ac.call_market_status_sdk(raw, proxy, names, log, "x") == {"ok": 1}
    assert _ac.call_market_status_sdk(SimpleNamespace(), proxy, names, log, "x") is None

    def boom():
        raise RuntimeError("down")
    bad = SimpleNamespace(get_market_status=boom)
    assert _ac.call_market_status_sdk(bad, bad, names, log, "x") is None
