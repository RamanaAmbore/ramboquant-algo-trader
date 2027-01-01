"""#72: an unknown F&O lot size is 0 in the position frames and the chase index,
never a guessed 1, and a re-snapshot keeps a known stored lot size."""
import sqlite3
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pandas as pd
import pytest

from backend.api.algo import chase
from backend.api.algo.daily_snapshot_upsert import _UPSERT_SQL
from backend.brokers import broker_apis


def test_frame_lot_size_is_zero_when_unknown():
    df = pd.DataFrame([
        {"exchange": "NFO", "tradingsymbol": "NOSUCHFUT", "quantity": 150, "multiplier": 1},
        {"exchange": "NSE", "tradingsymbol": "NOSUCH", "quantity": 7, "multiplier": 1},
    ])
    broker_apis._annotate_lot_size(df)
    assert list(df["lot_size"]) == [0, 1]
    assert list(df["lots"]) == [0, 7]
    assert list(df["quantity"]) == [150, 7]


def test_closed_row_with_unknown_lot_size_has_no_lot_count():
    from backend.api.routes.positions_aggregate import _restore_closed_position_lots
    raw = pd.DataFrame([{"quantity": 0, "lot_size": 0, "multiplier": 1,
                         "overnight_quantity": 150, "exchange": "NFO"}])
    _restore_closed_position_lots(raw)
    assert pd.isna(raw["lots"].iloc[0])


def test_chase_index_and_miss_say_unknown_for_f_and_o():
    resp = SimpleNamespace(items=[
        SimpleNamespace(e="NFO", s="BAD", ls=0, ts=0.05),
        SimpleNamespace(e="NSE", s="EQ", ls=0, ts=0.05),
    ])
    with patch.object(chase, "_cache_store", {"instruments": (0, resp)}), \
         patch.object(chase, "_INSTRUMENT_INDEX_FOR", 0):
        assert chase._lot_size_sync("NFO", "BAD") == 0
        assert chase._lot_size_sync("NSE", "EQ") == 1
        assert chase._lot_size_sync("NFO", "MISSING") == 0
        assert chase._lot_size_sync("NSE", "MISSING") == 1
    chase._INSTRUMENT_INDEX.clear()


@pytest.mark.parametrize("exchange,refused", [("MCX", True), ("NFO", False)])
def test_only_a_commodity_order_is_stopped_by_an_unknown_lot(exchange, refused):
    broker = MagicMock()
    broker.normalise_qty.side_effect = lambda e, q, ls: q
    broker.place_order.return_value = "O1"
    cfg = chase.ChaseConfig(exchange=exchange)
    with patch.object(chase, "_lot_size_sync", return_value=0), \
         patch.object(chase, "_get_broker", return_value=broker):
        if refused:
            with pytest.raises(ValueError, match="lot_size=0"):
                chase._place_order("A", "X", "SELL", 150, 10.0, cfg)
        else:
            assert chase._place_order("A", "X", "SELL", 150, 10.0, cfg) == "O1"
            assert broker.place_order.call_args.kwargs["quantity"] == 150


def _upsert(db, **kw):
    row = dict(date="2027-01-01", account="A", segment="", kind="positions", symbol="X",
               exchange="NFO", qty=150, lots=2, lot_size=75, avg_cost=1.0, ltp=1.0,
               day_pnl=0.0, total_pnl=0.0, previous_close=1.0, previous_close_backup=None,
               prev_close_source="settlement", payload_json="{}", captured_at="t")
    row.update(kw)
    db.execute(str(_UPSERT_SQL), row)
    return db.execute("SELECT lot_size, lots, qty FROM daily_book").fetchone()


def test_resnapshot_never_overwrites_a_known_lot_size_with_zero():
    db = sqlite3.connect(":memory:")
    db.execute(
        "CREATE TABLE daily_book (date, account, segment, kind, symbol, exchange, "
        "qty INTEGER, lots INTEGER, lot_size INTEGER, avg_cost, ltp, day_pnl, total_pnl, "
        "prev_close, prev_close_backup, prev_close_source, payload_json, captured_at, "
        "UNIQUE (date, account, kind, symbol))")
    assert _upsert(db) == (75, 2, 150)
    assert _upsert(db, qty=225, lots=0, lot_size=0) == (75, 3, 225)
    assert _upsert(db, qty=0, lots=0, lot_size=0) == (75, 3, 0)     # closed: entry lots kept
    assert _upsert(db, qty=100, lots=2, lot_size=50) == (50, 2, 100)
