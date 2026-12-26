"""#56: an orphan postback row gets the real account when it is certain."""
import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

from backend.api.routes.orders_orphan_account import resolve_orphan_account
from backend.api.routes.orders_postback import _create_postback_orphan_row

_ID = {"ZG1": "kite", "GR1": "groww", "GR2": "groww", "DH1": "dhan"}


def _resolve(broker, account, loaded):
    with patch("backend.brokers.registry._loaded_accounts", return_value=loaded), \
         patch("backend.brokers.registry._broker_id_for", side_effect=lambda a: _ID[a]):
        return resolve_orphan_account(broker, account)


def test_payload_account_wins():
    assert _resolve("groww", "GR2", ["GR1", "GR2"]) == "GR2"


def test_single_account_of_that_broker_is_resolved():
    assert _resolve("groww", "", ["ZG1", "GR1", "DH1"]) == "GR1"


def test_ambiguous_or_missing_keeps_the_placeholder():
    assert _resolve("groww", "", ["GR1", "GR2"]) == "groww"
    assert _resolve("groww", "", ["ZG1"]) == "groww"


def test_orphan_row_is_created_with_resolved_account():
    made = {}
    def cls(**kw):
        made.update(kw); return MagicMock(id=1)
    s = MagicMock(); s.commit = AsyncMock()
    with patch("backend.brokers.registry._loaded_accounts", return_value=["GR1"]), \
         patch("backend.brokers.registry._broker_id_for", side_effect=lambda a: _ID[a]):
        asyncio.run(_create_postback_orphan_row(
            s, broker_id="groww", order_id="O1", account="", symbol="X", txn="BUY",
            qty=1, price=0, new_status="OPEN", AlgoOrder_cls=cls))
    assert made["account"] == "GR1"
