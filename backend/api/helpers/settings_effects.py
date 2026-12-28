"""API-process effects of a settings change (#147): drop cached answers built from the old
value and tell open pages to refetch. Imported by `routes/settings.py`."""
from __future__ import annotations

import json

from backend.api import cache
from backend.shared.helpers import settings_live

# key prefix -> cached answers built from those settings (prefix match on cache keys).
# The market content cache is left alone: its fetcher can call the AI provider.
_DERIVED: "tuple[tuple[tuple[str, ...], tuple[str, ...]], ...]" = (
    (("expiry.", "algo.", "hold."), ("expiry_close_plan",)),
    (("market.extra_trading_days",), ("market_status",)),
)


def _drop_caches(keys: set) -> None:
    for prefixes, cached in _DERIVED:
        if any(k.startswith(prefixes) for k in keys):
            for name in cached:
                cache.invalidate_prefix(name)


def _drop_segment_status(keys: set) -> None:
    """The day's open/closed answer the order and fill polls skip on."""
    from backend.brokers import special_session_ttl
    special_session_ttl.invalidate()


def _tell_pages(keys: set) -> None:
    """Key names only, never values: some are account codes and demo sockets listen."""
    from backend.api.routes.ws import broadcast
    broadcast(json.dumps({"event": "settings_changed", "keys": sorted(keys)}))


settings_live.subscribe(("",), _drop_caches)
settings_live.subscribe(("market.extra_trading_days",), _drop_segment_status)
settings_live.subscribe(("",), _tell_pages)
