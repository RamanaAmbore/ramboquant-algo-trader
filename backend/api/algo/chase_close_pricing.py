"""Deadline-close chase pricing (#111, MCX expiry audit G1).

The ordinary chase price (`chase_broker._calc_limit_price`) walks from mid
toward the touch and stops short of it (aggression capped at 0.95), and on a
one-sided book it rests on the only side that exists (a SELL with no bid sits
at the ask). For an expiry-day close that must be flat before the exchange
closes, that can end UNFILLED on a wide or one-sided book.

This module prices ONLY a deadline close: `cfg.intent == "close"` and the
expiry-only rejection-hold fields set (`expiry._prepare_direct_chase`,
`order_release._chase_released` for an EXPIRY_CLOSE hold). Every other chase
(manual ticket, basket, loss-agent close, sweep) gets the legacy price
unchanged.

Rules, all tick-snapped and clamped to the exchange price band when the quote
carries one:
  - two-sided book, last `final_attempts` attempts: the first is AT the touch
    (SELL at best bid, BUY at best ask); each later one goes a bounded step
    THROUGH it, never more than `max_through_pct` of the touch in total.
  - one-sided book, every attempt: priced off the side that exists and walked
    toward the empty side (SELL below the ask, BUY above the bid), never more
    than `one_sided_max_pct` away in total.
  - empty book: no price (the loop waits one interval, as before), unless the
    depth carries the option's intrinsic value (R7, `chase_intrinsic_bound`):
    then every price is held inside the intrinsic bound and a book missing a
    side is anchored on intrinsic.

`close_price_for_attempt` is pure; `price_for_attempt` is the thin wrapper
the chase loop calls.
"""

from __future__ import annotations

import math

import backend.api.algo.chase as _c

BAND_KEY = "_price_band"  # (lower, upper) circuit limits, attached by _get_depth

_FINAL_ATTEMPTS = 4          # setting expiry.close_marketable_attempts
_STEP_PCT = 0.25             # % of touch per attempt through it
_MAX_THROUGH_PCT = 1.0       # setting expiry.close_max_through_pct
_ONE_SIDED_MAX_PCT = 5.0     # setting expiry.close_one_sided_max_pct


def is_deadline_close(cfg) -> bool:
    """True only for an expiry-day close chase (see module docstring)."""
    # #112: only the HIGH tier prices through the touch; a chase told to be
    # low/med (expiry cycle 1) stays passive. No level = as before.
    return (getattr(cfg, "intent", None) == "close"
            and (getattr(cfg, "level", None) or "high") == "high"
            and (getattr(cfg, "rejection_hold_policy", None) is not None
                 or getattr(cfg, "rejection_hold_close_time_utc", None) is not None))


def _snap(price: float, tick: float, up: bool) -> float:
    """Snap to a tick multiple in the given direction (never the wrong way)."""
    if tick <= 0:
        return price
    n = price / tick
    n = math.ceil(n - 1e-9) if up else math.floor(n + 1e-9)
    return round(n * tick, 4)


def _clamp_band(price: float, tick: float, band) -> float:
    """Keep `price` inside (lower, upper) circuit limits and at least 1 tick."""
    lo, hi = (band or (0, 0))[:2] if band else (0, 0)
    if hi and hi > 0 and price > hi:
        price = _snap(hi, tick, up=False)
    if lo and lo > 0 and price < lo:
        price = _snap(lo, tick, up=True)
    return max(price, tick if tick > 0 else 0.0)


def _through(ref: float, tick: float, steps: int, step_pct: float, max_pct: float) -> float:
    """Distance to move past `ref`: `steps` steps of step_pct%, at least one
    tick each, capped at max_pct% of ref (but never less than one tick)."""
    if steps <= 0:
        return 0.0
    step = max(tick, _snap(ref * step_pct / 100.0, tick, up=True))
    cap = max(tick, _snap(ref * max_pct / 100.0, tick, up=False))
    return min(steps * step, cap)


def close_price_for_attempt(
    *, side: str, best_bid: float, best_ask: float, tick: float,
    attempt: int, max_attempts: int, band=None,
    final_attempts: int = _FINAL_ATTEMPTS, step_pct: float = _STEP_PCT,
    max_through_pct: float = _MAX_THROUGH_PCT,
    one_sided_max_pct: float = _ONE_SIDED_MAX_PCT,
) -> "float | None":
    """Deadline-close limit price, or None when the legacy price applies
    (two-sided book before the final attempts) or no price exists (empty book)."""
    sell = side == "SELL"
    sign = -1.0 if sell else 1.0
    tick = tick if tick and tick > 0 else 0.05
    if best_bid > 0 and best_ask > 0:
        k = attempt - (max_attempts - final_attempts)
        if k <= 0:
            return None
        touch = best_bid if sell else best_ask
        dist = _through(touch, tick, k - 1, step_pct, max_through_pct)
        return _clamp_band(_snap(touch + sign * dist, tick, up=not sell), tick, band)
    ref = best_ask if sell else best_bid   # the only side that exists
    if ref <= 0:
        return None
    per_attempt = one_sided_max_pct / max(1, max_attempts)
    dist = _through(ref, tick, attempt, per_attempt, one_sided_max_pct)
    return _clamp_band(_snap(ref + sign * dist, tick, up=not sell), tick, band)


def _params() -> dict:
    try:
        from backend.shared.helpers.settings import get_float, get_int
        return {
            "final_attempts": max(1, get_int("expiry.close_marketable_attempts", _FINAL_ATTEMPTS)),
            "max_through_pct": max(0.0, get_float("expiry.close_max_through_pct", _MAX_THROUGH_PCT)),
            "one_sided_max_pct": max(0.0, get_float("expiry.close_one_sided_max_pct", _ONE_SIDED_MAX_PCT)),
        }
    except Exception:
        return {}


def price_for_attempt(depth: dict, transaction_type: str, attempt: int, cfg, symbol: str) -> float:
    """The chase loop's price: the deadline-close price when it applies, else
    exactly `_calc_limit_price` (looked up on the chase module so patches hold)."""
    legacy = _c._calc_limit_price(depth, transaction_type, attempt, cfg.aggression_step,
                                  exchange=cfg.exchange, symbol=symbol)
    if not is_deadline_close(cfg):
        return legacy
    try:
        bid, ask = _c._ch_extract_best_bid_ask(depth)
        px = close_price_for_attempt(
            side=transaction_type, best_bid=bid, best_ask=ask,
            tick=_c._tick_size_sync(cfg.exchange, symbol), attempt=attempt,
            max_attempts=cfg.max_attempts, band=depth.get(BAND_KEY), **_params())
        px = _intrinsic_bounded(px, legacy, depth, transaction_type, bid, ask, attempt, cfg, symbol)
    except Exception as e:  # pricing must never abort a live close
        _c.logger.warning(f"[CHASE] {symbol}: deadline-close pricing failed, legacy price used: {e}")
        return legacy
    if px is None:
        return legacy
    if px != legacy:
        _c.logger.info(f"[CHASE] {symbol} attempt {attempt}/{cfg.max_attempts}: deadline close "
                       f"{transaction_type} priced {px} (legacy {legacy}, bid {bid}, ask {ask})")
    return px


def _intrinsic_bounded(px, legacy, depth, side, bid, ask, attempt, cfg, symbol):
    """R7: hold the price inside the intrinsic bound when the depth carries
    the option's intrinsic value; alert when the leg has no price at all."""
    from backend.api.algo.chase_intrinsic_bound import (
        INTRINSIC_KEY, alert_unpriced, bound_price, slack_params)
    carried = depth.get(INTRINSIC_KEY)
    base = px if px is not None else (legacy if legacy and legacy > 0 else None)
    if not carried:
        if base is None:
            alert_unpriced(symbol)
        return px
    slack, min_slack = slack_params()
    bounded = bound_price(base, side=side, best_bid=bid, best_ask=ask, intrinsic=carried[0],
                          underlying=carried[1], tick=_c._tick_size_sync(cfg.exchange, symbol),
                          attempt=attempt, max_attempts=cfg.max_attempts,
                          slack_pct=slack, min_slack_pct=min_slack)
    bounded = _clamp_band(bounded, _c._tick_size_sync(cfg.exchange, symbol) or 0.05,
                          depth.get(BAND_KEY))
    if base is None or bounded != base:
        _c.logger.info(f"[CHASE] {symbol} attempt {attempt}: intrinsic bound {side} {bounded} "
                       f"(was {base}, intrinsic {carried[0]:.2f}, underlying {carried[1]})")
    return bounded


def skips_tick_progression(cfg, attempt: int, depth: dict) -> bool:
    """The 1-tick progression guard clamps back to the touch, which would undo
    a through-the-touch or one-sided close price; skip it where this module priced."""
    if not is_deadline_close(cfg):
        return False
    bid, ask = _c._ch_extract_best_bid_ask(depth)
    if not (bid > 0 and ask > 0):
        from backend.api.algo.chase_intrinsic_bound import INTRINSIC_KEY
        return bid > 0 or ask > 0 or bool(depth.get(INTRINSIC_KEY))  # R7: priced off intrinsic
    return attempt > cfg.max_attempts - _params().get("final_attempts", _FINAL_ATTEMPTS)
