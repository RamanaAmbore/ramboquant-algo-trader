"""Closed-hours underlying spots must outlive the one-hour live LKG window.

`_frozen_spots` feeds `row.underlying_ltp` on the closed-hours snapshot path,
and every option's model value needs it. It read the last-known-good cache
with the default 3600 s age limit, so an hour after the close (or after a
restart that re-warmed the cache) the spots vanished, each option lost its
model value and P:2 fell back to the actual Day P&L with the `*` gap marker,
flipping back when the cache warmed again. The other closed-hours readers
(`quote_helpers`, `quote_sparkline`) already use 24 h.
"""
import time

import pytest

from backend.api.routes import positions_spots as ps
from backend.brokers import broker_apis, broker_last_good as lkg


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    with lkg._LAST_GOOD_LTP_LOCK:
        saved = dict(lkg._LAST_GOOD_LTP)
        lkg._LAST_GOOD_LTP.clear()
    monkeypatch.setattr("backend.brokers.kite_ticker.get_ticker",
                        lambda: type("T", (), {"get_ltp_by_sym": lambda self, s: None})())
    yield
    with lkg._LAST_GOOD_LTP_LOCK:
        lkg._LAST_GOOD_LTP.clear()
        lkg._LAST_GOOD_LTP.update(saved)


def _age(symbol, exchange, seconds, price):
    lkg.record_good_ltp(symbol, price, exchange=exchange)
    key = lkg._lkg_key(symbol, exchange)
    with lkg._LAST_GOOD_LTP_LOCK:
        lkg._LAST_GOOD_LTP[key] = (time.time() - seconds, price)


def test_a_spot_recorded_two_hours_ago_still_feeds_the_closed_hours_path():
    _age("GOLD26DECFUT", "MCX", 2 * 3600, 131500.0)
    assert ps._frozen_spots({"MCX:GOLD26DECFUT"}) == {"MCX:GOLD26DECFUT": 131500.0}
    assert broker_apis.get_last_good_ltp("GOLD26DECFUT", exchange="MCX") is None  # live window unchanged


def test_a_spot_older_than_a_day_is_still_a_marked_gap_not_a_stale_price():
    _age("GOLD26DECFUT", "MCX", 25 * 3600, 131500.0)
    assert ps._frozen_spots({"MCX:GOLD26DECFUT"}) == {}


def test_a_cold_cache_stays_absent_never_zero():
    assert ps._frozen_spots({"MCX:GOLD26DECFUT", "NSE:NIFTY 50"}) == {}
