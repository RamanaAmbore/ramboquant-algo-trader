"""P0-3 (2026-12-15): Dhan weekly/monthly contracts share one Kite-form key.

Fixtures mirror real rows from images.dhan.co/api-data/api-scrip-master.csv
(verified 2026-12-15): BFO SENSEX-Dec2026-70000-CE exists for 2026-12-17
(sid 1178792) AND 2026-12-31 (sid 1129043); NFO NIFTY-Dec2026-20000-CE for
12-15 (52520), 12-22 (35028) and 12-29 (58644).
Also covers the Groww fail-closed order_type/product change.
"""
from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from backend.brokers.adapters import dhan as d
from backend.brokers.errors import BrokerInputError

_HDR = ("SEM_EXM_EXCH_ID,SEM_SEGMENT,SEM_SMST_SECURITY_ID,SEM_TRADING_SYMBOL,"
        "SEM_LOT_UNITS,SEM_EXPIRY_DATE,SEM_TICK_SIZE,SM_SYMBOL_NAME")


def _csv(rows):
    return "\n".join([_HDR] + [
        f"{e},{s},{sid},{ts},{lot},{exp},0.05,X" for e, s, sid, ts, lot, exp in rows])


_ROWS = [
    ("BSE", "D", "1178792", "SENSEX-Dec2026-70000-CE", "20", "2026-12-17 15:30:00"),
    ("BSE", "D", "1129043", "SENSEX-Dec2026-70000-CE", "20", "2026-12-31 15:30:00"),
    ("NSE", "D", "52520", "NIFTY-Dec2026-20000-CE", "75", "2026-12-15 15:30:00"),
    ("NSE", "D", "35028", "NIFTY-Dec2026-20000-CE", "75", "2026-12-22 15:30:00"),
    ("NSE", "D", "58644", "NIFTY-Dec2026-20000-CE", "75", "2026-12-29 15:30:00"),
    ("NSE", "D", "777", "RELIANCE-Dec2026-2900-CE", "250", "2026-12-29 15:30:00"),
    ("NSE", "E", "100", "RELIANCE", "1", "0001-01-01 00:00:00"),
]


@pytest.fixture
def loaded(monkeypatch):
    for _n in ("_DHAN_BY_EXCHANGE", "_DHAN_BY_SYMBOL", "_DHAN_BY_CONTRACT",
               "_DHAN_INSTRUMENTS_DATE"):
        monkeypatch.setattr(d, _n, getattr(d, _n))   # restored on teardown
    resp = MagicMock()
    resp.read.return_value = _csv(_ROWS).encode()
    resp.__enter__ = lambda s: s
    resp.__exit__ = MagicMock(return_value=False)
    data = None
    with patch.object(d, "urlopen", return_value=resp):
        data = d._load_dhan_instruments_unlocked()
    assert data is not None
    d._apply_dhan_instruments(data)
    monkeypatch.setattr(d, "_ensure_dhan_instruments", lambda: None)
    return data


def _kite_expiry(monkeypatch, value):
    monkeypatch.setattr(d, "_kite_expiry_for_symbol", lambda e, t, warm: value)


def test_contract_map_keeps_every_contract(loaded):
    assert len(loaded["by_contract"][("BFO", "SENSEX26DEC70000CE")]) == 2
    assert len(loaded["by_contract"][("NFO", "NIFTY26DEC20000CE")]) == 3
    # legacy map still last-row-wins (shape unchanged)
    assert ("BFO", "SENSEX26DEC70000CE") in loaded["by_symbol"]


def test_monthly_selected_by_kite_expiry_not_weekly(loaded, monkeypatch):
    _kite_expiry(monkeypatch, "2026-12-31")
    assert d._resolve_security_id("SENSEX26DEC70000CE", "BFO") == "1129043"
    _kite_expiry(monkeypatch, "2026-12-29")
    assert d._resolve_security_id("NIFTY26DEC20000CE", "NFO") == "58644"


def test_explicit_expiry_overrides_and_accepts_date(loaded, monkeypatch):
    import datetime as dt
    _kite_expiry(monkeypatch, "")
    assert d._resolve_security_id("NIFTY26DEC20000CE", "NFO",
                                  dt.date(2026, 12, 22)) == "35028"
    assert d._resolve_security_id("NIFTY26DEC20000CE", "NFO",
                                  "2026-12-15") == "52520"


def test_ambiguous_without_expiry_refuses(loaded, monkeypatch):
    _kite_expiry(monkeypatch, "")
    with pytest.raises(BrokerInputError) as ei:
        d._resolve_security_id("SENSEX26DEC70000CE", "BFO")
    assert "ambiguous" in str(ei.value).lower()


def test_expiry_matching_no_contract_refuses(loaded, monkeypatch):
    _kite_expiry(monkeypatch, "2026-12-25")
    with pytest.raises(BrokerInputError):
        d._resolve_security_id("NIFTY26DEC20000CE", "NFO")


def test_non_strict_returns_empty_never_raises(loaded, monkeypatch):
    _kite_expiry(monkeypatch, "")
    assert d._resolve_security_id("NIFTY26DEC20000CE", "NFO", strict=False) == ""


def test_unique_symbols_unchanged_no_expiry_needed(loaded, monkeypatch):
    def boom(*a, **k):
        raise AssertionError("expiry lookup must not run for unique symbols")
    monkeypatch.setattr(d, "_kite_expiry_for_symbol", boom)
    assert d._resolve_security_id("RELIANCE26DEC2900CE", "NFO") == "777"
    assert d._resolve_security_id("RELIANCE", "NSE") == "100"
    assert d._resolve_security_id("NOPE", "NSE") == ""


def _broker():
    conn = MagicMock()
    conn.account = "DH0001"
    return d.DhanBroker(conn)


def test_place_order_monthly_goes_to_monthly_sid(loaded, monkeypatch):
    _kite_expiry(monkeypatch, "2026-12-31")
    b = _broker()
    sdk = MagicMock()
    sdk.place_order.return_value = {"status": "success", "data": {"orderId": "9"}}
    b._conn.get_dhan_conn.return_value = sdk
    assert b.place_order(tradingsymbol="SENSEX26DEC70000CE", exchange="BFO",
                         transaction_type="BUY", quantity=20,
                         order_type="LIMIT", product="NRML", price=10.0) == "9"
    assert sdk.place_order.call_args.kwargs["security_id"] == "1129043"


def test_place_order_ambiguous_refuses_without_broker_call(loaded, monkeypatch):
    _kite_expiry(monkeypatch, "")
    b = _broker()
    sdk = MagicMock()
    b._conn.get_dhan_conn.return_value = sdk
    with pytest.raises(BrokerInputError):
        b.place_order(tradingsymbol="NIFTY26DEC20000CE", exchange="NFO",
                      transaction_type="BUY", quantity=75,
                      order_type="LIMIT", product="NRML", price=10.0)
    sdk.place_order.assert_not_called()


def test_margin_path_uses_expiry(loaded, monkeypatch):
    _kite_expiry(monkeypatch, "")
    b = _broker()
    sdk = MagicMock()
    sdk.margin_calculator.return_value = {"data": {"totalMargin": 5}}
    b._conn.get_dhan_conn.return_value = sdk
    b._margin_for_order({"tradingsymbol": "NIFTY26DEC20000CE", "exchange": "NFO",
                         "quantity": 75, "expiry": "2026-12-22"})
    assert sdk.margin_calculator.call_args.kwargs["security_id"] == "35028"
    # basket wrapper degrades ambiguous leg to total None, never a guess
    out = b.basket_order_margins([{"tradingsymbol": "NIFTY26DEC20000CE",
                                   "exchange": "NFO", "quantity": 75}])
    assert out[0]["total"] is None


def test_ltp_resolver_skips_ambiguous(loaded, monkeypatch):
    _kite_expiry(monkeypatch, "")
    seg, _ = d._resolve_dhan_ltp_symbols(["NFO:NIFTY26DEC20000CE", "NSE:RELIANCE"])
    assert sum(len(v) for v in seg.values()) == 1


def test_kite_expiry_lookup_from_cache(monkeypatch):
    inst = MagicMock(e="BFO", s="SENSEX26DEC70000CE", x="2026-12-31")
    cached = MagicMock(items=[inst])
    with patch("backend.api.cache.peek_stale", return_value=cached):
        assert d._kite_expiry_for_symbol("BFO", "SENSEX26DEC70000CE", False) == "2026-12-31"
        assert d._kite_expiry_for_symbol("NFO", "SENSEX26DEC70000CE", False) == ""
    with patch("backend.api.cache.peek_stale", return_value=None):
        assert d._kite_expiry_for_symbol("BFO", "X", False) == ""


# ── Groww fail-closed ────────────────────────────────────────────────
def _groww():
    from backend.brokers.adapters.groww import GrowwBroker
    conn = MagicMock()
    conn.account = "GW1"
    return GrowwBroker(conn)


@pytest.mark.parametrize("missing", [{"order_type": None}, {"product": None},
                                     {"order_type": "BOGUS"}, {"product": "BOGUS"}])
def test_groww_missing_or_unknown_type_product_refuses(missing):
    b = _groww()
    b.groww.place_order = MagicMock()
    kw = dict(tradingsymbol="RELIANCE", exchange="NSE", transaction_type="BUY",
              quantity=1, order_type="LIMIT", product="CNC", price=1.0)
    for k, v in missing.items():
        if v is None:
            kw.pop(k)
        else:
            kw[k] = v
    with pytest.raises(BrokerInputError):
        b.place_order(**kw)
    b.groww.place_order.assert_not_called()
