"""Last-known-good LTP cache key helpers split out of broker_apis.py
(pure no-behaviour extraction; broker_apis imports them back)."""


def _lkg_key(symbol: str, exchange: "str | None" = None) -> str:
    """Normalise an LKG cache key.

    Scoped shape is ``"EXCH:SYMBOL"`` so two exchanges that list the same
    tradingsymbol (MCX vs NCO, NSE vs BSE) never share one entry. An
    ``"EXCH:SYM"`` string passed as *symbol* is honoured as-is; otherwise
    *exchange* scopes a bare symbol. With neither, the bare symbol is
    returned (the unscoped namespace, used by callers that only ever know
    a symbol — e.g. ticker-sourced patches without an exchange column).
    """
    if not symbol:
        return ""
    if ":" in symbol:
        exch, sym = symbol.split(":", 1)
        return f"{exch.strip().upper()}:{sym}" if exch.strip() else sym
    if exchange and str(exchange).strip():
        return f"{str(exchange).strip().upper()}:{symbol}"
    return symbol


def _lkg_lookup(cache: dict, symbol: str, exchange: "str | None"):
    """Entry for the scoped key, falling back to the unscoped (bare) entry.
    For a fully unscoped read (no exchange anywhere) try the bare key, then
    each known exchange in registry priority order (MCX before NCO), so the
    highest-priority listing wins."""
    key = _lkg_key(symbol, exchange)
    entry = cache.get(key)
    if entry is not None:
        return entry
    if ":" in key:
        # Scoped read: only the unscoped (bare) namespace is a legitimate
        # fallback — written by callers that never knew an exchange. A
        # different exchange's scoped entry is never consulted.
        return cache.get(key.split(":", 1)[1])
    try:
        from backend.shared.exchanges import ALL_EXCHANGES, exchange_priority_rank
        for ex in sorted(ALL_EXCHANGES, key=exchange_priority_rank):
            entry = cache.get(f"{ex}:{key}")
            if entry is not None:
                return entry
    except Exception:
        pass
    return None
