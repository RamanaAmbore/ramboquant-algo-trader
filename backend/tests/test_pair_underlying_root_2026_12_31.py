"""#182: position pairing groups by the shared ``symbol_root``."""

from __future__ import annotations

import pytest

from backend.api.algo.derivatives_symbols import symbol_root
from backend.api.routes.positions import (
    _auto_pair_positions,
    _auto_pair_same_side_hedges,
    _root_symbol,
)
from backend.api.schemas import PositionRow


def _rows(*legs: tuple[str, int]) -> list[PositionRow]:
    return [
        PositionRow(account="A1", tradingsymbol=sym, exchange="NFO", product="NRML",
                    quantity=qty, average_price=1.0, prev_close=1.0, pnl=0.0)
        for sym, qty in legs
    ]


@pytest.mark.parametrize("long_sym,short_sym", [
    ("NIFTY26O0624000CE", "NIFTY26N0324500CE"),          # weekly, O and N months
    ("NIFTY26D0124000PE", "NIFTY26DEC24500PE"),          # weekly against monthly
    ("USDINR27FEB84.5CE", "USDINR27FEB85.25CE"),         # currency, decimal strikes
    ("BAJAJ-AUTO26JANFUT", "BAJAJ-AUTO26FEBFUT"),        # hyphenated stock
    ("360ONE26JANFUT", "360ONE26FEBFUT"),                # digit-leading stock
])
def test_same_underlying_pairs(long_sym: str, short_sym: str) -> None:
    out = _auto_pair_positions(_rows((long_sym, 1), (short_sym, -1)))
    assert [r.pair_group_key for r in out] == ["P1", "P1"]


@pytest.mark.parametrize("ce,pe", [
    ("NIFTY26O0624500CE", "NIFTY26N0323500PE"),
    ("USDINR27FEB85.25CE", "USDINR27FEB83.5PE"),
])
def test_same_side_hedge_weekly_and_decimal(ce: str, pe: str) -> None:
    out = _auto_pair_same_side_hedges(_auto_pair_positions(_rows((ce, -1), (pe, -1))))
    assert [r.pair_group_key for r in out] == ["S1", "S1"]


def test_digit_leading_stocks_stay_apart() -> None:
    out = _auto_pair_positions(_rows(("3MINDIA26JANFUT", 1), ("20MICRONS26JANFUT", -1)))
    assert all(r.is_orphan for r in out)


@pytest.mark.parametrize("sym,root", [
    ("NIFTY26O0624000CE", "NIFTY"),
    ("USDINR27FEB84.5CE", "USDINR"),
    ("USDINR26710FUT", "USDINR"),
    ("BAJAJ-AUTO26JAN9000CE", "BAJAJ-AUTO"),
    ("MCDOWELL-N", "MCDOWELL-N"),
    ("360ONE26JAN1000CE", "360ONE"),
    ("20MICRONS", "20MICRONS"),
    ("M&M26DECFUT", "M&M"),
    ("NIFTY24800CE", "NIFTY"),
    ("INFY-BE", "INFY"),          # trading-series suffix is not part of the name
])
def test_shared_root(sym: str, root: str) -> None:
    assert symbol_root(sym) == root
    assert _root_symbol(sym) == root


@pytest.mark.parametrize("sym", ["", "12345"])
def test_shared_root_empty(sym: str) -> None:
    assert symbol_root(sym) == ""


def test_dhan_lot_root_unchanged() -> None:
    from backend.brokers.adapters.dhan_symbols import _mcx_root_symbol
    assert _mcx_root_symbol("CRUDEOIL26DECFUT") == "CRUDEOIL"
    assert _mcx_root_symbol("INFY") == ""
    assert _mcx_root_symbol("") == ""
