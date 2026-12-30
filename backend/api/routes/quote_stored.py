"""Stored close prices on the quote routes (#141): batch rows and the SSE tick filter.
`routes/quote.py` re-exports every name."""
from __future__ import annotations

import msgspec

from backend.api.helpers import price_for
from backend.api.helpers.price_for_wrap import with_stored_quote  # noqa: F401

_TOKEN_EXCHANGE: dict = {}              # reverse of today's token map, for tick filtering
_TOKEN_SOURCE: list = [None]            # the map it was built from


async def _serves_closed(all_closed: bool, exchanges) -> bool:
    """The closed-hours path, except in the NSE pre-open, which is quoted live."""
    return all_closed and not await price_for.any_indicative(exchanges)


async def _with_stored_prices(resp: "BatchQuoteResponse", key_map) -> "BatchQuoteResponse":
    """#141: each key follows its own exchange's stored close / previous close."""
    pairs = []
    for row in resp.items:
        key = f"{row.exchange}:{row.tradingsymbol}"
        pairs.append(price_for.pair_of(key_map.input_to_broker.get(key, key)))
    rows = await price_for.overlay(resp.items, pairs, ltp="ltp", close="close",
                                   remember=True)
    return msgspec.structs.replace(resp, items=rows)


async def _tick_dropped(tok) -> bool:
    """#141: ticks of an exchange that is closed (until its next open) are not sent."""
    from backend.api.routes import quote
    tokens = quote._TOKEN_MAP_CACHE.get(quote._ist_today())
    if tokens is not None and tokens is not _TOKEN_SOURCE[0]:    # rebuilt once per map
        _TOKEN_EXCHANGE.clear()
        _TOKEN_EXCHANGE.update({t: exch for (_, exch), t in tokens.items()})
        _TOKEN_SOURCE[0] = tokens
    exchange = _TOKEN_EXCHANGE.get(tok)
    return bool(exchange) and await price_for.ticks_closed(exchange)


async def _open_ticks(snapshot: dict) -> dict:
    """Snapshot keys are tokens, or "vr_<token>" for a virtual-root alias of one."""
    return {tok: v for tok, v in snapshot.items()
            if not await _tick_dropped(int(str(tok).removeprefix("vr_")))}
