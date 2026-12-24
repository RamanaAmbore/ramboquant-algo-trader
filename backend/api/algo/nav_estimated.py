"""Single derivation of the NAV `price_estimated` flag (GAP-06/62).

Both marker carriers use the same `ESTIMATED:` tag (see `nav_write_policy`):
a stored `nav_daily.note` and the live compute's `errors` list. Every NAV
surface (NavRow, /api/nav/by-account, the public /api/auth/firm-nav) reads
the flag through `any_estimated`, never a second derivation.
"""
from __future__ import annotations

from typing import Iterable

from backend.api.algo.nav_write_policy import is_estimated


def any_estimated(markers: Iterable[object] | None) -> bool:
    """True when any note / error string carries the ESTIMATED marker."""
    return any(is_estimated(m) for m in (markers or ()))


# Side channel for the public `price_estimated` boolean: kept out of
# `_compute_firm_nav`'s 5-tuple so its unpackers are unchanged. Refreshed on
# every successful compute; a hard failure keeps the last value (like LKG).
_STATE: dict = {"value": False}


def remember_estimated(errors: Iterable[object] | None) -> None:
    _STATE["value"] = any_estimated(errors)


def current_estimated() -> bool:
    return bool(_STATE["value"])
