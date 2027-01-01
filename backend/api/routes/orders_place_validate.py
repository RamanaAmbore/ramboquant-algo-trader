"""
Pure ticket-validation, gating and event-payload helpers for the order placement pipeline.

Moved verbatim from orders_place.py (no behaviour change); orders_place re-exports
every name. Patched/stateful pieces and the route handler stay in orders_place.
This module never imports from orders_place or orders.
"""

from __future__ import annotations

from backend.shared.helpers.tasks import spawn_retained  # noqa: E402
from backend.api.algo.actions_preflight import MCX_MAX_LOTS
from backend.shared.exchanges import is_commodity_exchange, exch_or_default
from backend.shared.helpers.ramboq_logger import get_logger
from backend.api.routes.orders_leg_checks import lot_cap_breached
from litestar.exceptions import HTTPException
import asyncio

logger = get_logger("backend.api.routes.orders_place")


def _validate_ticket_mode(data, request) -> None:
    """Reject draft mode and demo-user attempts at live/shadow orders."""
    if data.mode == "draft":
        raise HTTPException(status_code=400,
            detail="Drafts are client-side; the backend doesn't track them.")
    if data.mode not in ("paper", "live"):
        raise HTTPException(status_code=400,
            detail=f"unknown mode '{data.mode}'")
    if getattr(request.state, "is_demo", False):
        raise HTTPException(status_code=403,
            detail="Demo mode — orders cannot be placed. Sign in to trade.")


def _opl_check_enum_field(value, allowed: set, field_name: str) -> None:
    """Raise 400 when value is set but not in the allowed set.

    Extracted from _validate_ticket_enums to collapse the repetitive
    if-field-not-in-set → raise pattern."""
    if value and value not in allowed:
        raise HTTPException(status_code=400,
            detail=f"{field_name} must be one of {sorted(allowed)}")


def _opl_check_price_requirements(data) -> None:
    """Raise 400 when LIMIT/SL orders lack a price or trigger_price.

    Extracted from _validate_ticket_enums to separate concerns."""
    if data.order_type in ("LIMIT", "SL") and not data.price:
        raise HTTPException(status_code=400, detail="price is required for LIMIT/SL")
    if data.order_type in ("SL", "SL-M") and not data.trigger_price:
        raise HTTPException(status_code=400, detail="trigger_price is required for SL/SL-M")


def _validate_ticket_enums(data) -> None:
    """Validate side, symbol, quantity, and all enum fields in the ticket."""
    from backend.api.routes.orders_helpers import (
        _TXN_TYPES, _EXCHANGES, _PRODUCTS, _ORDER_TYPES, _VARIETIES,
    )
    side = (data.side or "").upper()
    if side not in _TXN_TYPES:
        raise HTTPException(status_code=400, detail="side must be BUY or SELL")
    sym = (data.tradingsymbol or "").upper().strip()
    input_qty = int(data.quantity or 0)
    if not sym or input_qty <= 0:
        raise HTTPException(status_code=400,
            detail="tradingsymbol and quantity > 0 are required")
    _opl_check_enum_field(data.exchange,   _EXCHANGES,  "exchange")
    _opl_check_enum_field(data.product,    _PRODUCTS,   "product")
    _opl_check_enum_field(data.order_type, _ORDER_TYPES,"order_type")
    _opl_check_enum_field(data.variety,    _VARIETIES,  "variety")
    _opl_check_price_requirements(data)


def _ticket_validate_account(data) -> str:
    """Resolve + validate account against `_loaded_accounts()`."""
    account = (data.account or "").strip()
    if not account:
        raise HTTPException(status_code=400, detail="Account is required.")
    from backend.brokers.registry import _loaded_accounts
    if account not in _loaded_accounts():
        raise HTTPException(status_code=400, detail=f"Unknown account: {account}.")
    return account


def _accounts_disallowed_for_trader(
    requested: "set[str]", allowed: "list[str] | None",
) -> "set[str]":
    """Pure diff: which of `requested` account codes are NOT covered by
    `allowed`. Case/whitespace-insensitive (mirrors
    `admin.py:_coerce_assigned_accounts`'s own `.strip().upper()`
    normalisation of a stored `assigned_accounts` list, so a DB value
    saved in a different case than the request's `account` field still
    matches).

    `allowed=None` means "no restriction" — the caller's role is
    firm-wide (`_FIRM_WIDE_ROLES` in rbac.py) and this function is a
    no-op for it. `allowed=[]` (a trader with an empty
    `assigned_accounts` list) is NOT the same thing — it disallows
    every requested account, the documented fail-safe default in
    `rbac.py`'s own "Horizontal scoping" section ("empty = NONE —
    fail-safe").

    Shared by `/ticket` (`_validate_trader_account_scope`, below — one
    account) and `/basket` (`orders_basket.py:_bk_validate_account_scope`
    — potentially several accounts across groups) so the comparison
    rule lives in exactly one place, never duplicated.
    """
    if allowed is None:
        return set()
    allowed_norm = {str(a).strip().upper() for a in allowed if a}
    return {a for a in requested if a.strip().upper() not in allowed_norm}


def _trader_account_scope_error(account: str) -> HTTPException:
    """403 for a trader-role caller whose requested account is outside
    their own `assigned_accounts`.

    Masked, unlike `_ticket_validate_account`'s "Unknown account"
    message: by the time this raises, `account` has already passed
    `_ticket_validate_account`'s/`_loaded_accounts()`'s "is this a real,
    registered account" check — it is a genuine registered account
    code, not the caller's own unregistered raw input (the exact
    distinction `TestUnknownAccountMessageLeftUnmasked`
    (`test_preflight_audit_db_account_mask_2026_12.py`) draws for why
    THAT message is correctly left unmasked). This `detail` is
    persisted into `audit_log.summary` (`AuditMiddleware`'s
    `_audit_parse_summary` stores a 403 response's `detail` verbatim)
    and into `mcp_audit.result_summary` (`lab.py`'s
    `_audit("error", f"{e.status_code}: {e.detail}")`) — the same leak
    class `_ticket_record_preflight_block` was fixed for in that same
    test module."""
    from backend.shared.helpers.utils import mask_account
    masked = mask_account(account) if account else account
    return HTTPException(
        status_code=403,
        detail=(
            f"Account {masked} not in your assigned_accounts list. "
            f"Ask an admin to grant access, or pick an account you own."
        ),
    )


def _ticket_closed_market_detail(exchange: str, sym: str) -> str:
    """Build the 409 detail message for a closed-exchange order rejection.

    Mentions the evening-session override (2026-10-20 fix) when the
    exchange's segment config declares `evening_open_on_holidays: true`
    (e.g. MCX) — the generic "market hours" wording alone doesn't explain
    why the same exchange can be open past 17:00 on a holiday."""
    from backend.api.algo.agent_engine import _segment_for_exchange
    from backend.shared.helpers.utils import config as _cfg

    seg = (exchange or "").upper()
    seg_name = _segment_for_exchange(exchange)
    seg_cfg = ((_cfg.get("market_segments", {}) or {}).get(seg_name, {}) or {}) if seg_name else {}
    if seg_cfg.get("evening_open_on_holidays"):
        return (f"Exchange {seg} is closed. Orders for {sym} can only be "
                f"placed during {seg}'s market hours, or its evening "
                f"session on a holiday.")
    return (f"Exchange {seg} is closed. Orders for {sym} can only be "
            f"placed during {seg}'s market hours (IST holidays apply).")


def _opl_preflight_log_suffix(pf: dict) -> str:
    """Return the blocked-codes suffix for the preflight log line.

    Returns '' when ok, else ' — N blocker(s): CODE1, CODE2'.
    Extracted from _ticket_run_preflight to remove inline ternary."""
    if pf.get("ok"):
        return ""
    codes = ', '.join(b.get('code', '?') for b in pf.get('blocked', []))
    return f" — {len(pf['blocked'])} blocker(s): {codes}"


def _ticket_check_mcx_size_cap(
    data, sym: str, contracts: int, lot_size: int,
) -> None:
    """Hard MCX_MAX_LOTS-lot cap for MCX/NCO. Input `contracts = lots ×
    lot_size` (already validated) so lots = contracts // lot_size is exact.

    Close orders are exempt — the operator must be able to close any
    open position regardless of size, so no cap is enforced when
    intent == 'close'.

    `data.intent` here is the value `_ticket_enforce_lot_and_fat_finger`
    already normalized to the SERVER-VERIFIED result earlier in the same
    request (called first in `ticket_order_handler`, before this function
    runs from `_ticket_place_live`) — not the raw client claim. For MCX/
    NCO specifically this close exemption is the ONLY size guard (G2 above
    exempts MCX/NCO unconditionally), so trusting an unverified claim here
    would have been a complete bypass of this cap (2026-09-27 audit)."""
    _ticket_exch = exch_or_default(data.exchange)
    if not is_commodity_exchange(_ticket_exch):
        return
    if (getattr(data, "intent", None) or "").lower() == "close":
        return
    _lots = max(1, contracts // lot_size) if lot_size > 0 else contracts
    if lot_cap_breached(_ticket_exch, _lots, False):
        logger.error(
            f"[MCX-SIZE-GUARD] {_ticket_exch}/{sym}: lots={_lots} "
            f"lot_size={lot_size} — exceeds {MCX_MAX_LOTS}-lot "
            f"safety cap. Refusing order."
        )
        raise HTTPException(
            status_code=422,
            detail=(
                f"Order size {_lots} lots for {sym} exceeds "
                f"the {MCX_MAX_LOTS}-lot safety limit. If intentional, "
                f"contact support to increase the limit."
            ),
        )


def _opl_chase_eligible(data, order_type: str) -> bool:
    """Return True when the ticket qualifies for the live chase loop.

    Requires chase=True, LIMIT order type, and a positive price.
    Extracted from _ticket_place_or_chase_live to reduce CC there."""
    return bool(
        data.chase
        and order_type == "LIMIT"
        and data.price is not None
        and data.price > 0
    )


def _opp_paper_write_placed_event(
    algo_order_id: int, account: str, sym: str, side: str, qty: int, data,
) -> None:
    """Fire-and-forget: write the 'placed' AlgoOrderEvent."""
    try:
        from backend.api.algo.order_events import write_event as _write_evt
        spawn_retained(_write_evt(
            algo_order_id, "placed",
            f"[PAPER-TICKET] manual {side} {qty} {sym} "
            f"{'@₹' + f'{data.price:.2f}' if data.price is not None else '@MARKET'}",
            payload={
                "account": account, "price": data.price,
                "exchange": exch_or_default(data.exchange),
                "source": "ticket",
            },
        ))
    except Exception:
        pass


def _opp_paper_record_manual_event(
    algo_order_id: int, account: str, sym: str, side: str, qty: int, data,
) -> None:
    """Fire-and-forget: record the manual_event for the paper ticket."""
    try:
        from backend.api.algo.agent_engine import record_manual_event
        spawn_retained(record_manual_event(
            outcome="action_success", source=data.source or "ticket",
            account=account, symbol=sym,
            exchange=exch_or_default(data.exchange), side=side,
            qty=qty, mode="paper", order_id=str(algo_order_id),
        ))
    except Exception:
        pass


def _opp_shadow_write_placed_event(
    algo_order_id: int, account: str, sym: str, side: str, qty: int, data,
) -> None:
    """Fire-and-forget: write the 'placed' AlgoOrderEvent for a shadow
    ticket. Mirrors `_opp_paper_write_placed_event` but labeled
    [SHADOW-TICKET], never [PAPER-TICKET] — the two must stay visibly
    distinguishable in the order event log."""
    try:
        from backend.api.algo.order_events import write_event as _write_evt
        spawn_retained(_write_evt(
            algo_order_id, "placed",
            f"[SHADOW-TICKET] manual {side} {qty} {sym} "
            f"{'@₹' + f'{data.price:.2f}' if data.price is not None else '@MARKET'}",
            payload={
                "account": account, "price": data.price,
                "exchange": exch_or_default(data.exchange),
                "source": "ticket",
            },
        ))
    except Exception:
        pass


def _ticket_reject_non_live_on_prod(mode: "str | None") -> None:
    """Sprint 6 (D1/OD-1) — prod is live-only. A manual ticket's `mode`
    other than the literal string `"live"` (today that's only `"paper"`
    — `"draft"` never reaches the backend at all, see
    `OrderTicket.svelte`'s own mode gate around its `placeTicketOrder()`
    call) has no destination left on prod: `_ticket_place_paper()` uses
    `get_prod_paper_engine()`, whose boot-time `recover_from_db()` only
    ever re-registers rows for a future chase that no longer exists on
    prod after this sprint (see `paper.py`'s one-shot live-only
    migration). Refused OUTRIGHT, before any other validation runs, so
    a non-live ticket never gets as far as a persisted `AlgoOrder` row.

    Extracted as its own function (rather than an inline check in
    `ticket_order_handler`) purely to keep that function's own
    cyclomatic complexity under the push-gate threshold — same pattern
    this module already uses for `_ticket_enforce_lot_and_fat_finger`
    and friends.

    Dev is UNAFFECTED — this is gated on `is_prod_branch()`, and dev's
    own paper routing (`_ticket_place_paper`) is untouched; this check
    is a complete no-op there.

    The MCP `place_order` tool shares this exact pipeline
    (`kite_server.py` → `POST /api/mcp/place-order` → `lab.py` →
    `ticket_order_handler`) and its own `PlaceOrderRequest.mode`
    defaults to `"paper"` — so on prod, MCP placement now requires an
    EXPLICIT `mode="live"` or it 403s here, same as a manual ticket.
    """
    from backend.shared.helpers.utils import is_prod_branch

    if is_prod_branch() and mode != "live":
        raise HTTPException(
            status_code=403,
            detail=(
                "Non-live tickets are not available on prod — paper "
                "trading runs on dev only. Submit with mode='live', or "
                "use dev.ramboq.com for a paper order."
            ),
        )
