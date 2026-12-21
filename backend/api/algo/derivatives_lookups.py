"""Futures lookup and option-to-future roll helpers that do not touch the instrument-index caches.

Extracted verbatim from backend/api/algo/derivatives.py (no behaviour change);
the facade re-exports every name below.
"""

from __future__ import annotations

from datetime import date
from backend.api.algo.derivatives_symbols import is_mcx_underlying


async def lookup_mcx_futures_list(underlying: str, limit: int = 2) -> list[str]:
    """Return the next *limit* non-expired MCX futures for *underlying*,
    sorted by expiry.

    Delegates to the canonical resolver in ``symbol_resolver.py``.
    Returns an empty list when the cache is cold or no commodity matches.
    """
    from backend.api.algo.symbol_resolver import list_active_futures
    return await list_active_futures(underlying, "MCX", limit=limit)

async def lookup_cds_futures_list(underlying: str, limit: int = 2) -> list[str]:
    """Same as lookup_mcx_futures_list but for CDS currency futures
    (USDINR / EURINR / GBPINR / JPYINR).

    Delegates to the canonical resolver in ``symbol_resolver.py``.
    """
    from backend.api.algo.symbol_resolver import list_active_futures
    return await list_active_futures(underlying, "CDS", limit=limit)

async def lookup_mcx_front_month_future(underlying: str) -> str | None:
    """Resolve the FRONT-MONTH liquid MCX futures tradingsymbol for an
    underlying — the contract operators read as "today's spot price".

    Delegates to the canonical resolver in ``symbol_resolver.py``.
    Returns None when the cache is cold / no commodity matches.
    """
    if not underlying:
        return None
    from backend.api.algo.symbol_resolver import list_active_futures
    futures = await list_active_futures(underlying, "MCX", limit=1)
    return futures[0] if futures else None

def _next_nse_future(items, root: str, today_iso: str) -> str | None:
    """Pick the first NSE/NFO future for `root` whose expiry is strictly
    after `today_iso`. Equity-side equivalent of
    `lookup_mcx_front_month_future` for the same-day-expiry rollover.
    Returns the bare tradingsymbol (e.g. NIFTY26JULFUT) or None when no
    later-month future is listed in the cache."""
    if not items or not root:
        return None
    root_upper = root.upper()
    candidates = [
        inst for inst in items
        if (inst.e in ("NFO", "NSE")
            and inst.t == "FUT"
            and (inst.u or "").upper() == root_upper
            and inst.x
            and inst.x > today_iso)
    ]
    if not candidates:
        return None
    candidates.sort(key=lambda i: i.x or "")
    return candidates[0].s

def _ist_today_iso() -> str:
    """Return today's date as an ISO string anchored to Asia/Kolkata.
    Falls back to UTC date if the ZoneInfo lookup fails (unlikely in
    production but defensive for test environments)."""
    from datetime import datetime as _dt
    try:
        from zoneinfo import ZoneInfo as _ZI
        return _dt.now(_ZI("Asia/Kolkata")).date().isoformat()
    except Exception:
        return _dt.utcnow().date().isoformat()

async def _roll_past_month(
    root: str,
    items: list,
    matched_fut_expiry: str,
    today_iso: str,
) -> str | None:
    """Pick the first future for *root* whose expiry is strictly AFTER
    *matched_fut_expiry*. Using the matched future's expiry as the cutoff
    (not just the option's expiry or today) correctly skips the entire
    matched month — on Jun 16 for a JUN option, the matched JUN future
    expires Jun 18, so the cutoff > Jun 18 lands on JUL future (Jul 20),
    not back on JUN."""
    cutoff = matched_fut_expiry or today_iso
    if is_mcx_underlying(root):
        target_u = root.upper()
        candidates = [
            inst for inst in items
            if (inst.e == "MCX"
                and inst.t == "FUT"
                and (inst.u or "").upper() == target_u
                and inst.x
                and inst.x > cutoff)
        ]
        if candidates:
            candidates.sort(key=lambda i: i.x or "")
            return candidates[0].s
        return await lookup_mcx_front_month_future(root)
    # NSE / NFO equivalent
    return _next_nse_future(items, root, cutoff)

async def _matched_or_roll(
    inst,
    root: str,
    items: list,
    today_iso: str,
) -> str | None:
    """Return the matched instrument's symbol when its OWN (future's)
    expiry is still live; otherwise roll past this month.

    2026-10-15 fix: previously also rolled when the paired OPTION had
    already reached its own expiry, even while the future was still
    live — MCX commodity options routinely expire ~3-5 business days
    BEFORE their same-month future (confirmed: CRUDEOIL Oct option
    expiry 2026-10-15, Oct future expiry 2026-10-19), so that was the
    EXPECTED, every-month state for several days, not an edge case —
    yet it forced the underlying spot reference to roll to next month
    while the current month's future was still actively tradeable.
    Operator-reported: "today crudeoil is resolved to wrong future...
    referring to next month future, instead of current future for
    which active options are present." The future's own expiry is the
    only correct signal for "is this still the right underlying
    reference" — an option reaching ITS OWN earlier scheduled expiry
    says nothing about whether the future it's paired with is still
    live.
    """
    inst_expiry = (inst.x or "")
    if inst.e == "MCX":
        # 2026-10-16 fix — the future's own expiry day (and the closed
        # overnight window after it) still counts as live; only the
        # next market-open 08:00 IST rolls to next month. Operator: "on
        # expiry day, it should continue to use the current day
        # underlying." Non-MCX (NSE/NFO) keeps the plain date compare.
        from backend.api.algo.expiry_freeze import is_mcx_future_still_current
        is_live = bool(inst_expiry) and await is_mcx_future_still_current(inst_expiry)
    else:
        is_live = bool(inst_expiry and inst_expiry > today_iso)
    if is_live:
        return inst.s
    return await _roll_past_month(root, items, inst_expiry, today_iso)

async def lookup_mcx_future_for_expiry(underlying: str,
                                       target_expiry: date) -> str | None:
    """Return the MCX FUT tradingsymbol for *underlying* whose expiry is the
    FIRST futures contract expiring ON OR AFTER *target_expiry*.

    This is the calendar-aware counterpart of ``lookup_mcx_front_month_future``.
    When the operator analyses a CRUDEOIL Sep option, the option's underlying
    is the Sep future — using the Jun front-month future as the spot anchor
    gives a BS calibration that is off by the Jun→Sep basis spread (up to
    ₹200–500 on a ₹6800 base).

    Resolution logic:
      1. Filter MCX FUT instruments for *underlying* with a non-empty expiry.
      2. Sort ascending by expiry string (ISO format sorts correctly).
      3. Return the FIRST contract whose expiry date is >= target_expiry.
         For options that expire WITH the front-month (target_expiry is on or
         before the nearest listed futures expiry), this is the front-month —
         i.e. existing behaviour is preserved.
      4. When no contract is on-or-after target_expiry (rare — operator
         analysing a far-out option that has no listed future yet), fall back
         to the LAST listed contract (nearest-available far contract).
      5. Returns None when the instruments cache is cold or no MCX future is
         listed for the underlying at all.

    Return type: bare tradingsymbol (e.g. ``'CRUDEOIL26SEPFUT'``) or None.
    """
    if not underlying or target_expiry is None:
        return None
    from backend.api.cache import get_or_fetch
    from backend.api.routes.instruments import _fetch_instruments, _TTL_SECONDS
    try:
        resp = await get_or_fetch("instruments", _fetch_instruments,
                                  ttl_seconds=_TTL_SECONDS)
        items = resp.items if resp else []
    except Exception:
        items = []
    if not items:
        return None
    # 2026-10-16 fix — a future settling TODAY is still the correct live
    # anchor through its own entire expiry day + the closed overnight
    # window; it only rolls to next month at the next market-open 08:00
    # IST (is_mcx_future_still_current, same rule as
    # list_active_futures/_matched_or_roll). Superseded: this used to
    # unconditionally exclude any today-expiring contract on the
    # now-corrected assumption that an expiring OPTION's target_expiry
    # should always roll the future too — that was the exact bug fixed
    # 2026-10-15 in _matched_or_roll (CRUDEOIL incident); this sibling
    # function carried the same stale assumption.
    from backend.api.algo.expiry_freeze import is_mcx_future_still_current
    target_u = underlying.upper()
    base_candidates = [
        inst for inst in items
        if (inst.e == "MCX"
            and inst.t == "FUT"
            and (inst.u or "").upper() == target_u
            and inst.x)
    ]
    candidates = [
        inst for inst in base_candidates
        if await is_mcx_future_still_current(inst.x)
    ]
    if not candidates:
        return None
    candidates.sort(key=lambda i: i.x or "")
    target_iso = target_expiry.isoformat()
    # First contract whose expiry >= target_expiry. If target_expiry is
    # today (e.g. the option settles today), we'd want the next-out
    # future — the live-only filter above already handles that since
    # today-expiring contracts have been dropped from the list.
    for inst in candidates:
        if (inst.x or "") >= target_iso:
            return inst.s
    # All listed futures expire before target_expiry — return the last one
    # (farthest available contract is the best we can do)
    return candidates[-1].s
