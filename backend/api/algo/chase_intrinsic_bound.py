"""Intrinsic bound on deadline-close prices (#110 R7).

A deadline close (`chase_close_pricing.is_deadline_close`) crosses the book
and, on a one-sided book, walks toward the empty side. Nothing tied that
price to what the option is worth, so on a thin expiry-day book a long could
be sold far below intrinsic value or a short bought far above it.

  SELL  never below intrinsic - allowance
  BUY   never above intrinsic + allowance
  allowance = max(intrinsic x `expiry.close_intrinsic_slack_pct` (2%),
                  underlying x `expiry.close_intrinsic_min_slack_pct` (0.1%))

Intrinsic is max(0, underlying - strike) for a call and max(0, strike -
underlying) for a put; the underlying is the option's own resolved future or
spot (`derivatives.option_underlying_quote_key`, the one resolver), read in
the threaded depth fetch and carried on the depth as `INTRINSIC_KEY`. It is
attached only for an option that expires today.

An empty or one-sided book is anchored on intrinsic: the price starts at
intrinsic and walks to the bound over the attempts. With no underlying price
the bound is not applied (prices are as before) and a leg that then has no
price at all raises an action-required alert instead of waiting silently.
All functions are pure except `attach_intrinsic`, `alert_unpriced` and
`release_on_intrinsic`.

#111: the hold release runs before the chase and refused a quote with no bid,
no ask and no last price, so the chase above never started on an empty book.
`release_on_intrinsic` lets an expiry close through when its intrinsic is
known (the chase then prices it inside the bound) and alerts otherwise.
"""

from __future__ import annotations

import math

from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger(__name__)

INTRINSIC_KEY = "_intrinsic"      # (intrinsic, underlying price)
_SLACK_PCT = 2.0                  # setting expiry.close_intrinsic_slack_pct
_MIN_SLACK_PCT = 0.1              # setting expiry.close_intrinsic_min_slack_pct (of underlying)


def slack_params() -> tuple[float, float]:
    try:
        from backend.shared.helpers.settings import get_float
        return (min(50.0, max(0.0, get_float("expiry.close_intrinsic_slack_pct", _SLACK_PCT))),
                min(5.0, max(0.0, get_float("expiry.close_intrinsic_min_slack_pct", _MIN_SLACK_PCT))))
    except Exception:
        return _SLACK_PCT, _MIN_SLACK_PCT


def intrinsic_value(opt_type: str, strike: float, underlying: float) -> float:
    return max(0.0, underlying - strike) if opt_type == "CE" else max(0.0, strike - underlying)


def _snap(price: float, tick: float, up: bool) -> float:
    n = price / tick
    return round((math.ceil(n - 1e-9) if up else math.floor(n + 1e-9)) * tick, 4)


def bounds(intrinsic: float, underlying: float, tick: float, slack_pct: float,
           min_slack_pct: float) -> tuple[float, float]:
    """(lowest SELL price, highest BUY price), tick-snapped inward."""
    allow = max(intrinsic * slack_pct / 100.0, underlying * min_slack_pct / 100.0)
    floor = max(tick, _snap(intrinsic - allow, tick, up=True))
    cap = max(tick, _snap(intrinsic + allow, tick, up=False))
    return floor, cap


def bound_price(px: "float | None", *, side: str, best_bid: float, best_ask: float,
                intrinsic: float, underlying: float, tick: float, attempt: int,
                max_attempts: int, slack_pct: float = _SLACK_PCT,
                min_slack_pct: float = _MIN_SLACK_PCT) -> float:
    """`px` (the deadline-close or legacy price; None or <= 0 when the book
    gave none) held inside the intrinsic bound. A book missing a side is
    anchored on intrinsic and walked to the bound over the attempts."""
    tick = tick if tick and tick > 0 else 0.05
    floor, cap = bounds(intrinsic, underlying, tick, slack_pct, min_slack_pct)
    sell = side == "SELL"
    if not (best_bid > 0 and best_ask > 0):
        frac = min(1.0, max(0.0, attempt / max(1, max_attempts)))
        start = max(tick, _snap(intrinsic, tick, up=sell))
        anchor = start + ((floor - start) if sell else (cap - start)) * frac
        anchor = _snap(anchor, tick, up=sell)
        have = px is not None and px > 0
        px = (min(px, anchor) if sell else max(px, anchor)) if have else anchor
    return max(px, floor) if sell else min(px, cap)


def _expires_today(symbol: str) -> "dict | None":
    """Parsed option dict when `symbol` is a CE/PE that expires today."""
    from backend.api.algo.grammar import _parsed_or_none, _real_expiry_date_for_symbol
    from backend.shared.helpers.date_time_utils import timestamp_indian
    parsed = _parsed_or_none(symbol)
    if not parsed or parsed.get("kind") != "opt" or parsed.get("opt_type") not in ("CE", "PE"):
        return None
    expiry = _real_expiry_date_for_symbol(symbol) or parsed.get("expiry")
    return parsed if expiry == timestamp_indian().date() else None


def attach_intrinsic(depth: dict, symbol: str, quote_fn) -> dict:
    """Return `depth` with `INTRINSIC_KEY` for an option expiring today.
    `quote_fn(keys) -> {key: quote}` (the market-data read). Never raises:
    without an underlying price the depth is returned as it came."""
    try:
        parsed = _expires_today(symbol)
        if not parsed or not isinstance(depth, dict):
            return depth
        from backend.api.algo.derivatives import option_underlying_quote_key
        key = option_underlying_quote_key(symbol)
        if not key:
            return depth
        last = float(((quote_fn([key]) or {}).get(key) or {}).get("last_price") or 0)
        if last <= 0:
            logger.warning(f"[CHASE] {symbol}: no underlying price for {key}, "
                           f"intrinsic bound not applied")
            return depth
        value = intrinsic_value(parsed["opt_type"], float(parsed["strike"]), last)
        return {**depth, INTRINSIC_KEY: (value, last)}
    except Exception as e:
        logger.warning(f"[CHASE] {symbol}: intrinsic lookup failed, bound not applied: {e}")
        return depth


def release_tick(row, tick: float | None) -> float:
    """Tick for the release price check (#119). A symbol missing from the
    route tick index read as 0 and refused an expiry close with "invalid tick
    size" on every sweep. An expiry close uses the chase's own tick instead
    (0.05 on a miss), the tick its orders are snapped to anyway. Any other
    hold keeps the tick as read."""
    from backend.api.algo.expiry_close_resume import is_expiry_close_row
    if (tick and tick > 0) or not is_expiry_close_row(row):
        return tick or 0.0
    try:
        from backend.api.algo import chase as _c
        fallback = float(_c._tick_size_sync(row.exchange, row.symbol) or 0)
    except Exception:
        fallback = 0.0
    fallback = fallback if fallback > 0 else 0.05
    logger.warning(f"[RELEASE] order {row.id} {row.symbol}: no tick size in the index, "
                   f"release check uses {fallback}")
    return fallback


def release_on_intrinsic(row, broker, tick: float, refused: tuple) -> tuple:
    """Release-price result for an expiry close whose quote has no price at
    all (`refused` = the release-price result; only "no live price" is acted on). Intrinsic known: released,
    with the bound price the chase will end on. Not known: one alert, stays
    HELD. Any other row keeps `refused`. Blocking (one quote): run threaded."""
    from backend.api.algo.chase_quote_source import market_quote
    from backend.api.algo.expiry_close_resume import is_expiry_close_row
    if refused[2] != "no live price" or not is_expiry_close_row(row):
        return refused
    carried = attach_intrinsic({}, row.symbol,
                               lambda keys: market_quote(keys, broker)).get(INTRINSIC_KEY)
    if not carried:
        alert_unpriced(row.symbol)
        return False, None, "no live price and no intrinsic value"
    floor, cap = bounds(carried[0], carried[1], tick if tick and tick > 0 else 0.05, *slack_params())
    sell = (row.transaction_type or "").upper() == "SELL"
    logger.warning(f"[RELEASE] order {row.id} {row.symbol}: empty book, released on intrinsic "
                   f"{carried[0]:.2f} (bound {floor} to {cap})")
    return True, (floor if sell else cap), "ok (empty book: priced on intrinsic)"


def alert_unpriced(symbol: str, account: str = "") -> None:
    """A deadline close with no book and no intrinsic has no price."""
    try:
        from backend.api.algo.expiry_escalation import send_expiry_action_alert
        send_expiry_action_alert(
            "Expiry close cannot be priced: close by hand",
            f"{symbol}: the order book is empty and the underlying price is not available, "
            f"so the close has no price and nothing is being sent. Close by hand.",
            episode=f"unpriced:{symbol}")
    except Exception as e:
        logger.error(f"[CHASE] {symbol}: unpriced alert failed: {e}")
