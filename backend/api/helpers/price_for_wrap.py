"""The options / quote surfaces on `price_for.resolve` (#187): spot, single quote, chain and
strategy closed-hours prices, movers. Each takes what the route already built and replaces
the price / previous close with the stored ones; a failed lookup leaves it as built."""
from __future__ import annotations

import functools
from datetime import datetime, timedelta

import msgspec

from backend.api.algo.derivatives import is_mcx_underlying, underlying_ltp_key
from backend.api.helpers import price_for
from backend.shared.helpers.date_time_utils import INDIAN_TIMEZONE
from backend.shared.helpers.ramboq_logger import get_logger
from backend.shared.helpers.session_anchor import session_anchor

logger = get_logger(__name__)

_NOT_MARKET = ("override", "sim", "fallback")     # spot sources that are not market prices


async def closed_prices(pairs: set) -> dict:
    """(exchange, symbol) -> stored price, only for pairs whose exchange is not trading."""
    try:
        shown = await price_for.resolve({p: (None, None) for p in pairs if p})
    except Exception as e:
        logger.warning("[PRICE-FOR] closed prices unreadable: %s", e)
        return {}
    return {p: v[0] for p, v in shown.items() if v[3] in ("closed", "flat") and v[0]}


async def stored_spot(underlying: str, found: tuple) -> tuple:
    """`(spot, source, prev_close, anchor)` with the stored values of the priced contract.
    A broker previous close standing in for a price never gets a previous close of its own."""
    spot, source, prev, anchor = found
    if source in _NOT_MARKET:
        return found
    standin = source in ("close", "close-db")       # a previous close serving as the price
    if standin:
        prev = None
    try:
        pair = ((("MCX" if is_mcx_underlying(underlying) else "NFO"), anchor.upper())
                if anchor else price_for.pair_of(underlying_ltp_key(underlying)))
        shown = (await price_for.resolve({pair: (spot, prev)})).get(pair) if pair else None
    except Exception as e:
        logger.warning("[PRICE-FOR] stored spot not applied to %s: %s", underlying, e)
        shown = None
    if not shown:
        return (spot, source, prev, anchor)
    price, prev, _, kind = shown
    if standin and kind in ("open", "indicative"):
        prev = None                                 # no current price: no move to show
    return (price or spot, source, prev, anchor)


def seconds_to_reset(ref: "datetime | None" = None) -> float:
    """Seconds until the next session reset: how long a price of this session may be kept."""
    ref = ref or datetime.now(INDIAN_TIMEZONE)
    return (session_anchor(ref) + timedelta(days=1) - ref).total_seconds()


async def with_stored_quotes(quote_resp: dict, keys) -> dict:
    """A broker quote dict (`EXCH:SYM` -> quote) with `last_price` replaced by the stored
    price for every key whose exchange is closed."""
    pairs = {key: price_for.pair_of(key) for key in keys}
    prices = await closed_prices(set(pairs.values()))
    return {**quote_resp, **{key: {**(quote_resp.get(key) or {}), "last_price": prices[pair]}
                             for key, pair in pairs.items() if pair in prices}}


def with_stored_spot(resolve_spot):
    @functools.wraps(resolve_spot)
    async def wrapped(underlying: str, *args, **kwargs):
        return await stored_spot(underlying, await resolve_spot(underlying, *args, **kwargs))
    return wrapped


async def with_stored_quote(resp, exchange: str, symbol: str):
    """Single quote: the stored price while the exchange is closed; depth is left alone. A
    failed read stays a failed read."""
    if resp.error:
        return resp
    pair = (exchange.upper(), symbol.upper())
    price = (await closed_prices({pair})).get(pair)
    return msgspec.structs.replace(resp, ltp=price) if price else resp


async def with_stored_chain(resp):
    """Closed chain: each leg's LTP is the stored price. A bid = ask = LTP triple is the
    frozen-price convention and moves with it; real depth does not."""
    legs = [(row, side, ((row.exchange or "").upper(), getattr(row, f"{side}_sym")))
            for row in resp.rows for side in ("ce", "pe") if getattr(row, f"{side}_sym")]
    prices = await closed_prices({pair for _, _, pair in legs if pair[0]})
    changes: dict = {}
    for row, side, pair in legs:
        price = prices.get(pair)
        if not price:
            continue
        ltp = getattr(row, f"{side}_ltp")
        fields = changes.setdefault(id(row), {})
        fields[f"{side}_ltp"] = price
        if ltp is not None and getattr(row, f"{side}_bid") == ltp == getattr(row, f"{side}_ask"):
            fields[f"{side}_bid"] = fields[f"{side}_ask"] = price
    if not changes:
        return resp
    return msgspec.structs.replace(resp, rows=[
        msgspec.structs.replace(row, **changes[id(row)]) if id(row) in changes else row
        for row in resp.rows])
