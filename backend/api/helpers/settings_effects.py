"""API-process effects of a settings change (#147): drop cached answers built from the old
value and tell open pages to refetch. Imported by `routes/settings.py`."""
from __future__ import annotations

import json

from backend.api import cache
from backend.shared.helpers import settings_live

# key prefix -> cached answers built from those settings (prefix match on cache keys)
_DERIVED: "tuple[tuple[tuple[str, ...], tuple[str, ...]], ...]" = (
    (("expiry.", "algo.", "hold."), ("expiry_close_plan",)),
    (("market.",), ("market_status", "market")),
    (("genai.", "notifications."), ("market", "news")),
)


def _drop_caches(keys: set) -> None:
    for prefixes, cached in _DERIVED:
        if any(k.startswith(prefixes) for k in keys):
            for name in cached:
                cache.invalidate_prefix(name)


def _tell_pages(keys: set) -> None:
    """Key names only, never values: some are account codes and demo sockets listen."""
    from backend.api.routes.ws import broadcast
    broadcast(json.dumps({"event": "settings_changed", "keys": sorted(keys)}))


settings_live.subscribe(("",), _drop_caches)
settings_live.subscribe(("",), _tell_pages)
