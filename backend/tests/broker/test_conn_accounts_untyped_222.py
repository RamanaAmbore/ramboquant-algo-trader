"""/internal/accounts never calls an untyped Dhan or Groww account Kite (#222)."""
from unittest.mock import patch

import pytest

from backend.brokers.connections import Connections
from backend.brokers.service.routes import InternalBrokerController


def _conn(class_name: str):
    return type(class_name, (), {})()


async def _accounts(conns: dict, id_map: dict) -> dict:
    with patch.object(Connections(), "conn", conns), \
         patch.object(Connections(), "_broker_id_map", id_map, create=True), \
         patch.object(Connections(), "_client_id_map", {}, create=True):
        resp = await InternalBrokerController.accounts.fn(None)
    return {r.account: r.broker_id for r in resp.accounts}


@pytest.mark.asyncio
@pytest.mark.parametrize("class_name,expected", [
    ("KiteConnection", "zerodha_kite"), ("DhanConnection", "dhan"),
    ("GrowwConnection", "groww"),
])
async def test_an_untyped_account_takes_the_type_of_its_connection(class_name, expected):
    assert await _accounts({"TEST001": _conn(class_name)}, {}) == {"TEST001": expected}


@pytest.mark.asyncio
async def test_the_recorded_type_wins():
    got = await _accounts({"TEST001": _conn("KiteConnection")}, {"TEST001": "kite"})
    assert got == {"TEST001": "kite"}
