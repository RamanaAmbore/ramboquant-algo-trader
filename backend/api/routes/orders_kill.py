"""
Kill (cancel) status classification helpers.

Moved verbatim from orders.py (no behaviour change); orders re-exports
every name. Route handlers, patched names and stateful pieces stay in orders.
This module never imports from orders.
"""

from backend.shared.helpers.ramboq_logger import get_logger
from datetime import datetime
from datetime import timezone

logger = get_logger("backend.api.routes.orders")


def _rco_apply_kill_status(row, err_msg: str) -> None:
    """Stamp CANCELLED or CANCEL_FAILED status + detail onto the row."""
    if err_msg:
        row.status = "CANCEL_FAILED"
        row.detail = ((row.detail or "")[:200] + f" · cancel failed: {err_msg}")
    else:
        row.status = "CANCELLED"
        row.detail = ((row.detail or "")[:200] + " · killed by operator")


_KILL_RETRYABLE_STATUSES = frozenset({"OPEN", "CANCEL_FAILED"})


def _rco_kill_already_terminal_response(status: str) -> dict:
    """Early-return response for a row this endpoint will not act on.
    FILLED/REJECTED are genuinely final — nothing could still be
    cancelled, so `ok: false` (the kill did not, and could not, achieve
    anything — never read this as a successful kill). Every other
    non-retryable status (already CANCELLED, UNFILLED, HELD, ...) is
    the desired end-state already reached — `ok: true`.
    """
    from backend.shared.order_limits import ALGO_ORDER_FINAL_STATUSES
    ok = status not in ALGO_ORDER_FINAL_STATUSES
    return {
        "ok": ok, "already_terminal": True, "status": status,
        "err": None if ok else f"order already {status.lower()} — nothing to kill",
    }


def _rco_kill_predates_current_session(row) -> bool:
    """True when *row* was created in a PRIOR trading session (the
    [08:00 IST, next 08:00 IST) boundary this codebase uses everywhere
    else — see `expiry_freeze.session_date_of`). Every order this app
    places is day-validity — a row from a prior session cannot still be
    genuinely resting live at the broker, no matter what our own stale
    CANCEL_FAILED status says or what the broker's cancel call just
    returned (almost certainly "order not found" — the broker's own
    book has long since rolled over)."""
    from backend.api.algo.expiry_freeze import session_date_of
    created_at = getattr(row, "created_at", None)
    if created_at is None:
        return False
    return session_date_of(created_at) < session_date_of(datetime.now(timezone.utc))


def _rco_kill_force_resolve_stale(row, err_msg: str) -> None:
    """Force-resolve a CANCEL_FAILED retry whose broker cancel ALSO
    failed, for a row that predates the current trading session (see
    `_rco_kill_predates_current_session`) — the operator's ONLY path to
    clear a permanently-stuck stale CANCEL_FAILED row, reusing the
    existing Kill button rather than adding new UI/endpoints. Resolves
    to CANCELLED (deliberately non-final — a genuinely-confused late
    fill postback can still apply) with an explicit note distinguishing
    this from a real broker-confirmed cancel."""
    row.status = "CANCELLED"
    row.detail = ((row.detail or "")[:200]
                  + f" · force-resolved by operator: order predates current "
                  f"trading session, broker has no record ({err_msg}) — "
                  f"verify positions/order book manually")


# Broker error text that genuinely means "this order no longer exists at
# the broker" — distinct from e.g. a wrong `variety` parameter (AMO rows
# use variety='amo', but `_rco_kill_live_mode` always sends 'regular' —
# a pre-existing, separately-tracked gap, deferred per .claude/PLAN.md).
# A variety mismatch raises a DIFFERENT kind of broker error than "not
# found", so this list deliberately does NOT widen to match every
# failure — the stale force-resolve path below must never fire for an
# AMO order that's still genuinely resting live just because its cancel
# call used the wrong variety.
_RCO_KILL_GONE_HINTS = (
    "not found", "does not exist", "no such order", "unable to find",
    "invalid order id", "order id does not exist",
)


def _rco_kill_error_looks_gone(err_msg: str) -> bool:
    """True when a broker cancel-failure message itself indicates the
    order genuinely no longer exists — the narrowing condition for the
    stale-CANCEL_FAILED force-resolve path (see `_rco_kill_force_resolve_stale`
    and `_RCO_KILL_GONE_HINTS` above)."""
    msg = (err_msg or "").lower()
    return any(h in msg for h in _RCO_KILL_GONE_HINTS)
