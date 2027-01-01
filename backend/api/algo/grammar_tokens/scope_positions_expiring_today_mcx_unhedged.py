"""Scope resolver — `positions.expiring_today.mcx_unhedged`: subset of
positions.expiring_today restricted to MCX contracts the real expiry
engine would flag as needing attention (unhedged after its 4-rule
netting, or UNKNOWN-moneyness — see below).

MCX netting has ONE implementation, `ExpiryEngine.classify_prepared`
(4-rule depth-priority netting per account, plus same-underlying futures as
delta-offset partners). Both readers here use it through
`expiry.classify_from_context()`: this scope token, and
`mcx_netting_columns()`, which fills the `is_unhedged` / `net_qty` position
columns. "Unhedged" is `mcx_leg_unhedged()` for both.
"""

from __future__ import annotations

from backend.api.algo.grammar_tokens.scope_positions_expiring_today import (
    _scope_positions_expiring_today,
)
from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger(__name__)

# `expiry.classify_from_context` is imported LAZILY inside the function
# below, not at module level — `expiry.py` pulls in `chase.py` and
# `broker_apis.py` at its own module level, and this grammar_tokens
# module is dotted-path-imported by `GrammarRegistry.reload()` at boot
# (see `grammar.py`'s own module docstring). A module-level import here
# would risk a boot-time circular import, and a failed dotted-path
# import leaves `REGISTRY.scope('positions.expiring_today.mcx_unhedged')`
# as `None` for the WHOLE process — silently taking `expiry-mcx-risk-
# alert` dark rather than failing one call. A lazy, per-call import
# keeps any import failure local and loud (see the try/except below).


def mcx_leg_unhedged(leg) -> bool:
    """A classified leg the close path would close, or cannot rule on
    (UNKNOWN moneyness: no spot price), never silently read as hedged."""
    return bool(leg.needs_close or leg.moneyness == "UNKNOWN")


def _row_key(account, symbol, product) -> tuple:
    return (account or "", symbol or "", product or "NRML")


def mcx_netting_columns(position_rows: list, spot_prices: dict, now=None) -> None:
    """Set `is_unhedged` (1.0/0.0) and `net_qty` (the leg's own quantity left
    after netting) on every MCX option row, from the close path's netting.

    Every other row (non-MCX, future, flat, unreadable) keeps None, never a
    coerced 0/False. Mutates in place and never raises: on failure every row
    stays None, so a bug here cannot abort the caller's agent cycle."""
    for r in position_rows:
        r["is_unhedged"] = r["net_qty"] = None
    try:
        mcx = [r for r in position_rows if (r.get('exchange') or '').upper() == 'MCX']
        if not mcx:
            return
        from backend.api.algo.expiry import classify_from_context
        legs = {_row_key(c.account, c.tradingsymbol, c.product): c
                for c in classify_from_context(
                    mcx, position_rows, spot_prices or {},
                    exchange_filter='MCX', now=now, quiet=True)}
        for r in mcx:
            c = legs.get(_row_key(r.get('account'), r.get('tradingsymbol'), r.get('product')))
            if c is not None:
                r["is_unhedged"] = 1.0 if mcx_leg_unhedged(c) else 0.0
                r["net_qty"] = c.residual_qty
    except Exception as e:
        logger.warning("is_unhedged/net_qty derivation failed: %s", e)


def _scope_positions_expiring_today_mcx_unhedged(ctx):
    """Subset of positions.expiring_today restricted to MCX contracts
    the real `ExpiryEngine` classifier would flag as needing attention
    — genuinely unhedged after its 4-rule theta-priority netting (plus
    same-underlying futures as delta-offset partners), OR UNKNOWN-
    moneyness (no resolvable spot price — surfaced explicitly rather
    than silently assumed safe; see below).

    2026-11 classifier re-base (operator decision — see this module's
    own docstring for the full rationale and the residual `is_unhedged`
    parity gap this creates against `background.py`'s simpler DSL
    column): classifies via `expiry.classify_from_context()`, which
    runs the IDENTICAL netting math `ExpiryEngine.scan_positions()`
    uses for `expiry-day-preclose-alert`/`expiry-day-itm-auto-close` —
    never a second, independently-reimplemented copy — but sourced
    from `ctx.position_rows`/`ctx.spot_prices` (already populated once
    per cycle, no broker call) instead of a live `scan_positions()`
    broker fetch, which this sync condition resolver cannot safely make
    (see `expiry.py`'s module comment on the context-driven adapter).

    UNKNOWN-moneyness rows (no spot price for that root in
    `ctx.spot_prices`) are INCLUDED, not excluded — `ExpiryEngine`
    itself treats "can't confirm moneyness" as a loud warning (the
    pre-close alert's own "Check (price unavailable)" line, rendered by
    `agent_engine._v2_expiry_account_lines`), never a silent all-clear;
    this scope must agree. This is a DELIBERATE change from the old crude
    heuristic's "unconfirmable net qty → excluded" rule: that rule was
    about malformed QUANTITY data (a genuinely different failure, where
    nothing about the position can be known at all); a missing SPOT
    PRICE still has a known, real, possibly-risky position behind it.

    A row that doesn't even parse as a non-flat CE/PE (e.g. qty==0, or
    a lone future with no option leg — futures are only ever netting
    partners here, never a needs_close candidate in their own right,
    same residual gap `classify_from_context()`'s own docstring flags)
    is excluded, matching `ExpiryEngine._fetch_option_positions()`'s
    own skip.
    """
    rows = _scope_positions_expiring_today(ctx)
    mcx = [r for r in rows if (r.get('exchange') or '').upper() == 'MCX']
    if not mcx:
        return []
    try:
        from backend.api.algo.expiry import classify_from_context
        classified = classify_from_context(
            mcx,
            getattr(ctx, 'position_rows', None) or [],
            getattr(ctx, 'spot_prices', None) or {},
            exchange_filter='MCX',
            now=getattr(ctx, 'now', None),
        )
    except Exception as e:
        # Import/classification failure — this is a RISK alert scope,
        # the single highest-stakes resolver in the whole engine (it
        # exists specifically to catch MCX expiry-day exposure the
        # broker will auto-settle with no further warning). The rest
        # of this codebase's design philosophy (see CLAUDE.md: "never
        # a false all-clear") is explicit that an unresolvable spot
        # price is INCLUDED as a warning, not excluded — the OLD
        # behaviour here (returning `[]`, i.e. "nothing confirmed
        # unhedged") was the exact false all-clear that philosophy
        # forbids, on the one resolver where it matters most. Fail
        # LOUD instead: log CRITICAL (picked up by the ERROR_AGENT
        # catch-all — see the "CRITICAL alerts now match ERROR_AGENT"
        # entry in CLAUDE.md, no extra tags/alert_event needed) AND
        # return every currently-expiring MCX position, the safe,
        # conservative "I don't know, so alert on everything expiring"
        # answer — never an empty list, which `_eval_leaf` would read
        # as "nothing to see here".
        logger.critical(
            "positions.expiring_today.mcx_unhedged: classify_from_context "
            "failed (%s) — returning all %d expiring MCX position(s) as "
            "unconfirmed-risk rather than silently reporting none",
            e, len(mcx),
            exc_info=True,
        )
        return mcx

    # Key by (account, tradingsymbol) — a bare tradingsymbol can repeat
    # across accounts, and the crude heuristic's own `(root, expiry)`
    # grouping never needed an account dimension because it summed
    # quantities wholesale; the real engine's own `_classify_mcx_group`
    # IS account-scoped (`(account, underlying, expiry)`), so the
    # mapping back to rows must be too.
    by_key: dict[tuple, "object"] = {
        (c.account, c.tradingsymbol): c for c in classified
    }
    out = []
    for r in mcx:
        c = by_key.get((r.get('account') or '', r.get('tradingsymbol') or ''))
        if c is None:
            continue
        if mcx_leg_unhedged(c):
            out.append(r)
    return out
