"""`lot_size` reaches `broker.place_order` from every order-placing call site
(so Groww's contracts-denominated 50-lot commodity ceiling can fire), and the
Kite adapter never forwards it to KiteConnect."""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.brokers.adapters.kite import KiteBroker
from backend.brokers.errors import AbsurdQtyError


def test_kite_place_order_drops_lot_size_kwarg():
    conn = MagicMock()
    conn.account = "ZG1"
    b = KiteBroker(conn)
    kite = conn.get_kite_conn.return_value
    kite.place_order.return_value = "OID"
    with patch("backend.brokers.adapters.kite._KITE_RATE_LIMITER"):
        assert b.place_order(
            exchange="MCX", tradingsymbol="GOLDM", quantity=2,
            order_type="MARKET", transaction_type="BUY", product="NRML",
            variety="regular", lot_size=100) == "OID"
    assert "lot_size" not in kite.place_order.call_args.kwargs


def test_chase_place_order_passes_resolved_lot_size():
    from backend.api.algo import chase
    broker = MagicMock()
    broker.normalise_qty.return_value = 60
    broker.place_order.return_value = "X1"
    cfg = SimpleNamespace(exchange="MCX", variety="regular", product="NRML",
                          validity="DAY", intent="open")
    with patch.object(chase, "_get_broker", return_value=broker), \
            patch.object(chase, "_lot_size_sync", return_value=100):
        assert chase._place_order("ZG1", "GOLDM26DECFUT", "BUY", 6000, 1.0, cfg) == "X1"
    assert broker.place_order.call_args.kwargs["lot_size"] == 100


@pytest.mark.asyncio
async def test_ticket_direct_place_passes_lot_size_to_groww_ceiling():
    from backend.api.routes import orders_place as op
    broker = MagicMock()
    broker.translate_qty.return_value = 6000
    broker.place_order.return_value = "G1"
    data = SimpleNamespace(
        exchange="MCX", order_type="MARKET", intent=None, variety="regular",
        product="NRML", price=None, trigger_price=None, chase=False,
    )
    with patch("backend.api.routes.orders_helpers._broker_for", return_value=broker), \
            patch.object(op, "_opl_chase_eligible", return_value=False):
        oid, elig = await op._ticket_place_or_chase_live(
            data, "ZG1", "GOLDM26DECFUT", "BUY", 6000, None, 100)
    assert oid == "G1" and elig is False
    assert broker.place_order.call_args.kwargs["lot_size"] == 100


def test_groww_adapter_ceiling_fires_from_wired_lot_size():
    """End to end at the adapter: 6000 contracts / lot 100 = 60 lots > 50."""
    from backend.brokers import base as base_mod
    with pytest.raises(AbsurdQtyError):
        base_mod.check_qty_ceiling("MCX", 6000, "GOLDM", False,
                                   lot_size=100, qty_unit="contracts")
