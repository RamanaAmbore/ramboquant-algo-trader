"""#56 G17: a failed account's orders stay in the book, flagged stale."""
from unittest.mock import MagicMock, patch

import msgspec

import backend.api.routes.orders_helpers as oh
from backend.api.routes.orders_book_merge import carry_failed_accounts, masked
from backend.api.schemas import OrderRow


def _row(oid, acct):
    return OrderRow(order_id=oid, account=acct, exchange="NFO", tradingsymbol="S",
                    transaction_type="BUY", quantity=1, pending_quantity=1, filled_quantity=0,
                    price=1.0, trigger_price=0.0, average_price=0.0, status="OPEN",
                    order_type="LIMIT", product="NRML", variety="regular", order_timestamp="t")


def _snap(rows):
    return (msgspec.json.encode(rows).decode(), None)


def test_failed_account_rows_carry_over_from_the_snapshot():
    old = [_row("1", "ZG0001"), _row("2", "ZG0002")]
    with patch.object(oh, "_load_order_book_snapshot_sync", return_value=_snap(old)):
        out = carry_failed_accounts([_row("9", "ZG0001")], ["ZG0002"])
    assert sorted(r.order_id for r in out) == ["2", "9"]


def test_nothing_failed_is_a_passthrough_and_a_bad_snapshot_is_safe():
    rows = [_row("9", "A")]
    assert carry_failed_accounts(rows, []) is rows
    with patch.object(oh, "_load_order_book_snapshot_sync", side_effect=RuntimeError("x")):
        assert carry_failed_accounts(rows, ["B"]) == rows


def _broker(acct, fail):
    b = MagicMock()
    b.account, b.broker_id = acct, "zerodha_kite"
    if fail:
        b.orders.side_effect = RuntimeError("down")
    else:
        b.orders.return_value = [{"order_id": "9", "tradingsymbol": "S", "exchange": "NFO",
                                  "transaction_type": "BUY", "status": "OPEN"}]
    return b


def test_fetch_flags_the_failed_account_and_keeps_its_rows():
    old = [_row("2", "ZG0002")]
    with patch("backend.api.background.is_any_segment_open_cached", return_value=True), \
         patch("backend.brokers.registry.all_brokers",
               return_value=[_broker("ZG0001", False), _broker("ZG0002", True)]), \
         patch.object(oh, "_load_order_book_snapshot_sync", return_value=_snap(old)), \
         patch.object(oh, "_save_order_book_snapshot_sync") as save:
        resp = oh._fetch_orders()
    assert {r.order_id for r in resp.rows} == {"9", "2"}
    assert resp.stale_accounts == masked(["ZG0002"]) and resp.stale_accounts
    assert "2" in save.call_args.args[1]  # the saved snapshot keeps the failed account


def test_clean_fetch_has_no_stale_accounts():
    with patch("backend.api.background.is_any_segment_open_cached", return_value=True), \
         patch("backend.brokers.registry.all_brokers", return_value=[_broker("ZG0001", False)]), \
         patch.object(oh, "_save_order_book_snapshot_sync"):
        assert oh._fetch_orders().stale_accounts == []
