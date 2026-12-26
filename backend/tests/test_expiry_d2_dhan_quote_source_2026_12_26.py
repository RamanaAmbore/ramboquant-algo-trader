"""#110 D2: a Dhan account's expiry close can release and chase.

The Dhan (and Groww) account adapter returns `{}` for a quote. The hold
release price check and the chase depth read used the account adapter, so a
Dhan close never passed the price check and never priced an attempt. Both now
read through the market-data broker; placement stays on the account broker.
"""
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from backend.api.algo import chase as _chase  # noqa: F401  (import order)
from backend.api.algo import chase_broker, chase_quote_source as qs, order_release

KEY = "MCX:GOLDM26DEC130000CE"
QUOTE = {KEY: {"last_price": 812.0, "lower_circuit_limit": 400.0, "upper_circuit_limit": 1200.0,
               "depth": {"buy": [{"price": 810.0, "quantity": 5}],
                         "sell": [{"price": 814.0, "quantity": 5}]}}}


def _dhan():
    """Account adapter of a Dhan account: no quote data, as in production."""
    return MagicMock(name="dhan_account_broker", quote=MagicMock(return_value={}))


def _market(data=QUOTE):
    return MagicMock(name="market_data_broker", quote=MagicMock(return_value=data))


def test_characterise_dhan_account_adapter_alone_has_no_quote():
    """The pre-fix read (`account_broker.quote([key])`) gives nothing to price."""
    assert _dhan().quote([KEY]).get(KEY) is None


def test_quote_comes_from_the_market_data_broker_not_the_account_adapter():
    dhan, market = _dhan(), _market()
    assert qs.market_quote([KEY], dhan, market_broker=market) == QUOTE
    market.quote.assert_called_once_with([KEY])
    dhan.quote.assert_not_called()


def test_account_broker_is_the_fallback_only():
    acct = MagicMock(quote=MagicMock(return_value=QUOTE))
    assert qs.market_quote([KEY], acct, market_broker=_market({})) == QUOTE
    boom = MagicMock(quote=MagicMock(side_effect=RuntimeError("price broker down")))
    assert qs.market_quote([KEY], acct, market_broker=boom) == QUOTE
    assert qs.market_quote([KEY], _dhan(), market_broker=_market({})) == {}
    assert qs.market_quote([KEY], None, market_broker=boom) == {}
    with pytest.raises(RuntimeError):  # both failed: the caller's own error handling runs
        qs.market_quote([KEY], boom, market_broker=boom)


def test_chase_depth_for_a_dhan_account_reads_the_market_data_broker():
    dhan, market = _dhan(), _market()
    with patch.object(qs, "_market_data_broker", return_value=market), \
            patch("backend.api.algo.chase._get_broker", return_value=dhan):
        depth = chase_broker._get_depth("DH1234", "MCX", "GOLDM26DEC130000CE")
    assert depth["buy"][0]["price"] == 810.0 and depth["sell"][0]["price"] == 814.0
    dhan.quote.assert_not_called()
    dhan.place_order.assert_not_called()


def test_chase_depth_still_raises_when_nobody_has_the_quote():
    with patch.object(qs, "_market_data_broker", return_value=_market({})), \
            patch("backend.api.algo.chase._get_broker", return_value=_dhan()):
        with pytest.raises(ValueError, match="No quote data"):
            chase_broker._get_depth("DH1234", "MCX", "GOLDM26DEC130000CE")


@pytest.mark.asyncio
async def test_release_price_check_passes_for_a_dhan_account():
    row = SimpleNamespace(exchange="MCX", symbol="GOLDM26DEC130000CE", account="DH1234")
    dhan, market = _dhan(), _market()

    async def _noop():
        return None
    with patch.object(qs, "_market_data_broker", return_value=market), \
            patch("backend.api.routes.orders_helpers._ensure_tick_index", _noop), \
            patch("backend.api.routes.orders_helpers._TICK_INDEX",
                  {("MCX", "GOLDM26DEC130000CE"): 0.5}):
        ok, price, why = await order_release._release_verify_price(dhan, row)
    assert ok is True and 810.0 <= price <= 814.0, why
    dhan.quote.assert_not_called()
