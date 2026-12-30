"""Stored close prices on the movers route (#141). `routes/watchlist.py` re-exports."""
from __future__ import annotations

import functools
from datetime import datetime

import msgspec

from backend.api.helpers import price_for
from backend.api.routes.watchlist_schemas import MoversResponse
from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger(__name__)


async def _stored_quotes(rows: list, broker_keys: list) -> list:
    """Watchlist rows with the stored close / previous close of their own exchange."""
    pairs = [price_for.pair_of(key) for key in broker_keys]
    return await price_for.overlay(rows, pairs, ltp="ltp", close="close", remember=True)


async def _last_nse_session_iso(now: datetime) -> "str | None":
    """Before the NSE open (and on its holidays) the NSE names are the last session's."""
    from backend.api.algo.price_session import last_session
    try:
        found = await last_session("NSE", now)
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"movers: last NSE session unknown: {exc}")
        return None
    return found.isoformat() if found else None


async def _movers_with_stored_prices(resp: "MoversResponse") -> "MoversResponse":
    """#141: winners/losers follow the same stored close / previous close as every Pulse
    row. A name whose change now reads 0 keeps the side it had."""
    from backend.api.algo.derivatives import underlying_ltp_key
    pairs = [price_for.pair_of(f"{r.exchange}:{r.quote_symbol}" if r.quote_symbol
                               and r.exchange != "NSE" else underlying_ltp_key(r.tradingsymbol))
             for r in resp.movers]
    rows = await price_for.overlay(list(resp.movers), pairs,
                                   ltp="last_price", close="previous_close")
    rows = [msgspec.structs.replace(new, direction="losers" if old.change_pct < 0 else "winners")
            if new.change_pct == 0 and old.change_pct != 0 else new
            for old, new in zip(resp.movers, rows)]
    return msgspec.structs.replace(resp, movers=rows)


def _on_stored_prices(movers):
    """Every caller of the movers computation (the route and the `symbols.*` agents) reads
    the stored values; what it persists itself is taken before this."""
    @functools.wraps(movers)
    async def wrapped(is_demo: bool) -> "MoversResponse":
        return await _movers_with_stored_prices(await movers(is_demo))
    return wrapped
