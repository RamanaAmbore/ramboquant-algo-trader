"""What each broker-layer read of ``ohlc.close`` does today (#74).

These four are not copies of ``api/helpers/day_change``: the null / 0 /
string rules differ and some are not a previous close at all, so they are
pinned here, not merged. A change to any row is a behaviour change.
"""
from __future__ import annotations

import pytest

from backend.brokers.adapters.dhan_normalizers import _dhan_ohlc_last_price
from backend.brokers.broker_apis import _bmd_extract_lookups
from backend.brokers.broker_apis_backfill import _is_dead_raw_quote
from backend.brokers.registry import _quote_has_data

_ABSENT = object()


def _quote(close, **extra) -> dict:
    ohlc = {} if close is _ABSENT else {"close": close}
    return {"ohlc": ohlc, **extra}


# (ohlc.close, has data, backfilled close, dead at ltp 100, dhan last price)
_ROWS = [
    (_ABSENT, False, None, False, 0.0),
    (None, False, None, False, 0.0),
    (0, False, None, False, 0.0),
    ("0", False, None, False, 0.0),
    ("100", False, 100.0, True, 100.0),
    ("n/a", False, None, False, 0.0),
    (100.0, True, 100.0, True, 100.0),
]


@pytest.mark.parametrize("close,has_data,lookup,dead,dhan_lp", _ROWS)
def test_ohlc_close_rules(close, has_data, lookup, dead, dhan_lp):
    assert _quote_has_data({"NSE:X": _quote(close)}, ["NSE:X"]) is has_data
    closes, _ = _bmd_extract_lookups({"NSE:X": _quote(close)})
    assert closes.get("NSE:X") == lookup
    # No depth and no volume: dead only when close equals the ltp.
    assert _is_dead_raw_quote(_quote(close, last_price=100.0)) is dead
    assert _dhan_ohlc_last_price(_quote(close)) == dhan_lp


@pytest.mark.parametrize("close,expected", [
    (_ABSENT, 90.0),   # no ohlc.close: top-level close_price is used
    (None, 90.0),
    (0, None),         # an explicit 0 does NOT fall back
    ("n/a", None),
])
def test_backfill_close_price_fallback(close, expected):
    closes, _ = _bmd_extract_lookups({"NSE:X": _quote(close, close_price=90.0)})
    assert closes.get("NSE:X") == expected
