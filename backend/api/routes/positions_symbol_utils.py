"""Symbol-suffix helpers split out of positions.py (pure no-behaviour extraction)."""

from __future__ import annotations

import re


def _option_type(tradingsymbol: str) -> "str | None":
    """Derive CE/PE option type from the tradingsymbol's own suffix.

    Deliberately a plain suffix check on the string itself (same mechanism
    as `_root_symbol` in positions.py) — NOT an instruments-cache/metadata lookup. A
    cache lookup could return None for an expired/unparseable contract, and
    two unrelated Nones would silently re-collide back into the same group,
    reintroducing a milder version of the CE/PE cross-pairing bug this
    function exists to prevent.

    Requires a DIGIT immediately before the CE/PE suffix (the strike), not
    a bare `endswith` — an equity tradingsymbol like "RELIANCE" or
    "BAJFINANCE" also ends in "CE" and would otherwise be misclassified as
    a call option, silently grouping it with real CE option legs sharing
    the same (account, root) and risking a false pair. Mirrors the
    frontend's `_optTypeFallback` (`lotPairSplit.js`) which has the same
    digit-anchored requirement for the same reason.

    Examples:
        NIFTY24800CE      → "CE"
        NIFTY24800PE      → "PE"
        BANKNIFTY24AUGFUT → None
        INFY              → None
        RELIANCE          → None  (equity — ends in "CE" but no strike digit)
    """
    s = tradingsymbol.upper()
    if re.search(r"\dCE$", s):
        return "CE"
    if re.search(r"\dPE$", s):
        return "PE"
    return None
