"""#110 R7: deadline-close prices are bounded by intrinsic value.

Characterised first: on a thin book the deadline price followed the book
only. A SELL walked 5% below a stray ask or sat at a stray bid far under
intrinsic; a BUY crossed to an ask far above it; an empty book had no price
and the chase waited silently.
"""
from datetime import date, datetime
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from zoneinfo import ZoneInfo

import pytest

from backend.api.algo import chase as _chase  # noqa: F401  (import order)
from backend.api.algo import chase_broker, chase_close_pricing as ccp
from backend.api.algo import chase_intrinsic_bound as ib, chase_quote_source as qs
from backend.api.algo import expiry_escalation
from backend.shared.helpers.expiry_seeds import EXPIRY_SEEDS

CE, PE = "GOLDM26DEC130000CE", "GOLDM26DEC130000PE"
TODAY = date(2026, 12, 29)
NOW = datetime(2026, 12, 29, 23, 40, tzinfo=ZoneInfo("Asia/Kolkata"))
S = 130500.0           # underlying: the call is 500 in the money
TICK = 0.5


def _cfg(max_attempts=10):
    return SimpleNamespace(intent="close", level="high", rejection_hold_policy={"after_min": 10},
                           rejection_hold_close_time_utc=None, max_attempts=max_attempts,
                           aggression_step=0.25, exchange="MCX")


def _depth(bid=0.0, ask=0.0, intrinsic=None):
    d = {"buy": [{"price": bid, "quantity": 1}] if bid else [],
         "sell": [{"price": ask, "quantity": 1}] if ask else []}
    if intrinsic is not None:
        d[ib.INTRINSIC_KEY] = (intrinsic, S)
    return d


def _price(depth, side, attempt, max_attempts=10):
    with patch("backend.api.algo.chase._tick_size_sync", return_value=TICK):
        return ccp.price_for_attempt(depth, side, attempt, _cfg(max_attempts), CE)


@pytest.fixture(autouse=True)
def _fresh():
    expiry_escalation.reset_episodes()
    yield
    expiry_escalation.reset_episodes()


def test_bounds_use_the_larger_of_the_two_allowances():
    # intrinsic 500: 2% = 10, 0.1% of 130500 = 130.5 -> allowance 130.5
    assert ib.bounds(500.0, S, TICK, 2.0, 0.1) == (369.5, 630.5)
    # deep in the money, intrinsic 20000: 2% = 400 wins
    assert ib.bounds(20000.0, S, TICK, 2.0, 0.1) == (19600.0, 20400.0)
    # out of the money: SELL floor is one tick, BUY cap is the minimum allowance
    assert ib.bounds(0.0, S, TICK, 2.0, 0.1) == (TICK, 130.5)
    assert ib.intrinsic_value("CE", 130000, S) == 500 and ib.intrinsic_value("PE", 130000, S) == 0
    assert ib.intrinsic_value("PE", 131000, S) == 500


def test_characterise_without_intrinsic_the_price_follows_a_stray_book():
    assert _price(_depth(bid=100.0, ask=520.0), "SELL", 10) < 369.5      # dumped at the stray bid
    assert _price(_depth(bid=480.0, ask=2000.0), "BUY", 10) > 630.5     # paid the stray ask


@pytest.mark.parametrize("attempt", [1, 5, 7, 10])
def test_sell_is_never_below_and_buy_never_above_the_bound(attempt):
    assert _price(_depth(bid=100.0, ask=520.0, intrinsic=500.0), "SELL", attempt) >= 369.5
    assert _price(_depth(bid=480.0, ask=2000.0, intrinsic=500.0), "BUY", attempt) <= 630.5


def test_a_fair_two_sided_book_is_priced_exactly_as_before():
    for attempt in (1, 6, 7, 10):
        for side in ("SELL", "BUY"):
            assert _price(_depth(bid=495.0, ask=505.0, intrinsic=500.0), side, attempt) == \
                _price(_depth(bid=495.0, ask=505.0), side, attempt)


def test_empty_book_is_anchored_on_intrinsic_and_walks_to_the_bound():
    sells = [_price(_depth(intrinsic=500.0), "SELL", a) for a in (1, 5, 10)]
    buys = [_price(_depth(intrinsic=500.0), "BUY", a) for a in (1, 5, 10)]
    assert sells[0] <= 500.0 and sells == sorted(sells, reverse=True) and sells[-1] == 369.5
    assert buys[0] >= 500.0 and buys == sorted(buys) and buys[-1] == 630.5
    assert all(round(p / TICK, 6) == round(p / TICK) for p in sells + buys)   # tick multiples


def test_one_sided_book_is_anchored_on_intrinsic_not_on_the_stray_side():
    sell = _price(_depth(ask=3000.0, intrinsic=500.0), "SELL", 10)    # only a silly ask
    buy = _price(_depth(bid=5.0, intrinsic=500.0), "BUY", 10)         # only a silly bid
    assert sell == 369.5 and buy == 630.5
    assert _price(_depth(ask=3000.0), "SELL", 10) > 2000.0            # characterise: before


def test_out_of_the_money_long_can_still_be_sold_for_a_tick():
    assert _price(_depth(intrinsic=0.0), "SELL", 10) == TICK
    assert _price(_depth(bid=2.0, ask=3.0, intrinsic=0.0), "SELL", 10) == \
        _price(_depth(bid=2.0, ask=3.0), "SELL", 10)


def test_tick_progression_is_skipped_where_intrinsic_priced_the_leg():
    assert ccp.skips_tick_progression(_cfg(), 1, _depth(intrinsic=500.0)) is True
    assert ccp.skips_tick_progression(_cfg(), 1, _depth()) is False


def test_empty_book_without_an_underlying_price_alerts_once():
    out = []
    with patch("backend.shared.helpers.alert_utils._DISPATCH_LOGGER") as lg:
        lg.critical.side_effect = lambda msg, extra=None: out.append(extra)
        assert _price(_depth(), "SELL", 3) <= 0
        _price(_depth(), "SELL", 4)
    assert len(out) == 1 and out[0]["action_required"] is True and CE in out[0]["body"]


def test_a_non_deadline_chase_is_never_bounded():
    cfg = SimpleNamespace(intent=None, level="med", max_attempts=10, aggression_step=0.25,
                          exchange="MCX")
    with patch("backend.api.algo.chase._tick_size_sync", return_value=TICK):
        legacy = ccp.price_for_attempt(_depth(bid=100.0, ask=520.0), "SELL", 10, cfg, CE)
        assert ccp.price_for_attempt(_depth(bid=100.0, ask=520.0, intrinsic=500.0), "SELL", 10,
                                     cfg, CE) == legacy


# ── the underlying is read in the threaded depth fetch ─────────────────────
def _quotes(keys):
    return {k: {"last_price": S} for k in keys}


def test_attach_reads_the_options_own_resolved_underlying_only_on_expiry_day():
    with patch("backend.api.algo.grammar._real_expiry_date_for_symbol", return_value=TODAY), \
            patch("backend.shared.helpers.date_time_utils.timestamp_indian", return_value=NOW), \
            patch("backend.api.algo.derivatives.option_underlying_quote_key",
                  return_value="MCX:GOLDM27FEBFUT") as key:
        seen = []
        d = ib.attach_intrinsic({"buy": [], "sell": []}, CE, lambda k: seen.append(k) or _quotes(k))
        assert d[ib.INTRINSIC_KEY] == (500.0, S) and seen == [["MCX:GOLDM27FEBFUT"]]
        key.assert_called_once_with(CE)
        assert ib.attach_intrinsic({}, PE, _quotes)[ib.INTRINSIC_KEY] == (0.0, S)
        assert ib.INTRINSIC_KEY not in ib.attach_intrinsic({}, "GOLDM27FEBFUT", _quotes)
        assert ib.INTRINSIC_KEY not in ib.attach_intrinsic({}, CE, lambda k: {})       # no price
        boom = MagicMock(side_effect=RuntimeError("quote down"))
        assert ib.attach_intrinsic({"x": 1}, CE, boom) == {"x": 1}                    # never raises
    with patch("backend.api.algo.grammar._real_expiry_date_for_symbol",
               return_value=date(2027, 1, 28)), \
            patch("backend.shared.helpers.date_time_utils.timestamp_indian", return_value=NOW):
        calls = []
        assert ib.INTRINSIC_KEY not in ib.attach_intrinsic({}, CE, lambda k: calls.append(k) or {})
        assert calls == []                                    # not expiring today: no extra quote


def test_get_depth_attaches_intrinsic_through_the_market_data_broker():
    opt_key, fut_key = f"MCX:{CE}", "MCX:GOLDM27FEBFUT"
    market = MagicMock(quote=MagicMock(side_effect=lambda keys: {
        k: ({"last_price": S} if k == fut_key else
            {"last_price": 510.0, "depth": {"buy": [{"price": 495.0}], "sell": [{"price": 505.0}]}})
        for k in keys}))
    account = MagicMock(quote=MagicMock(return_value={}))
    with patch.object(qs, "_market_data_broker", return_value=market), \
            patch("backend.api.algo.chase._get_broker", return_value=account), \
            patch("backend.api.algo.grammar._real_expiry_date_for_symbol", return_value=TODAY), \
            patch("backend.shared.helpers.date_time_utils.timestamp_indian", return_value=NOW), \
            patch("backend.api.algo.derivatives.option_underlying_quote_key", return_value=fut_key):
        depth = chase_broker._get_depth("ZG0790", "MCX", CE)
    assert depth[ib.INTRINSIC_KEY] == (500.0, S) and depth["buy"][0]["price"] == 495.0
    assert [c.args[0] for c in market.quote.call_args_list] == [[opt_key], [fut_key]]
    account.place_order.assert_not_called()


def test_settings_are_seeded_with_the_code_defaults():
    by_key = {row[1]: row for row in EXPIRY_SEEDS}
    assert by_key["expiry.close_intrinsic_slack_pct"][3] == ib._SLACK_PCT == 2.0
    assert by_key["expiry.close_intrinsic_min_slack_pct"][3] == ib._MIN_SLACK_PCT == 0.1
