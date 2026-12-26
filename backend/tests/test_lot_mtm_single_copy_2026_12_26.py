"""#71: strategy unrealised-from-lots has ONE implementation (null-guarded)."""
from types import SimpleNamespace as NS

from backend.api.algo import lot_ledger
from backend.api.routes.strategies import _compute_unrealised_from_lots


def _d(sym, side, px, q):
    return {"symbol": sym, "side": side, "open_price": px, "remaining_qty": q}


def test_characterisation_long_short_and_missing_ltp():
    lots = [_d("A", "B", 100.0, 10), _d("B", "S", 50.0, 4), _d("C", "B", 9.0, 5)]
    ltp = {"A": 110.0, "B": 45.0, "C": 0}
    assert _compute_unrealised_from_lots(lots, ltp) == 100.0 + 20.0
    assert _compute_unrealised_from_lots([], ltp) == 0.0
    assert _compute_unrealised_from_lots(lots, {}) == 0.0


def test_null_guard_now_shared_by_dict_path():
    lots = [_d("A", "B", None, 10), _d("A", "S", 100.0, None)]
    assert _compute_unrealised_from_lots(lots, {"A": 110.0}) == 1100.0


def test_orm_and_dict_paths_agree():
    d = _d("A", "S", 100.0, 3)
    o = NS(**d)
    ltp = {"A": 90.0}
    assert lot_ledger.sum_lot_mtm([o], ltp) == _compute_unrealised_from_lots([d], ltp) == 30.0
    


def test_lowercase_symbol_falls_back_to_upper_key():
    assert lot_ledger.sum_lot_mtm([NS(symbol="a", side="B", open_price=1.0, remaining_qty=2)], {"A": 3.0}) == 4.0
