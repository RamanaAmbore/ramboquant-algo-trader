"""One join key for a position leg (#126, #110).

The expiry close plan and the positions payload both carry `leg_key`, so the
grid joins a plan leg to its position row on equality and never guesses from
a masked account plus a symbol. The key holds no real account id:

    <masked account>|<EXCHANGE>|<TRADINGSYMBOL>|<PRODUCT>

`mask_account` already carries the per-broker account ordinal (`Z1####`,
`Z2####`), so two accounts never share a key once accounts are registered.
This is the ONLY place the key is spelled.
"""

from __future__ import annotations

import msgspec

from backend.shared.helpers.utils import mask_account


def leg_key(account: str | None, exchange: str | None, tradingsymbol: str | None,
            product: str | None) -> str:
    return "|".join((mask_account(str(account or "")), str(exchange or "").upper(),
                     str(tradingsymbol or "").upper(), str(product or "").upper()))


def stamp_leg_keys(resp):
    """`resp` with `leg_key` set on every position row. Must run BEFORE the
    account is masked for the viewer. Builds new rows (the cached response is
    never mutated)."""
    rows = [msgspec.structs.replace(r, leg_key=leg_key(r.account, r.exchange, r.tradingsymbol, r.product))
            for r in resp.rows]
    return msgspec.structs.replace(resp, rows=rows)
