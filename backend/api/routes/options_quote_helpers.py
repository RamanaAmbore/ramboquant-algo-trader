"""Pure quote / spot-anchor / position / analytics-request helpers extracted from options.py.

No behaviour change: bodies are moved verbatim; `backend.api.routes.options`
re-exports every name so existing imports and patch targets keep working.
"""
from __future__ import annotations
from typing import Any, Optional
from litestar.exceptions import HTTPException
import asyncio
from datetime import date
from backend.api.helpers import price_for
from backend.api.helpers.price_for_wrap import (  # noqa: F401
    closed_prices, seconds_to_reset, with_stored_chain, with_stored_quotes, with_stored_spot)
from backend.api.helpers.quote_gateway import gateway_quote
from backend.api.helpers.http_errors import internal_http_error
import math
from backend.api.algo.derivatives import option_quote_key, parse_tradingsymbol

from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger("backend.api.routes.options")

def _best_depth_price(book: list) -> "float | None":
    """Top-of-book price from a depth.buy / depth.sell list.
    Returns None when every level is empty/zero."""
    for level in (book or []):
        p = level.get("price")
        if p not in (None, 0, 0.0):
            return float(p)
    return None

def _depth_mid(depth: dict) -> "Optional[float]":
    """Return bid+ask midpoint from a Kite depth dict, or None when unavailable."""
    buy  = (depth.get("buy")  or [{}])[0]
    sell = (depth.get("sell") or [{}])[0]
    bid  = buy.get("price")
    ask  = sell.get("price")
    if bid and ask and bid > 0 and ask > 0:
        return (float(bid) + float(ask)) / 2.0
    return None

def _ltp_from_quote(q: dict) -> tuple[Optional[float], str]:
    """
    Pick the best price out of a Kite quote dict. Order:
      1. last_price (live, freshest)
      2. ohlc.close (previous-day close — stale but real)
      3. depth mid (bid+ask)/2 if both present
    Returns `(price, source)` where source ∈ {'live','close','depth','none'}.
    """
    if not q:
        return (None, "none")
    lp = q.get("last_price")
    if lp not in (None, 0, 0.0):
        # A last-good quote served after a live timeout is never 'live'.
        return (float(lp), "cached" if getattr(q, "stale", False) else "live")
    ohlc  = q.get("ohlc") or {}
    close = ohlc.get("close")
    if close not in (None, 0, 0.0):
        return (float(close), "close")
    mid = _depth_mid(q.get("depth") or {})
    if mid is not None:
        return (mid, "depth")
    return (None, "none")

def _prev_close_from_quote(q: dict) -> float | None:
    """Yesterday's close from a Kite quote dict. Used by callers that
    want a sign cue ("today's spot vs yesterday's close") for the
    operator. Returns None when the broker didn't supply ohlc.close."""
    if not q:
        return None
    close = (q.get("ohlc") or {}).get("close")
    if close in (None, 0, 0.0):
        return None
    try:
        return float(close)
    except (TypeError, ValueError):
        return None

def _leg_expiry_iso(leg, parsed: dict) -> str:
    """Pick the most authoritative expiry for a strategy leg. The
    frontend ships Kite's actual `expiry` field from its instruments
    cache (per-contract), which is correct for every exchange. When the
    frontend hasn't supplied an override, fall back to the parsed
    symbol's expiry — the parser uses last-Thursday for NSE/NFO equity
    options and last-Friday for MCX commodity options (GOLDM, GOLD,
    SILVER, CRUDEOIL, etc.). MCX futures follow per-commodity rules that
    don't fit a single fallback (GOLDM ≈ 5th, CRUDEOIL ≈ 19th,
    NATURALGAS ≈ 25th, base metals ≈ last day), so the parser uses
    last-Thursday for them too — strategy callers ALWAYS pass
    leg.expiry from the Kite cache, so the fallback only matters for
    callers that don't (e.g. analytics endpoints invoked with a bare
    tradingsymbol)."""
    if leg.expiry:
        try:
            # Validate ISO format; raises on garbage so the parser
            # fallback kicks in.
            return date.fromisoformat(leg.expiry).isoformat()
        except (ValueError, TypeError):
            pass
    return parsed["expiry"].isoformat()

def _ltp_sim_lookup(symbol: str) -> Optional[tuple[float, str]]:
    """Return (price, 'sim') if a SimDriver row matches *symbol*, else None."""
    from backend.api.algo.sim.driver import get_driver
    for r in get_driver()._positions_rows:
        if str(r.get("tradingsymbol", "")).upper() == symbol.upper():
            lp = r.get("last_price")
            if lp not in (None, 0, 0.0):
                return (float(lp), "sim")
    return None

async def _ltp_broker_quote(symbol: str) -> Optional[tuple[float, str]]:
    """Fetch a live broker quote for *symbol*; return (price, src) or None."""
    from backend.brokers.registry import get_market_data_broker
    key = option_quote_key(symbol)
    pair = price_for.pair_of(key)
    stored = (await closed_prices({pair})).get(pair)
    if stored:                      # closed exchange: the session's price, as the legs show
        return (stored, "close")
    try:
        resp = await gateway_quote(get_market_data_broker(), [key], 5.0, "ltp", raise_on_fail=True)
    except asyncio.TimeoutError:
        logger.warning(f"options LTP quote() timed out (5s) for {symbol}")
        resp = {}
    except Exception as e:
        logger.warning(f"options LTP quote() failed for {symbol}: {e}")
        resp = {}
    price, src = _ltp_from_quote(resp.get(key) or {})
    return (price, src) if price is not None else None

def _mcx_fut_candidates(items: list, underlying: str) -> list:
    """Filter instruments list to MCX FUT contracts for the given underlying."""
    target_u = underlying.upper()
    return sorted(
        [
            inst for inst in items
            if (inst.e == "MCX"
                and inst.t == "FUT"
                and (inst.u or "").upper() == target_u
                and inst.x)
        ],
        key=lambda i: i.x or "",
    )

async def _lookup_mcx_future(underlying: str,
                             expiry_hint: date,
                             option_symbol: "str | None" = None) -> Optional[str]:
    """Return the MCX FUT tradingsymbol to use as the per-leg SCALING
    future for *underlying*.

    P2-C fix (2026-11-29 audit): when *option_symbol* is given (the
    exact tradingsymbol of a leg sharing this month bucket), resolves
    via the SAME unified `derivatives.resolve_mcx_option_underlying_future()`
    rule the spot anchor (`derivatives.option_underlying_quote_key` /
    `_mcx_nearest_future_symbol`) already uses — the option's REAL expiry
    (read via an exact instrument-cache lookup, never the approximate
    *expiry_hint*), earliest listed future on/after it. Before this fix,
    this function picked the scaling future purely by *expiry_hint*'s
    calendar month (`_lookup_mcx_same_month`), which for GOLD/GOLDM/
    SILVER/SILVERM (wider-than-monthly futures cycle) could diverge from
    the spot-anchor future the rest of the curve is priced against,
    throwing the per-leg scale_ratio off by the real futures basis
    (confirmed ~₹2,100 on GOLD). Falls back to the prior same-month-or-
    nearest logic when *option_symbol* is omitted, the exact lookup
    misses (symbol not currently listed, cold cache), or no MCX future
    qualifies at all — never raises, never blocks the whole batch on one
    bad symbol.

    Uses the shared instruments cache (24h TTL, warmed at startup) so
    the returned tradingsymbol matches Kite's actual format (e.g.
    ``CRUDEOIL26MAY19FUT``) rather than the constructed approximation
    that ``futures_symbol_for_expiry`` produces."""
    from backend.api.cache import get_or_fetch
    from backend.api.routes.instruments import _fetch_instruments, _TTL_SECONDS
    try:
        resp = await get_or_fetch("instruments", _fetch_instruments,
                                  ttl_seconds=_TTL_SECONDS)
        items = resp.items if resp else []
    except Exception:
        items = []
    if not items:
        return None
    if option_symbol:
        from backend.api.algo.derivatives import (
            _instrument_index, resolve_mcx_option_underlying_future,
        )
        try:
            exact_opt = _instrument_index(items).get(option_symbol.upper())
            if exact_opt is not None and exact_opt.x:
                resolved = resolve_mcx_option_underlying_future(
                    underlying, exact_opt.x, items)
                if resolved is not None:
                    return resolved.s
        except Exception:
            pass  # fall through to the same-month-or-nearest fallback below
    candidates = _mcx_fut_candidates(items, underlying)
    if not candidates:
        return None
    # Prefer same-month/year; else earliest expiry (near-month fallback).
    same_month = _lookup_mcx_same_month(candidates, expiry_hint)
    return same_month if same_month is not None else candidates[0].s

def _lookup_mcx_same_month(candidates: list, expiry_hint: date) -> Optional[str]:
    """Iterate instrument candidates and return the tradingsymbol of the first
    whose expiry year+month matches expiry_hint. Returns None when no match
    is found (caller falls back to candidates[0])."""
    for inst in candidates:
        try:
            exp = date.fromisoformat(inst.x[:10])
            if exp.year == expiry_hint.year and exp.month == expiry_hint.month:
                return inst.s
        except (TypeError, ValueError):
            pass
    return None

def _resolve_position_sim(symbol: str) -> tuple[int, str, float]:
    """Return (qty, account, avg_cost) from the active SimDriver for symbol."""
    from backend.api.algo.sim.driver import get_driver
    drv = get_driver()
    for r in drv._positions_rows:
        if str(r.get("tradingsymbol", "")).upper() == symbol.upper():
            return (
                int(r.get("quantity") or 0),
                str(r.get("account") or "—"),
                float(r.get("average_price") or 0),
            )
    raise HTTPException(status_code=404, detail=f"sim has no position '{symbol}'")

def _resolve_position_live(symbol: str, account: Optional[str]) -> tuple[int, str, float]:
    """Return (qty, account, avg_cost) from a live broker position lookup."""
    if not account:
        raise HTTPException(status_code=400, detail="live mode requires `account`.")
    from backend.brokers.registry import get_broker
    try:
        positions = get_broker(account).positions() or {}
    except Exception as e:
        raise internal_http_error(e, status_code=502, detail="broker positions fetch failed", context="options")
    nets = positions.get("net") or positions.get("day") or []
    for p in nets:
        if str(p.get("tradingsymbol", "")).upper() == symbol.upper():
            return (
                int(p.get("quantity") or 0),
                account,
                float(p.get("average_price") or 0),
            )
    raise HTTPException(status_code=404,
                        detail=f"account {account!r} has no position '{symbol}'")

def _resolve_position(mode: str, symbol: str, qty: Optional[int],
                     account: Optional[str], avg_cost: Optional[float]
                     ) -> tuple[int, str | None, float]:
    """
    Resolve (qty, account, avg_cost) for the requested mode. Hypothetical
    mode lets the operator pre-trade-analyze any symbol with a default qty
    of 1 lot (or the lot size if we can derive it).
    """
    if mode == "hypothetical":
        # Default qty = 1 share long; operator can override via query.
        return (int(qty) if qty is not None else 1,
                account, float(avg_cost) if avg_cost is not None else 0.0)

    if mode == "sim":
        return _resolve_position_sim(symbol)
    return _resolve_position_live(symbol, account)

def _resolve_span_pct(*, sigma: float, T_years: float,
                      span_pct: Optional[float],
                      span_sigmas: float = 3.0) -> float:
    """
    Pick the payoff-curve x-axis span. When the operator passed an
    explicit `span_pct` override, use that. Otherwise derive from the
    underlying's standard deviation at expiry:

        span_pct = span_sigmas × σ × √T_years

    σ × √T is the annualized vol scaled to the option's time-to-expiry
    (so a 7-DTE 15% IV option spans ±~5% at 2.5σ; a 60-DTE same-IV
    option spans ±~15%). Keeps the chart "tight enough to show the
    interesting region" without manual span tuning per contract.

    Clamped to [2%, 50%] so degenerate inputs (σ=0, T=0, or absurdly
    long-dated contracts) still produce a readable chart.
    """
    if span_pct is not None and span_pct > 0:
        return max(0.01, min(float(span_pct), 0.5))
    if sigma > 0 and T_years > 0:
        derived = float(span_sigmas) * sigma * math.sqrt(T_years)
        return max(0.02, min(derived, 0.5))
    # σ=0 / T=0 — fall back to a reasonable default so the operator
    # doesn't see a zero-width chart.
    return 0.10

def _finite_or_null(x: float) -> "float | None":
    """Return None for ±inf so msgspec doesn't choke; UI renders '∞'."""
    return None if x == float("inf") or x == float("-inf") else x

_VALID_MODES = ("live", "sim", "hypothetical")

def _analytics_validate_request(mode: str, request: Any, symbol: str) -> str:
    """Validate mode, demo guard, and symbol for the /analytics endpoint.
    Returns the uppercased+stripped symbol on success; raises HTTPException
    for invalid mode (400), demo+live (403), missing symbol (400), or
    non-option symbol (400)."""
    if mode not in _VALID_MODES:
        raise HTTPException(status_code=400,
                            detail=f"mode must be one of {_VALID_MODES}")
    if getattr(request.state, "is_demo", False) and mode == "live":
        raise HTTPException(status_code=403, detail="Demo: read-only.")
    if not symbol:
        raise HTTPException(status_code=400, detail="symbol is required")
    sym = symbol.upper().strip()
    parsed = parse_tradingsymbol(sym)
    if not parsed or parsed.get("kind") != "opt":
        raise HTTPException(
            status_code=400,
            detail=f"'{sym}' isn't a recognised option contract. "
                   f"Futures and equities aren't supported by this endpoint."
        )
    return sym

def _chain_snapshot_parse_expiry(exp: str) -> date:
    """Parse exp as an ISO date string. Raises HTTPException(400) on bad format."""
    try:
        return date.fromisoformat(exp)
    except (TypeError, ValueError):
        raise HTTPException(status_code=400,
                            detail=f"expiry must be ISO format YYYY-MM-DD, got {exp!r}")
