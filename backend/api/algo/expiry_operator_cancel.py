"""Operator cancel of a held expiry close sticks for the session (#112).

The expiry agent re-fires every few minutes. A leg whose HELD close the
operator cancelled must not be staged again that session. The older check
(`_al_agent_close_recently_cancelled_this_session`) recognised a cancel by
shape only: `status == 'CANCELLED'` with an empty `broker_order_id`. Rows
cancelled by the SYSTEM have the same shape (a hold auto-resolved because the
position was flat, a chase killed before its first placement, a stale row
force-resolved), so they suppressed the leg as if the operator had said no.

The expiry path now also requires the operator's own mark, which only
`order_release.cancel_held_order(actor="operator")` writes into `detail`.
A CANCEL_FAILED row, a chase kill and an external cancel never carry it.
"""

from __future__ import annotations

OPERATOR_CANCEL_MARK = "cancelled by operator"


def is_operator_cancelled_hold(row) -> bool:
    """True only for a hold the operator cancelled before it reached the
    broker: CANCELLED, never placed, and carrying the operator's mark."""
    return ((getattr(row, "status", "") or "").upper() == "CANCELLED"
            and not (getattr(row, "broker_order_id", "") or "")
            and OPERATOR_CANCEL_MARK in (getattr(row, "detail", "") or ""))


def _aware(dt):
    from datetime import timezone
    return dt.replace(tzinfo=timezone.utc) if dt is not None and dt.tzinfo is None else dt


def cancelled_in_window(row, since) -> bool:
    """An operator cancel suppresses re-staging only inside the close cycle
    the cancelled row was staged in: `since` is that cycle's start. The next
    cycle stages the leg again if it is still open. `since=None` keeps the
    whole-session scope."""
    if since is None:
        return True
    created = _aware(getattr(row, "created_at", None))
    return created is not None and created >= _aware(since)
