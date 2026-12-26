"""#111 (MCX expiry audit G1): a deadline close crosses a wide or one-sided book.

Characterises the legacy chase price first (it stops short of the touch and
rests on the only side of a one-sided book), then pins the deadline-close
price for expiry closes and that every other chase is unchanged.
"""

from datetime import datetime, timezone
from unittest.mock import patch

import pytest

import backend.api.algo.chase as chase
from backend.api.algo import chase_close_pricing as ccp
from backend.api.algo.chase import ChaseConfig
from backend.api.algo.chase_close_pricing import close_price_for_attempt as cpa


def _depth(bid=0.0, ask=0.0, band=None):
    d = {"buy": [{"price": bid, "quantity": 1}] if bid else [],
         "sell": [{"price": ask, "quantity": 1}] if ask else []}
    if band:
        d[ccp.BAND_KEY] = band
    return d


def _cfg(deadline=True, intent="close", attempts=10, step=0.25):
    cfg = ChaseConfig(exchange="MCX", aggression_step=step, max_attempts=attempts, intent=intent)
    if deadline:
        cfg.rejection_hold_policy = {"mode": "x"}
        cfg.rejection_hold_close_time_utc = datetime(2026, 12, 31, 18, 25, tzinfo=timezone.utc)
    return cfg


def _on_tick(px, tick):
    return abs(round(px / tick) * tick - px) < 1e-6


# ── characterisation: the legacy price (still what non-close chases get) ──

@pytest.mark.parametrize("side,expected_gap", [("SELL", 1), ("BUY", 1)])
def test_legacy_price_never_reaches_the_touch_on_a_wide_book(side, expected_gap):
    with patch.object(chase, "_tick_size_sync", return_value=1.0):
        px = chase._calc_limit_price(_depth(1800, 2400), side, 10, 0.25, "MCX", "GOLDM")
    touch = 1800 if side == "SELL" else 2400
    assert abs(px - touch) >= expected_gap and px != touch


def test_legacy_one_sided_sell_rests_at_the_ask():
    assert chase._calc_limit_price(_depth(0, 2400), "SELL", 10, 0.25) == 2400
    assert chase._calc_limit_price(_depth(1800, 0), "BUY", 10, 0.25) == 1800


# ── pure function: two-sided book ──

@pytest.mark.parametrize("tick", [0.05, 0.5, 1.0])
@pytest.mark.parametrize("bid,ask", [(1800.0, 2400.0), (100.0, 100.5), (12.0, 13.0)])
def test_two_sided_before_final_attempts_is_legacy(tick, bid, ask):
    for attempt in range(1, 7):
        for side in ("SELL", "BUY"):
            assert cpa(side=side, best_bid=bid, best_ask=ask, tick=tick,
                       attempt=attempt, max_attempts=10) is None


@pytest.mark.parametrize("tick", [0.05, 0.5, 1.0])
@pytest.mark.parametrize("bid,ask", [(1800.0, 2400.0), (100.0, 101.0), (12.0, 13.0)])
def test_final_attempts_cross_to_touch_then_bounded_through(tick, bid, ask):
    sells = [cpa(side="SELL", best_bid=bid, best_ask=ask, tick=tick, attempt=a, max_attempts=10)
             for a in range(7, 11)]
    buys = [cpa(side="BUY", best_bid=bid, best_ask=ask, tick=tick, attempt=a, max_attempts=10)
            for a in range(7, 11)]
    assert sells[0] == bid and buys[0] == ask          # first final attempt: AT the touch
    assert sells == sorted(sells, reverse=True) and sells[-1] < bid   # then through it
    assert buys == sorted(buys) and buys[-1] > ask
    # bounded: never more than max(1 tick, 1% of the touch) through
    assert bid - sells[-1] <= max(tick, bid * 0.01) + 1e-6
    assert buys[-1] - ask <= max(tick, ask * 0.01) + 1e-6
    assert all(_on_tick(p, tick) and p > 0 for p in sells + buys)


def test_through_distance_is_capped_however_many_final_attempts():
    px = cpa(side="SELL", best_bid=2000.0, best_ask=2100.0, tick=1.0, attempt=50,
             max_attempts=50, final_attempts=40)
    assert px == 1980.0   # 1% of 2000, not 39 steps


def test_price_band_is_never_breached():
    assert cpa(side="BUY", best_bid=100.0, best_ask=110.0, tick=0.5, attempt=10,
               max_attempts=10, band=(90.0, 110.2)) == 110.0
    assert cpa(side="SELL", best_bid=100.0, best_ask=110.0, tick=0.5, attempt=10,
               max_attempts=10, band=(99.8, 120.0)) == 100.0
    # no band in the quote: unclamped
    assert cpa(side="BUY", best_bid=100.0, best_ask=110.0, tick=0.5, attempt=10,
               max_attempts=10, band=(0.0, 0.0)) > 110.0


def test_sell_price_never_below_one_tick():
    assert cpa(side="SELL", best_bid=0.05, best_ask=0.2, tick=0.05, attempt=10, max_attempts=10) == 0.05


# ── pure function: one-sided and empty books ──

@pytest.mark.parametrize("tick", [0.05, 0.5, 1.0])
def test_sell_with_no_bid_prices_below_the_ask_and_walks_down(tick):
    pxs = [cpa(side="SELL", best_bid=0.0, best_ask=2400.0, tick=tick, attempt=a, max_attempts=10)
           for a in range(1, 11)]
    assert pxs[0] < 2400.0                       # not resting AT the ask
    assert pxs == sorted(pxs, reverse=True) and pxs[-1] < pxs[0]
    assert pxs[-1] >= 2400.0 * 0.95 - 1e-6       # bounded at 5% off the only side
    assert all(_on_tick(p, tick) for p in pxs)


@pytest.mark.parametrize("tick", [0.05, 0.5, 1.0])
def test_buy_with_no_ask_prices_above_the_bid_and_walks_up(tick):
    pxs = [cpa(side="BUY", best_bid=1800.0, best_ask=0.0, tick=tick, attempt=a, max_attempts=10)
           for a in range(1, 11)]
    assert pxs[0] > 1800.0
    assert pxs == sorted(pxs) and pxs[-1] > pxs[0]
    assert pxs[-1] <= 1800.0 * 1.05 + 1e-6
    assert all(_on_tick(p, tick) for p in pxs)


def test_one_sided_respects_the_band():
    assert cpa(side="BUY", best_bid=1800.0, best_ask=0.0, tick=1.0, attempt=10,
               max_attempts=10, band=(1500.0, 1820.0)) == 1820.0


def test_empty_book_has_no_price():
    for side in ("SELL", "BUY"):
        assert cpa(side=side, best_bid=0.0, best_ask=0.0, tick=1.0, attempt=10, max_attempts=10) is None


# ── wrapper: scope ──

def test_is_deadline_close_only_for_expiry_close_cfg():
    assert ccp.is_deadline_close(_cfg())
    assert not ccp.is_deadline_close(_cfg(deadline=False))            # loss-agent / manual close
    assert not ccp.is_deadline_close(_cfg(intent=None))               # an open, even with the fields
    assert not ccp.is_deadline_close(ChaseConfig())


@pytest.mark.parametrize("cfg", [_cfg(deadline=False), _cfg(intent=None), ChaseConfig(exchange="MCX")])
@pytest.mark.parametrize("depth", [_depth(1800, 2400), _depth(0, 2400), _depth(1800, 0), _depth()])
@pytest.mark.parametrize("side", ["SELL", "BUY"])
def test_non_deadline_chases_are_unchanged(cfg, depth, side):
    with patch.object(chase, "_tick_size_sync", return_value=1.0):
        for attempt in range(1, cfg.max_attempts + 1):
            legacy = chase._calc_limit_price(depth, side, attempt, cfg.aggression_step,
                                             exchange=cfg.exchange, symbol="GOLDM")
            assert ccp.price_for_attempt(depth, side, attempt, cfg, "GOLDM") == legacy
            assert not ccp.skips_tick_progression(cfg, attempt, depth)


def test_deadline_close_wrapper_prices_wide_and_one_sided_books():
    cfg = _cfg()
    with patch.object(chase, "_tick_size_sync", return_value=1.0):
        wide = _depth(1800, 2400)
        early = ccp.price_for_attempt(wide, "SELL", 3, cfg, "GOLDM")
        assert early == chase._calc_limit_price(wide, "SELL", 3, 0.25, "MCX", "GOLDM")
        assert ccp.price_for_attempt(wide, "SELL", 7, cfg, "GOLDM") == 1800
        assert ccp.price_for_attempt(wide, "SELL", 10, cfg, "GOLDM") == 1785   # 3 x 5, cap 18
        assert ccp.price_for_attempt(wide, "BUY", 7, cfg, "GOLDM") == 2400
        assert ccp.price_for_attempt(wide, "BUY", 10, cfg, "GOLDM") == 2418
        assert ccp.price_for_attempt(_depth(0, 2400), "SELL", 1, cfg, "GOLDM") == 2388
        assert ccp.price_for_attempt(_depth(), "SELL", 10, cfg, "GOLDM") == 0   # legacy: wait
        banded = _depth(1800, 2400, band=(1000.0, 2405.0))
        assert ccp.price_for_attempt(banded, "BUY", 10, cfg, "GOLDM") == 2405


def test_wrapper_falls_back_to_legacy_when_pricing_raises():
    cfg, wide = _cfg(), _depth(1800, 2400)
    with patch.object(chase, "_tick_size_sync", return_value=1.0), \
         patch.object(ccp, "close_price_for_attempt", side_effect=RuntimeError("boom")):
        assert ccp.price_for_attempt(wide, "SELL", 10, cfg, "GOLDM") == \
            chase._calc_limit_price(wide, "SELL", 10, 0.25, "MCX", "GOLDM")


# ── the 1-tick progression guard must not pull a close back to the touch ──

def test_progression_guard_skipped_for_deadline_close_pricing():
    cfg, wide = _cfg(), _depth(1800, 2400)
    with patch.object(chase, "_tick_size_sync", return_value=1.0):
        # capped through-price repeats: stays through the touch, not clamped to 2400
        assert chase._ch_apply_min_tick_progression(2418, 2418, 10, "BUY", cfg, "GOLDM", wide) == 2418
        assert chase._ch_apply_min_tick_progression(2280, 2280, 10, "SELL", cfg, "GOLDM",
                                                    _depth(0, 2400)) == 2280
        # before the final attempts on a two-sided book the guard still works
        assert chase._ch_apply_min_tick_progression(2000, 2000, 3, "SELL", cfg, "GOLDM", wide) == 1999
        # and always for a non-deadline chase
        plain = _cfg(deadline=False)
        assert chase._ch_apply_min_tick_progression(2400, 2400, 10, "BUY", plain, "GOLDM", wide) == 2400
        assert chase._ch_apply_min_tick_progression(2000, 2000, 10, "BUY", plain, "GOLDM", wide) == 2001


# ── _get_depth carries the price band only when the quote has one ──

class _Broker:
    def __init__(self, q):
        self._q = q

    def quote(self, keys):
        return {keys[0]: self._q}


def test_get_depth_attaches_band_when_present_and_is_unchanged_otherwise():
    plain = {"buy": [{"price": 1.0}], "sell": []}
    with patch.object(chase, "_get_broker", return_value=_Broker({"depth": plain})):
        assert chase._get_depth("ACC", "MCX", "GOLDM") is plain
    q = {"depth": plain, "lower_circuit_limit": 900.0, "upper_circuit_limit": 2500.0}
    with patch.object(chase, "_get_broker", return_value=_Broker(q)):
        d = chase._get_depth("ACC", "MCX", "GOLDM")
    assert d[ccp.BAND_KEY] == (900.0, 2500.0) and d["buy"] == plain["buy"]
    assert ccp.BAND_KEY not in plain
