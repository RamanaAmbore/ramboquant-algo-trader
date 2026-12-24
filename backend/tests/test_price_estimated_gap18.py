"""GAP-18 (#25, operator 2026-12-24): a closed-exchange row with no stored
settled close shows the broker's last value as a proxy -> price_estimated."""
from __future__ import annotations

from backend.api.schemas import HoldingRow, PositionRow


def _pos():
    return PositionRow(account="A1", tradingsymbol="X", exchange="NFO", product="NRML",
                       quantity=1, average_price=1.0, pnl=0.0, last_price=105.0)


def test_unsettled_position_row_flagged_estimate():
    from backend.api.routes.positions import _replace_row_price
    r = _replace_row_price(_pos(), 105.0, exchange_open=False, snap_ltp=None)
    assert r.price_source == "snapshot_unsettled" and r.price_estimated is True


def test_settled_and_live_position_rows_not_flagged():
    from backend.api.routes.positions import _replace_row_price
    s = _replace_row_price(_pos(), 105.0, exchange_open=False, snap_ltp=104.0)
    assert s.price_source == "snapshot_settled" and s.price_estimated is False
    lv = _replace_row_price(_pos(), 105.0, exchange_open=True, snap_ltp=None)
    assert lv.price_estimated is False


def _hold():
    return HoldingRow(account="A1", tradingsymbol="INFY", exchange="NSE", quantity=1,
                      opening_quantity=1, average_price=1.0, last_price=105.0, inv_val=1.0,
                      cur_val=105.0, pnl=0.0, pnl_percentage=0.0, day_change_val=0.0,
                      day_change_percentage=0.0, prev_close=100.0)


def test_unsettled_holding_row_flagged_settled_not():
    import msgspec
    from backend.api.routes.holdings import _hold_tag_closed_row
    u = _hold_tag_closed_row(_hold(), None, msgspec)
    assert u.price_source == "snapshot_unsettled" and u.price_estimated is True
    s = _hold_tag_closed_row(_hold(), (104.0, 0.0), msgspec)
    assert s.price_source == "snapshot_settled" and s.price_estimated is False
