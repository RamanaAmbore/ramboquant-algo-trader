"""#56: postback fallback row match compares quantities in the same unit.
AlgoOrder.quantity is contracts; a Kite MCX postback quantity is lots."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from backend.api.routes.orders_fallback_qty import pick_fallback_row


def _sess(rows):
    res = MagicMock(); res.scalars.return_value.all.return_value = rows
    s = MagicMock(); s.execute = AsyncMock(return_value=res)
    return s


def _row(i, exch, qty, sym="CRUDEOIL"):
    return SimpleNamespace(id=i, exchange=exch, symbol=sym, quantity=qty)


def _pick(rows, qty, broker, lot=100):
    with patch("backend.brokers.adapters.kite.get_lot_size", AsyncMock(return_value=lot)):
        return asyncio.run(pick_fallback_row(_sess(rows), [], qty, broker))


def test_equity_exact_match_unchanged_characterisation():
    r = _row(1, "NFO", 50, "NIFTY")
    assert _pick([r], 50, "kite") is r
    assert _pick([r], 1, "kite") is None


def test_kite_mcx_lots_match_contracts():
    r = _row(2, "MCX", 300)           # 3 lots x 100
    assert _pick([r], 3, "kite") is r


def test_kite_mcx_does_not_match_lots_number_against_contracts():
    r = _row(3, "MCX", 3)             # 3 contracts; a lots=3 postback is 300 contracts
    assert _pick([r], 3, "kite") is None


def test_non_kite_mcx_accepts_either_unit():
    assert _pick([_row(4, "MCX", 3)], 3, "dhan").id == 4
    assert _pick([_row(5, "MCX", 300)], 3, "dhan").id == 5


def test_unknown_lot_size_never_matches_commodity():
    assert _pick([_row(6, "MCX", 300)], 3, "kite", lot=0) is None


def test_no_qty_returns_newest_row():
    a, b = _row(9, "NFO", 1), _row(8, "NFO", 2)
    assert _pick([a, b], 0, "kite") is a
