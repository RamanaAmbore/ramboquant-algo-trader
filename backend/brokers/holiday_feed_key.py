"""Map a gate / alias name to a real holiday-feed key (GAP-78, #25).

`exchange_schedule` gates are named "NON-MCX" / "MCX"; the holiday feed
(`market_holidays`, the NSE API) only knows real exchange keys. A cold
`fetch_holidays("NON-MCX")` would otherwise query the feed under the gate
name and could persist `market_holidays` rows under it.
"""
_ALIASES = {"NON-MCX": "NSE", "NON_MCX": "NSE"}


def holiday_feed_key(exchange: str) -> str:
    key = (exchange or "").upper().strip()
    return _ALIASES.get(key, exchange)
