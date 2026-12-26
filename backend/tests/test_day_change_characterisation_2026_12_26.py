"""#74 (DRV-17) characterisation: prev_close / day change % derived from the
broker's ``ohlc.close`` in the API layer.

Every copy is pinned for the null, zero, missing-ltp, closed-hours-snapshot
and live cases. The copies do NOT agree on null vs 0 and that is pinned, not
unified:

* quote batch / LKG payload / watchlist quote: close is ``None`` when the
  broker ships none, change and change_pct are ``0.0`` (never null).
* movers: prev_close is ``0.0`` (not None) and the row is skipped.
* options ``_prev_close_from_quote``: ``None``; a string ``"0"`` yields
  ``0.0`` and a non-numeric value yields ``None`` (the quote copies yield
  ``None`` and raise respectively).

The oracle below is the pre-extraction formula spelled out literally, so the
shared helper (`backend/api/helpers/day_change.py`) is held to the same bits.
"""
from types import SimpleNamespace

import pytest

from backend.api.helpers import day_change as dc
from backend.api.routes import quote_helpers as qh
from backend.api.routes import watchlist_movers_calc as mv
from backend.api.routes import watchlist_quotes as wq
from backend.api.routes.options_quote_helpers import _ltp_from_quote, _prev_close_from_quote


def _legacy_close_or_none(ohlc):
    return float(ohlc.get("close") or 0.0) or None


def _legacy_change(ltp, close):
    change = (ltp - close) if (close and ltp) else 0.0
    chg_pct = (change / close * 100.0) if close else 0.0
    return change, chg_pct


# name, quote, (ltp, close, change, change_pct) for the quote/LKG/watchlist copies
QUOTES = [
    ("live", {"last_price": 110.0, "ohlc": {"close": 100.0}}, (110.0, 100.0, 10.0, 10.0)),
    ("live_fraction", {"last_price": 101.37, "ohlc": {"close": 99.13}},
     (101.37, 99.13, 101.37 - 99.13, (101.37 - 99.13) / 99.13 * 100.0)),
    ("null_close", {"last_price": 110.0, "ohlc": {"close": None}}, (110.0, None, 0.0, 0.0)),
    ("no_ohlc", {"last_price": 110.0}, (110.0, None, 0.0, 0.0)),
    ("zero_close", {"last_price": 110.0, "ohlc": {"close": 0}}, (110.0, None, 0.0, 0.0)),
    ("string_zero_close", {"last_price": 110.0, "ohlc": {"close": "0"}}, (110.0, None, 0.0, 0.0)),
    ("missing_ltp", {"last_price": None, "ohlc": {"close": 100.0}}, (0.0, 100.0, 0.0, 0.0)),
    ("zero_ltp_closed_hours", {"last_price": 0, "ohlc": {"close": 100.0}}, (0.0, 100.0, 0.0, 0.0)),
    ("empty", {}, (0.0, None, 0.0, 0.0)),
    ("negative_move", {"last_price": 95.0, "ohlc": {"close": 100.0}}, (95.0, 100.0, -5.0, -5.0)),
]
IDS = [c[0] for c in QUOTES]


@pytest.mark.parametrize("name,q,exp", QUOTES, ids=IDS)
def test_quote_scalars_and_lkg_payload(name, q, exp):
    ltp, close, change, pct = exp
    got_ltp, got_close, _open, _vol, _oi = qh._qt_parse_quote_scalars(q)
    assert (got_ltp, got_close) == (ltp, close)
    assert type(got_close) is type(close)
    payload = qh._build_lkg_payload_from_quote(q)
    assert (payload["last_price"], payload["close"]) == (ltp, close)
    assert (payload["change"], payload["change_pct"]) == (change, pct)
    assert (payload["change"], payload["change_pct"]) == _legacy_change(ltp, close)
    assert isinstance(payload["change"], float) and isinstance(payload["change_pct"], float)


@pytest.mark.parametrize("name,q,exp", QUOTES, ids=IDS)
def test_live_change_and_shared_helper_match_legacy(name, q, exp):
    ltp, close, change, pct = exp
    assert qh._qt_live_change(ltp, close) == (change, pct)
    assert dc.day_change(ltp, close) == _legacy_change(ltp, close) == (change, pct)
    ohlc = q.get("ohlc") or {}
    assert dc.close_or_none(ohlc) == _legacy_close_or_none(ohlc) == close
    assert dc.close_or_zero(ohlc) == float(ohlc.get("close") or 0.0)


@pytest.mark.parametrize("name,q,exp", QUOTES, ids=IDS)
def test_watchlist_quote_row_without_eod(name, q, exp):
    ltp, close, change, pct = exp
    it = SimpleNamespace(id=7, tradingsymbol="GOLD", exchange="MCX")
    row = wq._build_watchlist_quote_row(it, "MCX:GOLDX", "GOLDX", {"MCX:GOLDX": q}, {})
    assert (row.ltp, row.close, row.change, row.change_pct) == (ltp, close, change, pct)
    assert row.stale is (not q or not ltp)


def test_watchlist_closed_hours_eod_substitution():
    """Closed-hours snapshot: a broker miss is filled from the last daily bar;
    the broker's own ohlc.close is kept when present, the bar's close is the
    reference only when the broker shipped none (then change is 0.0)."""
    it = SimpleNamespace(id=1, tradingsymbol="X", exchange="NSE")
    eod = {("X", "NSE"): {"close": 98.0, "open": 97.0, "high": 99.0, "low": 96.0}}
    row = wq._build_watchlist_quote_row(
        it, "NSE:X", "X", {"NSE:X": {"last_price": 0, "ohlc": {"close": 100.0}}}, eod)
    assert (row.ltp, row.close, row.change, row.change_pct, row.stale) == (98.0, 100.0, -2.0, -2.0, True)
    row = wq._build_watchlist_quote_row(it, "NSE:X", "X", {}, eod)
    assert (row.ltp, row.close, row.change, row.change_pct, row.stale) == (98.0, 98.0, 0.0, 0.0, True)
    assert (row.open, row.high, row.low) == (97.0, 99.0, 96.0)


MOVERS = [
    ("live", {"last_price": 110.0, "ohlc": {"close": 100.0}}, (110.0, 100.0), 10.0),
    ("live_fraction", {"last_price": 101.37, "ohlc": {"close": 99.13}}, (101.37, 99.13),
     (101.37 - 99.13) / 99.13 * 100.0),
    ("null_close", {"last_price": 110.0, "ohlc": {"close": None}}, (110.0, 0.0), None),
    ("zero_close", {"last_price": 110.0, "ohlc": {"close": 0}}, (110.0, 0.0), None),
    ("missing_ltp", {"last_price": None, "ohlc": {"close": 100.0}}, (0.0, 100.0), None),
    ("empty", {}, (0.0, 0.0), None),
]


@pytest.mark.parametrize("name,q,parsed,pct", MOVERS, ids=[m[0] for m in MOVERS])
def test_movers_copies_use_zero_not_none_and_skip(name, q, parsed, pct):
    ltp, prev, sym = mv._movers_parse_broker_quote("NSE:X", "NSE", q)
    assert (ltp, prev, sym) == (parsed[0], parsed[1], None)
    assert isinstance(prev, float)  # 0.0, never None
    rows = mv._force_movers_build_rows({"NSE:X": "X"}, {"NSE:X": q})
    if pct is None:
        assert rows == []  # a missing ltp or close skips the row
    else:
        assert len(rows) == 1
        r = rows[0]
        assert (r.last_price, r.previous_close, r.change_pct, r.peak_pct) == (parsed[0], parsed[1], pct, pct)


def test_movers_mcx_quote_symbol():
    assert mv._movers_parse_broker_quote("MCX:GOLDX", "MCX", {})[2] == "GOLDX"


OPTIONS = [
    ("live", {"last_price": 110.0, "ohlc": {"close": 100.0}}, 100.0, (110.0, "live")),
    ("null_close", {"last_price": 110.0, "ohlc": {"close": None}}, None, (110.0, "live")),
    ("zero_close", {"last_price": 110.0, "ohlc": {"close": 0}}, None, (110.0, "live")),
    ("missing_ltp", {"last_price": None, "ohlc": {"close": 100.0}}, 100.0, (100.0, "close")),
    ("closed_hours_zero_ltp", {"last_price": 0, "ohlc": {"close": 100.0}}, 100.0, (100.0, "close")),
    ("nothing", {"last_price": 0, "ohlc": {}}, None, (None, "none")),
    ("empty", {}, None, (None, "none")),
]


@pytest.mark.parametrize("name,q,prev,ltp", OPTIONS, ids=[o[0] for o in OPTIONS])
def test_options_prev_close_copy(name, q, prev, ltp):
    assert _prev_close_from_quote(q) == prev
    assert _ltp_from_quote(q) == ltp


def test_options_copy_differs_on_odd_inputs_and_is_left_alone():
    """Why `_prev_close_from_quote` does not call the shared accessor."""
    assert _prev_close_from_quote({"ohlc": {"close": "0"}}) == 0.0        # not None
    assert dc.close_or_none({"close": "0"}) is None
    assert _prev_close_from_quote({"ohlc": {"close": "abc"}}) is None     # swallowed
    with pytest.raises(ValueError):
        dc.close_or_none({"close": "abc"})
    with pytest.raises(ValueError):
        qh._qt_parse_quote_scalars({"ohlc": {"close": "abc"}})


def test_copies_call_the_shared_helper():
    """SSOT guard: the three identical copies no longer spell the formula."""
    import inspect
    for fn in (qh._build_lkg_payload_from_quote, qh._qt_live_change, wq._build_watchlist_quote_row):
        src = inspect.getsource(fn)
        assert "* 100.0" not in src and "day_change(" in src, fn.__name__
    for fn in (qh._qt_parse_quote_scalars, wq._resolve_watchlist_quote_prices):
        assert "close_or_none(" in inspect.getsource(fn), fn.__name__
    for fn in (mv._movers_parse_broker_quote, mv._force_movers_build_rows):
        assert "close_or_zero(" in inspect.getsource(fn), fn.__name__
