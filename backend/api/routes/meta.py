"""
Small, read-only, unauthenticated "misc" endpoints that don't belong to any
single feature's own route file.

GET /api/meta/fx-rates — navbar currency selector's exchange-rate table.
"""

from __future__ import annotations

import msgspec
from litestar import Controller, get

from backend.shared.helpers.fx_rates import get_fx_rates


class FxRatesResponse(msgspec.Struct):
    base: str
    rates: "dict[str, float] | None"
    as_of: "str | None"
    stale: bool


class MetaController(Controller):
    path = "/api/meta"

    @get("/fx-rates")
    async def get_fx_rates_route(self) -> FxRatesResponse:
        """Public, unauthenticated INR-based FX rate table.

        No per-route guard — same convention as `GET /api/auth/firm-nav`
        (public, read-only, no account-specific data; this app has no
        global auth middleware, so an undecorated route is reachable
        with no JWT). Always 200; `rates: None` + `stale: True` signals
        "no usable rate data right now" rather than a 500 — see
        `fx_rates.get_fx_rates()`'s own docstring for the fallback chain.
        """
        data = await get_fx_rates()
        return FxRatesResponse(
            base=data.get("base", "INR"),
            rates=data.get("rates"),
            as_of=data.get("as_of"),
            stale=bool(data.get("stale", False)),
        )
