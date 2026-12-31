"""Releasing a held close under the connection service.

Production failure (31 Dec): the API process holds no broker sessions, so
`fetch_positions(account=...)` raised KeyError on the empty connection map and
every release answered "broker check failed". Each single-account read must go
through that account's broker proxy instead.
"""
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from backend.api.algo import order_release
from backend.brokers import broker_apis
from backend.brokers.connections import Connections

ACCT = "ZG0000"
SYM = "GOLD26DEC123000CE"


class _Proxy:
    """Stands in for RemoteBroker: positions come from the connection service."""
    broker_id = "zerodha_kite"

    def __init__(self, net=None, error=None):
        self.net, self.error = net, error

    def positions(self):
        if self.error:
            raise self.error
        rows = [] if self.net is None else [{
            "tradingsymbol": SYM, "exchange": "MCX", "product": "NRML",
            "quantity": self.net // 100, "multiplier": 100,   # Kite ships MCX in lots
            "average_price": 10.0, "last_price": 11.0, "close_price": 10.5, "pnl": 0.0,
        }]
        return {"net": rows, "day": []}


@pytest.fixture
def conn_service():
    """API process under the connection service: no sessions of its own."""
    def _install(proxy):
        return [patch.object(broker_apis, "_USE_CONN_SERVICE", True),
                patch.object(Connections(), "conn", {}),
                patch("backend.brokers.get_broker", return_value=proxy),
                patch("backend.brokers.registry.get_broker", return_value=proxy)]
    started = []

    def _start(proxy):
        for p in _install(proxy):
            p.start()
            started.append(p)
    broker_apis._LKG_FRAMES.clear() if hasattr(broker_apis, "_LKG_FRAMES") else None
    yield _start
    for p in reversed(started):
        p.stop()


def _row(qty=200, account=ACCT):
    return SimpleNamespace(id=1, account=account, symbol=SYM, exchange="MCX",
                           transaction_type="BUY", quantity=qty, hold_json=None,
                           detail="", status="HELD")


async def _verify(row):
    return await order_release._release_verify_position(AsyncMock(), row, row.id, "op")


@pytest.mark.asyncio
async def test_release_reads_the_position_through_the_proxy(conn_service):
    conn_service(_Proxy(net=-600))
    assert await _verify(_row()) is None          # short 600 covers a BUY of 200


@pytest.mark.asyncio
async def test_flat_position_is_settled_not_ordered(conn_service):
    conn_service(_Proxy(net=None))
    row = _row()
    with patch("backend.api.algo.order_events.write_event", new=AsyncMock()):
        out = await _verify(row)
    assert out["status"] == "CANCELLED" and out["ok"] is False


@pytest.mark.asyncio
async def test_reduced_position_never_orders_more_than_is_open(conn_service):
    conn_service(_Proxy(net=-100))
    row = _row(200)
    with patch("backend.api.algo.order_events.write_event", new=AsyncMock()):
        out = await _verify(row)
    assert (out is None and row.quantity <= 100) or (out["ok"] is False and out["status"] == "HELD")


@pytest.mark.asyncio
async def test_flipped_position_is_refused(conn_service):
    conn_service(_Proxy(net=200))
    out = await _verify(_row())
    assert out["ok"] is False and out["status"] == "HELD"


@pytest.mark.asyncio
async def test_failed_read_is_refused_never_read_as_flat(conn_service):
    conn_service(_Proxy(error=RuntimeError("conn_service unreachable")))
    out = await _verify(_row(account="ZG0001"))
    assert out["ok"] is False and out["status"] == "HELD"
    assert "stale or unavailable" in out["reason"]


@pytest.mark.asyncio
async def test_other_single_account_readers(conn_service):
    conn_service(_Proxy(net=-600))
    ok, _why = await order_release._verify_close_still_valid(ACCT, SYM, "MCX", "BUY", 200)
    assert ok
    from backend.api.algo.expiry_terminal_legs import _confirm_account
    assert _confirm_account(ACCT) == {SYM: -600}


def test_no_api_module_passes_an_account_to_fetch_positions():
    """The only allowed direct call is inside the helper (local mode)."""
    import pathlib
    import re
    root = pathlib.Path(__file__).resolve().parents[1] / "api"
    hits = [p.name for p in root.rglob("*.py")
            if re.search(r"fetch_positions\([^)]*\baccount=|to_thread\(\s*fetch_positions,\s*account=",
                         p.read_text())]
    assert hits == ["account_positions.py"]
