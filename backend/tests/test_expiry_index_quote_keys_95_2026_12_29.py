"""#95: the expiry engine reads index spot keys from the one shared map.

Kite's MIDCPNIFTY spot tradingsymbol is "NIFTY MID SELECT" ("NIFTY MIDCAP
SELECT (MIDCPNIFTY)" is only the instrument's display name). The engine's
own copy of the map quoted the display name, so no price came back.
"""
from types import SimpleNamespace
from unittest.mock import patch

from backend.api.algo import expiry
from backend.api.algo.derivatives_symbols import underlying_ltp_key


def test_engine_quotes_the_shared_key_and_maps_the_reply_back():
    asked: list = []

    class _Broker:
        def ltp(self, symbols):
            asked.extend(symbols)
            return {s: {"last_price": 100.0} for s in symbols}

    legs = [SimpleNamespace(exchange="NFO", underlying=u)
            for u in ("MIDCPNIFTY", "NIFTY", "RELIANCE")]
    with patch("backend.brokers.registry.get_market_data_broker", return_value=_Broker()):
        ltps = expiry.ExpiryEngine()._fetch_underlying_ltps(legs)

    assert sorted(asked) == sorted(underlying_ltp_key(p.underlying) for p in legs)
    assert "NSE:NIFTY MID SELECT" in asked
    assert ltps == {"MIDCPNIFTY": 100.0, "NIFTY": 100.0, "RELIANCE": 100.0}


def test_no_second_index_map_in_the_engine():
    from backend.api.algo.derivatives_symbols import _INDEX_LTP_KEY
    assert expiry._NSE_INDEX_QUOTE_KEYS is _INDEX_LTP_KEY
