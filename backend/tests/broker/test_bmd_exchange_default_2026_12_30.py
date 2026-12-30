"""Backfill quote keys default a missing F&O exchange through the shared name (#82)."""
from __future__ import annotations

import ast
import inspect

import pandas as pd
import pytest

from backend.brokers import broker_apis_backfill as bf


def _keys(df: pd.DataFrame) -> list[str]:
    _missing, per_row, _unique = bf._bmd_build_key_index(df)
    return per_row


@pytest.mark.parametrize("exchange,expected", [
    ("", "NFO:X26DECFUT"),
    (None, "NFO:X26DECFUT"),
    ("mcx", "MCX:X26DECFUT"),
])
def test_blank_exchange_defaults_to_fo(exchange, expected):
    df = pd.DataFrame([{"tradingsymbol": "X26DECFUT", "exchange": exchange,
                        "last_price": 0.0, "prev_close": 0.0}])
    assert _keys(df) == [expected]


def test_missing_exchange_column_defaults_to_fo():
    df = pd.DataFrame([{"tradingsymbol": "X26DECFUT", "last_price": 0.0, "prev_close": 0.0}])
    assert _keys(df) == ["NFO:X26DECFUT"]


def test_no_inline_fo_default_left():
    tree = ast.parse(inspect.getsource(bf))
    assert not [n for n in ast.walk(tree) if isinstance(n, ast.Constant) and n.value == "NFO"]
