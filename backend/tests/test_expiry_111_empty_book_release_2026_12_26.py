"""#111: an expiry close on an EMPTY book (no bid, no ask) is still released
and priced inside the intrinsic bound.

Characterised first: the chase already prices an empty book off intrinsic
(#110 R7), but the hold release ran before it and refused a quote with no
bid, no ask and no last price ("no live price"). The row stayed HELD on every
sweep, so the chase that would have crossed at intrinsic never started.
"""
from datetime import date, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from zoneinfo import ZoneInfo

import pytest

from backend.api.algo import chase as _chase  # noqa: F401  (import order)
from backend.api.algo import chase_broker, chase_close_pricing as ccp
from backend.api.algo import chase_intrinsic_bound as ib, chase_quote_source as qs
from backend.api.algo import expiry_escalation, order_release
from backend.api.algo.expiry_close_resume import EXPIRY_HOLD_REASON, staging_detail
from backend.api.algo.order_hold import release_price

CE = "GOLDM26DEC130000CE"
OPT_KEY, FUT_KEY = f"MCX:{CE}", "MCX:GOLDM27FEBFUT"
TODAY = date(2026, 12, 29)
NOW = datetime(2026, 12, 29, 23, 40, tzinfo=ZoneInfo("Asia/Kolkata"))
S = 130500.0           # underlying: the call is 500 in the money
TICK = 0.5
# Kite's shape for a book with nobody in it: five zero levels a side.
EMPTY_DEPTH = {"buy": [{"price": 0, "quantity": 0, "orders": 0}] * 5,
               "sell": [{"price": 0, "quantity": 0, "orders": 0}] * 5}


def _row(side="SELL", detail=None):
    return SimpleNamespace(
        id=11, account="ZG0790", symbol=CE, exchange="MCX", transaction_type=side, quantity=10,
        detail=staging_detail(EXPIRY_HOLD_REASON, "CHASE_HIGH") if detail is None else detail)


def _market(underlying=S, last=0.0):
    def _quote(keys):
        out = {}
        for k in keys:
            if k == FUT_KEY and underlying:
                out[k] = {"last_price": underlying}
            elif k == OPT_KEY:
                out[k] = {"last_price": last, "depth": EMPTY_DEPTH}
        return out
    return MagicMock(quote=MagicMock(side_effect=_quote))


class _Env:
    """Expiry day for `CE`, quotes from `market`, alerts captured."""

    def __init__(self, market):
        self.alerts: list = []
        self._patches = [
            patch.object(qs, "_market_data_broker", return_value=market),
            patch("backend.api.algo.grammar._real_expiry_date_for_symbol", return_value=TODAY),
            patch("backend.shared.helpers.date_time_utils.timestamp_indian", return_value=NOW),
            patch("backend.api.algo.derivatives.option_underlying_quote_key", return_value=FUT_KEY),
            patch("backend.api.algo.chase._tick_size_sync", return_value=TICK),
            patch("backend.api.routes.orders_helpers._ensure_tick_index", new_callable=AsyncMock),
            patch.dict("backend.api.routes.orders_helpers._TICK_INDEX", {("MCX", CE): TICK},
                       clear=True),
        ]

    def __enter__(self):
        for p in self._patches:
            p.start()
        lg = patch("backend.shared.helpers.alert_utils._DISPATCH_LOGGER")
        self._patches.append(lg)
        lg.start().critical.side_effect = lambda msg, extra=None: self.alerts.append(extra)
        return self

    def __exit__(self, *exc):
        for p in reversed(self._patches):
            p.stop()


@pytest.fixture(autouse=True)
def _fresh():
    expiry_escalation.reset_episodes()
    yield
    expiry_escalation.reset_episodes()


def test_characterise_the_release_price_check_refuses_an_empty_quote():
    assert release_price(0, 0, 0, TICK, 0.0, 1e12) == (False, None, "no live price")
    assert release_price(None, None, None, TICK, 0.0, 1e12) == (False, None, "no live price")


@pytest.mark.asyncio
@pytest.mark.parametrize("side,expected", [("SELL", 369.5), ("BUY", 630.5)])
async def test_empty_book_expiry_close_is_released_on_the_intrinsic_bound(side, expected):
    # intrinsic 500, allowance max(2% of 500, 0.1% of 130500) = 130.5
    with _Env(_market()) as env:
        ok, price, why = await order_release._release_verify_price(MagicMock(), _row(side))
    assert ok is True and price == expected and "intrinsic" in why
    assert env.alerts == []


@pytest.mark.asyncio
async def test_empty_book_without_an_underlying_price_stays_held_and_alerts_once():
    with _Env(_market(underlying=0.0)) as env:
        first = await order_release._release_verify_price(MagicMock(quote=lambda k: {}), _row())
        second = await order_release._release_verify_price(MagicMock(quote=lambda k: {}), _row())
    assert first == second == (False, None, "no live price and no intrinsic value")
    assert len(env.alerts) == 1 and env.alerts[0]["action_required"] is True
    assert CE in env.alerts[0]["body"]


@pytest.mark.asyncio
async def test_a_close_that_is_not_an_expiry_close_is_refused_as_before():
    market = _market()
    with _Env(market) as env:
        out = await order_release._release_verify_price(
            MagicMock(), _row(detail="Pending: agent close"))
    assert out == (False, None, "no live price")
    assert env.alerts == [] and [c.args[0] for c in market.quote.call_args_list] == [[OPT_KEY]]


@pytest.mark.asyncio
async def test_a_quote_with_a_last_price_is_released_as_before():
    market = _market(last=480.0)
    with _Env(market):
        out = await order_release._release_verify_price(MagicMock(), _row())
    assert out == (True, 480.0, "ok")
    assert [c.args[0] for c in market.quote.call_args_list] == [[OPT_KEY]]   # no extra quote


def _cfg(level="high"):
    return SimpleNamespace(intent="close", level=level, rejection_hold_policy={"after_min": 10},
                           rejection_hold_close_time_utc=None, max_attempts=10,
                           aggression_step=0.25, exchange="MCX")


@pytest.mark.parametrize("side,first,last", [("SELL", 487.0, 369.5), ("BUY", 513.0, 630.5)])
def test_the_deadline_chase_prices_an_empty_book_inside_the_bound_on_every_attempt(side, first, last):
    """The whole path the released row then takes: Kite-shaped empty depth,
    intrinsic attached in the depth fetch, price per attempt."""
    with _Env(_market()) as env, \
            patch("backend.api.algo.chase._get_broker", return_value=MagicMock(quote=lambda k: {})):
        depth = chase_broker._get_depth("ZG0790", "MCX", CE)
        prices = [ccp.price_for_attempt(depth, side, a, _cfg(), CE) for a in range(1, 11)]
    assert depth[ib.INTRINSIC_KEY] == (500.0, S)
    assert prices[0] == first and prices[-1] == last
    assert all(369.5 <= p <= 630.5 and p > 0 for p in prices)
    assert all(round(p / TICK, 6) == round(p / TICK) for p in prices)
    assert env.alerts == []


def test_the_deadline_chase_never_prices_an_empty_book_without_intrinsic():
    with _Env(_market(underlying=0.0)) as env, \
            patch("backend.api.algo.chase._get_broker", return_value=MagicMock(quote=lambda k: {})):
        depth = chase_broker._get_depth("ZG0790", "MCX", CE)
        prices = [ccp.price_for_attempt(depth, "SELL", a, _cfg(), CE) for a in (1, 2, 10)]
    assert prices == [0, 0, 0]              # the loop sends nothing for a price <= 0
    assert len(env.alerts) == 1             # one alert for the day, not one per attempt
