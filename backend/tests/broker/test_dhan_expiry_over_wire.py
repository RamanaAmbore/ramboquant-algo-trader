"""A4: Dhan weekly/monthly collision must resolve inside ramboq_conn.

conn-service has no warm instruments cache, so the API-side RemoteBroker
stamps the real expiry onto place_order / basket-margin legs. The adapter
tests below deliberately do NOT patch `_kite_expiry_for_symbol`: the adapter
sees only the wire-delivered `expiry`.
"""
from __future__ import annotations

from datetime import date
from unittest.mock import patch

import pytest

from backend.brokers.adapters import dhan as d
from backend.brokers.client.remote_broker import RemoteBroker
from backend.brokers.errors import BrokerInputError

_SYM = "SENSEX26DEC70000CE"


@pytest.fixture
def collided(monkeypatch):
    monkeypatch.setattr(d, "_ensure_dhan_instruments", lambda: None)
    monkeypatch.setattr(d, "_DHAN_BY_CONTRACT", {
        ("BFO", _SYM): [("1178792", "2026-12-17"), ("1129043", "2026-12-31")]})
    monkeypatch.setattr(d, "_DHAN_BY_SYMBOL", {("BFO", _SYM): "1129043"})


def test_adapter_resolves_from_wire_expiry_without_cache(collided):
    # conn-service: no instruments cache -> own lookup yields "" (unpatched).
    assert d._kite_expiry_for_symbol("BFO", _SYM, warm=True) == ""
    assert d._resolve_security_id(_SYM, "BFO", "2026-12-17") == "1178792"
    assert d._resolve_security_id(_SYM, "BFO", "2026-12-31") == "1129043"


def test_adapter_still_refuses_when_expiry_unavailable(collided):
    with pytest.raises(BrokerInputError) as ei:
        d._resolve_security_id(_SYM, "BFO")
    assert ei.value.code == "AMBIGUOUS_CONTRACT"


def _remote(broker_id):
    rb = RemoteBroker("DH0001", broker_id)
    calls = []
    rb._call = lambda m, *a, **k: calls.append((m, a, k)) or "ok"
    return rb, calls


def test_remote_dhan_place_order_stamps_real_expiry():
    rb, calls = _remote("dhan")
    with patch("backend.api.algo.grammar._real_expiry_date_for_symbol",
               return_value=date(2026, 12, 17)):
        rb.place_order(tradingsymbol=_SYM, exchange="BFO", intent="open")
    m, a, k = calls[0]
    assert m == "place_order" and k["expiry"] == "2026-12-17"


def test_remote_dhan_basket_margin_legs_stamped():
    rb, calls = _remote("dhan")
    with patch("backend.api.algo.grammar._real_expiry_date_for_symbol",
               return_value=date(2026, 12, 31)):
        rb.basket_order_margins([{"tradingsymbol": _SYM, "exchange": "BFO"}])
    assert calls[0][1][0][0]["expiry"] == "2026-12-31"


def test_remote_explicit_expiry_and_miss_untouched():
    rb, calls = _remote("dhan")
    rb.place_order(tradingsymbol=_SYM, expiry="2026-12-17")
    assert calls[0][2]["expiry"] == "2026-12-17"
    with patch("backend.api.algo.grammar._real_expiry_date_for_symbol",
               return_value=None):
        rb.place_order(tradingsymbol=_SYM)
    assert "expiry" not in calls[1][2]


@pytest.mark.parametrize("bid", ["zerodha_kite", "kite", "groww"])
def test_remote_non_dhan_is_noop(bid):
    rb, calls = _remote(bid)
    with patch("backend.api.algo.grammar._real_expiry_date_for_symbol",
               return_value=date(2026, 12, 17)) as p:
        rb.place_order(tradingsymbol=_SYM)
        rb.basket_order_margins([{"tradingsymbol": _SYM}])
    assert "expiry" not in calls[0][2]
    assert "expiry" not in calls[1][1][0][0]
    p.assert_not_called()
