"""LKG price cache is keyed by "EXCH:SYM" (MCX vs NCO shadow contracts share
tradingsymbols); dead quotes are flagged stale and never recorded."""
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.brokers import broker_apis
from backend.brokers.broker_apis import (
    get_last_good_ltp, get_last_good_quote, is_dead_quote,
    record_good_ltp, record_good_quote,
)


@pytest.fixture(autouse=True)
def _clean():
    with broker_apis._LAST_GOOD_LTP_LOCK:
        broker_apis._LAST_GOOD_LTP.clear()
    with broker_apis._LAST_GOOD_QUOTE_LOCK:
        broker_apis._LAST_GOOD_QUOTE.clear()
    yield
    with broker_apis._LAST_GOOD_LTP_LOCK:
        broker_apis._LAST_GOOD_LTP.clear()
    with broker_apis._LAST_GOOD_QUOTE_LOCK:
        broker_apis._LAST_GOOD_QUOTE.clear()


SYM = "GOLD27FEBFUT"
_PAYLOAD = {"open": 1.0, "close": 126000.0, "volume": 10, "oi": 5}


class TestScopedKeys:
    def test_key_shape(self):
        record_good_ltp(SYM, 126580.0, exchange="MCX")
        assert list(broker_apis._LAST_GOOD_LTP) == ["MCX:" + SYM]

    def test_nco_write_does_not_alter_mcx(self):
        record_good_ltp(SYM, 126580.0, exchange="MCX")
        record_good_ltp(SYM, 161600.0, exchange="NCO")
        record_good_quote(SYM, dict(_PAYLOAD, close=126000.0), exchange="MCX")
        record_good_quote(SYM, dict(_PAYLOAD, close=161600.0), exchange="NCO")
        assert get_last_good_ltp(SYM, exchange="MCX") == 126580.0
        assert get_last_good_ltp(SYM, exchange="NCO") == 161600.0
        assert get_last_good_quote(SYM, exchange="MCX")["close"] == 126000.0
        assert get_last_good_quote("NCO:" + SYM)["close"] == 161600.0

    def test_mcx_read_never_returns_nco_value(self):
        record_good_ltp(SYM, 161600.0, exchange="NCO")
        assert get_last_good_ltp(SYM, exchange="MCX") is None
        assert get_last_good_ltp("MCX:" + SYM) is None
        assert get_last_good_quote(SYM, exchange="MCX") is None

    def test_unscoped_read_prefers_mcx_over_nco(self):
        record_good_ltp(SYM, 161600.0, exchange="NCO")
        record_good_ltp(SYM, 126580.0, exchange="MCX")
        assert get_last_good_ltp(SYM) == 126580.0

    def test_equity_and_bare_unchanged(self):
        record_good_ltp("RELIANCE", 2900.0)
        assert get_last_good_ltp("RELIANCE") == 2900.0
        assert get_last_good_ltp("RELIANCE", exchange="NSE") == 2900.0
        record_good_ltp("INFY", 1500.0, exchange="NSE")
        assert get_last_good_ltp("INFY", exchange="NSE") == 1500.0
        assert get_last_good_ltp("INFY") == 1500.0


class TestDeadQuote:
    def test_dead(self):
        assert is_dead_quote(161600, 161600, 0, None, None)
        assert is_dead_quote(161600, 161600, 0, 0, 0)

    def test_not_dead_variants(self):
        assert not is_dead_quote(10.5, 10.0, 0, None, None)      # moved off close
        assert not is_dead_quote(10.0, 10.0, 0, 9.5, None)       # one-sided depth
        assert not is_dead_quote(10.0, 10.0, 3, None, None)      # traded
        assert not is_dead_quote(0, 0, 0, None, None)            # no price at all

    def test_bmd_does_not_record_dead_quote(self):
        q = {"MCX:" + SYM: {"last_price": 161600.0, "ohlc": {"close": 161600.0},
                            "volume": 0, "depth": {"buy": [], "sell": []}}}
        lk_close, lk_ltp = broker_apis._bmd_extract_lookups(q)
        assert lk_ltp  # still usable for the live patch
        assert get_last_good_ltp(SYM, exchange="MCX") is None

    def test_bmd_records_live_quote_scoped(self):
        q = {"MCX:" + SYM: {"last_price": 126580.0, "ohlc": {"close": 126000.0},
                            "volume": 40, "depth": {}}}
        broker_apis._bmd_extract_lookups(q)
        assert get_last_good_ltp(SYM, exchange="MCX") == 126580.0
        assert get_last_good_ltp(SYM, exchange="NCO") is None


class TestBatchRoute:
    def _row(self, key, q):
        from backend.api.routes.quote import _build_live_batch_row
        km = MagicMock()
        km.input_to_broker = {key: key}
        return _build_live_batch_row(key, {key: q}, km)

    def test_dead_quote_marked_stale(self):
        row = self._row("NCO:" + SYM, {
            "last_price": 161600.0, "ohlc": {"close": 161600.0}, "volume": 0,
            "depth": {"buy": [{"price": 0, "quantity": 0}], "sell": []},
        })
        assert row.stale is True

    def test_illiquid_live_option_not_stale(self):
        # volume 0 but one-sided depth
        row = self._row("MCX:GOLD26DEC125000CE", {
            "last_price": 50.0, "ohlc": {"close": 50.0}, "volume": 0,
            "depth": {"buy": [{"price": 45.0, "quantity": 1}], "sell": []},
        })
        assert row.stale is False
        # volume 0, no depth, but ltp moved off close (not the dead shape)
        row2 = self._row("MCX:GOLD26DEC125000CE", {
            "last_price": 52.0, "ohlc": {"close": 50.0}, "volume": 0, "depth": {},
        })
        assert row2.stale is False

    def test_normal_live_not_stale_and_missing_stale(self):
        row = self._row("MCX:" + SYM, {
            "last_price": 126580.0, "ohlc": {"close": 126000.0}, "volume": 99,
            "depth": {"buy": [{"price": 126570.0, "quantity": 1}],
                      "sell": [{"price": 126590.0, "quantity": 1}]},
        })
        assert row.stale is False
        from backend.api.routes.quote import _build_live_batch_row
        km = MagicMock(); km.input_to_broker = {}
        assert _build_live_batch_row("NSE:X", {}, km).stale is True

    def test_record_live_batch_lkg_scoped_and_skips_dead(self):
        from backend.api.routes.quote import _record_live_batch_lkg
        _record_live_batch_lkg("MCX:" + SYM, SYM, 126580.0, 1.0, 126000.0, 10, 5, 580.0, 0.4, 126570.0, 126590.0)
        _record_live_batch_lkg("NCO:" + SYM, SYM, 161600.0, 161600.0, 161600.0, 0, 0, 0.0, 0.0, None, None)
        assert get_last_good_ltp(SYM, exchange="MCX") == 126580.0
        assert get_last_good_ltp(SYM, exchange="NCO") is None
        assert get_last_good_quote(SYM, exchange="NCO") is None
        assert get_last_good_quote(SYM, exchange="MCX")["volume"] == 10

    def test_closed_hours_warm_persist_scoped_and_skips_dead(self):
        from backend.api.routes.quote import _persist_one_closed_hours_quote
        live = {"last_price": 126580.0, "ohlc": {"open": 1.0, "close": 126000.0}, "volume": 9, "depth": {}}
        dead = {"last_price": 161600.0, "ohlc": {"open": 161600.0, "close": 161600.0}, "volume": 0, "depth": {}}
        assert _persist_one_closed_hours_quote("MCX:" + SYM, live) is True
        assert _persist_one_closed_hours_quote("NCO:" + SYM, dead) is False
        assert get_last_good_ltp(SYM, exchange="MCX") == 126580.0
        assert get_last_good_ltp(SYM, exchange="NCO") is None

    @pytest.mark.asyncio
    async def test_closed_hours_nco_request_never_gets_mcx_or_reverse(self):
        from backend.api.routes.quote import _serve_closed_hours_batch
        record_good_ltp(SYM, 126580.0, exchange="MCX")
        record_good_quote(SYM, dict(_PAYLOAD), exchange="MCX")
        km = MagicMock()
        km.input_to_broker = {"NCO:" + SYM: "NCO:" + SYM, "MCX:" + SYM: "MCX:" + SYM}
        with patch("backend.api.routes.quote._maybe_warm_closed_hours_quotes", new=AsyncMock()):
            resp = await _serve_closed_hours_batch(["NCO:" + SYM, "MCX:" + SYM], km)
        by = {r.exchange: r for r in resp.items}
        assert by["MCX"].ltp == 126580.0
        assert by["NCO"].ltp == 0.0


class TestTokenWalkAndLtpPatch:
    def test_nco_walk_checks_mcx_first(self):
        from backend.api.routes.quote import _exchange_walk_order
        assert _exchange_walk_order("NCO")[:2] == ["MCX", "NCO"]
        assert _exchange_walk_order("MCX")[0] == "MCX"
        assert _exchange_walk_order("NSE")[:2] == ["NSE", "BSE"]

    def test_ltp_patch_scopes_by_row_exchange(self):
        import pandas as pd
        from backend.api.helpers.ltp_patch import _row_exchange
        df = pd.DataFrame({"tradingsymbol": [SYM, SYM], "exchange": ["MCX", "NCO"]})
        assert _row_exchange(df, 0) == "MCX"
        assert _row_exchange(df, 1) == "NCO"
        assert _row_exchange(pd.DataFrame({"tradingsymbol": [SYM]}), 0) is None
