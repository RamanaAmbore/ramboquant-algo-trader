"""
Pure hedge / chase-outcome helpers for the live-order action handlers.

Moved verbatim from actions_live.py (no behaviour change); actions_live re-exports
every name. This module never imports from actions_live.
"""

from backend.shared.helpers.ramboq_logger import get_logger
from backend.brokers.priority import order_to_thread
import asyncio

logger = get_logger("backend.api.algo.actions_live")


def _al_hedge_precheck_symbol(exchange: str, symbol: str, hedge_pct) -> "dict | None":
    """Cheap, synchronous gate before any broker/DB call: `hedge_pct`
    unset, a non-NFO exchange, or a symbol that doesn't parse as an
    option all mean "no hedge possible here" — no reason to pay for a
    position fetch or a quote call first. Returns the parsed symbol
    dict (`parse_tradingsymbol()`'s own shape) on success, else None.
    """
    if not hedge_pct:
        return None
    if str(exchange or "").upper() != "NFO":
        return None
    from backend.api.algo.derivatives import parse_tradingsymbol
    parsed = parse_tradingsymbol(symbol)
    if not parsed or parsed.get("kind") != "opt":
        return None
    return parsed


async def _al_hedge_account_signal(account: str) -> "tuple[list | None, list]":
    """One `fetch_positions()` pass. Returns `(dfs, signal)`, or
    `(None, [])` on a fetch exception. `signal` is `positions.py`'s own
    `_extract_per_account_signal()` shape — reused rather than
    re-derived, so this reads the IDENTICAL per-account health/outage
    classification `/api/positions` itself relies on (see CLAUDE.md,
    "Per-account failures degrade one account, never the batch")."""
    try:
        from backend.brokers.broker_apis import fetch_positions as _fp
        dfs = await order_to_thread(_fp)
    except Exception:
        return None, []
    from backend.api.routes.positions import _extract_per_account_signal
    return dfs, _extract_per_account_signal(dfs)


def _al_hedge_account_is_degraded(dfs: "list | None", signal: list, account: str) -> bool:
    """True when THIS specific account's own fetch cannot be trusted —
    never inferred from whether some OTHER account in the same batch
    happened to come back healthy.

    Two signals, both scoped to `account`:
      1. A full-batch outage (`positions._is_positions_outage`) — every
         account failed, or the whole per-account fetch came back empty
         while accounts are genuinely configured. No per-account signal
         can be trusted when the whole fetch is down.
      2. This account's OWN entry in `signal` is tagged `stale` or
         `fetch_failed` — set by `_stale_substitute_frame`/
         `_lkg_or_fallback` on every degraded path, always alongside an
         explicit `account` tag (`broker_apis.py`). A genuinely healthy
         EMPTY account frame carries NO account tag at all (its
         `"account"` row/column is only populated on a non-empty
         frame) — so an account with no matching, explicitly-bad entry
         here is a confirmed-flat, confirmed-healthy account, not an
         untrustworthy one. The full-batch check above is what catches
         the case where this account is missing from the signal
         because the ENTIRE fetch failed, rather than because it is
         genuinely flat.
    """
    from backend.api.routes.positions import _is_positions_outage
    if _is_positions_outage(dfs or []):
        return True
    account_upper = str(account or "").upper()
    for s in signal:
        acct = s.get("account")
        if acct and str(acct).upper() == account_upper and (s.get("stale") or s.get("fetch_failed")):
            return True
    return False


def _al_hedge_fallback_ctx(symbol: str, side: str, qty: int) -> dict:
    """The one shared 'no `hedge_ctx` resolved yet' alert-identity
    shape: the PARENT's own symbol with the hedge's own (opposite)
    side, never the parent's own side (which would misleadingly read
    as the parent itself having been rejected). Used both by the
    pre-dispatch close-guard timeout (`_al_hedge_precheck_and_guard`)
    and the post-dispatch resolution/preparation except
    (`_al_resolve_and_prepare_hedge`) — kept as one function so the two
    call sites can never drift on this shape independently."""
    return {
        "symbol": symbol,
        "side": "SELL" if str(side).upper() == "BUY" else "BUY",
        "qty": qty,
    }


def _al_hedge_build_leg_dict(
    candidates: dict, result: dict, opt_type: str, side: str,
    exchange: str, qty: int, account: str, symbol: str,
) -> "dict | None":
    """Resolve the winning strike's own tradingsymbol out of the same
    candidates book the search ran over, and flip the side. Returns
    None (log + skip) on the pathological case of a winning strike
    whose own quote entry carries no symbol."""
    hedge_strike = result["strike"]
    hedge_sym = ((candidates.get(hedge_strike) or {}).get(opt_type.lower()) or {}).get("sym")
    if not hedge_sym:
        from backend.shared.helpers.utils import mask_account
        logger.warning(
            f"[LIVE] place_order hedge leg resolved a strike with no "
            f"tradingsymbol for {mask_account(account)} {exchange}/{symbol} "
            f"— proceeding unhedged"
        )
        return None
    hedge_side = "SELL" if str(side).upper() == "BUY" else "BUY"
    return {
        "symbol": hedge_sym,
        "exchange": exchange,
        "side": hedge_side,
        "qty": qty,
        "price": result["price"],
    }


def _al_chase_status_str(outcome) -> str:
    """Normalize a `chase_order()` outcome (a real `ChaseResult`, a
    test double, or a raised exception) to an uppercase status string.
    `status` may be a real `ChaseStatus` enum member or a bare string
    — both compare the same way via `.value` when present. An
    exception has no status at all; it reads as the sentinel
    `"EXCEPTION"`, never mistaken for a real `ChaseStatus` value."""
    if isinstance(outcome, Exception):
        return "EXCEPTION"
    status = getattr(outcome, "status", None)
    return str(getattr(status, "value", status) or "").upper()


def _al_chase_outcome_is_failure(outcome) -> bool:
    """True when a `chase_order()` call did not reach a genuinely
    filled (full or partial) state. Covers both a raised exception AND
    a non-raising failure `ChaseResult` — e.g. the per-(account,
    symbol, exchange) position-resolution lock's contended-fast-fail
    path, or ordinary attempt exhaustion, neither of which raises;
    both leave `status` at FAILED/CANCELLED/HELD rather than
    FILLED/PARTIAL. Used for BOTH the parent's and the hedge leg's own
    outcome — it is not hedge-specific despite most of its callers
    being in this file's hedge section."""
    return _al_chase_status_str(outcome) not in ("FILLED", "PARTIAL")


def _al_detect_hedge_pairing_issue(parent_outcome, hedge_outcome) -> "str | None":
    """After both legs' `chase_order()` calls have settled, detect the
    two shapes where the parent/hedge pairing itself is wrong even
    though neither leg necessarily "failed" in isolation:

      - The parent did not fully fill (any status other than FILLED,
        including an exception or PARTIAL) while the hedge leg IS live
        (FILLED or PARTIAL) — the hedge is now an orphan, naked
        position with no (or a smaller) parent position behind it.
      - The hedge leg itself is only PARTIAL — it covers less than the
        full intended hedge quantity, leaving part of the parent's own
        position unhedged even when the parent filled completely.

    Returns a human-readable reason, or None when the pairing is fine.
    Deliberately does NOT re-alert the plain "hedge is dead"
    (FAILED/CANCELLED/HELD/exception) case — `_al_handle_hedge_chase_
    outcome` already covers that; this function only ever fires when
    the hedge leg is otherwise reported live.
    """
    hedge_status = _al_chase_status_str(hedge_outcome)
    hedge_is_live = hedge_status in ("FILLED", "PARTIAL")
    parent_filled_fully = _al_chase_status_str(parent_outcome) == "FILLED"

    if not parent_filled_fully and hedge_is_live:
        return (
            f"parent order did not fully fill (status={_al_chase_status_str(parent_outcome)}) "
            f"while the hedge leg is live (status={hedge_status}) — hedge may now be "
            f"unmatched or orphaned"
        )
    if hedge_status == "PARTIAL":
        return "hedge leg only partially filled — part of the intended hedge coverage is missing"
    return None
