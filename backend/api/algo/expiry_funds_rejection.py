"""A funds or margin rejection on an expiry-day close is escalated at once (#120).

The chase treats a margin / RMS rejection as non-recoverable (a repriced
retry fails the same way) and ends with the ordinary order-failure alert,
which is subject to the alert cooldown. On expiry day the leg is then staged
again in cycle 2 and rejected again, and the first action-required message
was the T-10 "legs still open" alert. Buying back a short option that the
account cannot fund needs the operator (add funds, free margin or close by
hand) while there is still time, so the rejection now sends one
action-required alert per account and symbol per day, at the rejection.

Alert only. Order behaviour is unchanged: no retry is added, the rejection
stays non-recoverable, and nothing is offset with a future automatically.
"""

from __future__ import annotations

from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger(__name__)

FUNDS_HINTS = ("margin", "fund", "rms")


def is_funds_rejection(message: str | None) -> bool:
    msg = (message or "").lower()
    return any(h in msg for h in FUNDS_HINTS)


def is_expiry_close_chase(cfg) -> bool:
    """Either cycle's expiry close chase: close intent plus the expiry-only
    rejection-hold fields (the same marks `is_deadline_close` reads, without
    its HIGH-tier condition)."""
    return (getattr(cfg, "intent", None) == "close"
            and (getattr(cfg, "rejection_hold_policy", None) is not None
                 or getattr(cfg, "rejection_hold_close_time_utc", None) is not None))


def escalate_funds_rejection(cfg, account: str, symbol: str, side: str, qty,
                             message: str | None) -> bool:
    """Send the action-required alert when an expiry close was rejected for
    funds or margin. Returns True when it was sent. Never raises."""
    try:
        if not is_expiry_close_chase(cfg) or not is_funds_rejection(message):
            return False
        from backend.api.algo.expiry_escalation import send_expiry_action_alert
        from backend.shared.helpers.utils import mask_account
        body = (f"{mask_account(account)} {side} {qty} {symbol} was rejected by the broker for "
                f"funds or margin: {message}. A retry at another price fails the same way, so "
                f"the automatic close cannot complete this leg. Add funds or free margin, then "
                f"release or place the close by hand. Left open, the option goes to exercise "
                f"or devolvement at the close.")
        logger.error(f"[EXPIRY-FUNDS] {body}")
        return send_expiry_action_alert(
            "Expiry close rejected for funds: act now", body,
            episode=f"funds_rejected:{account}:{symbol}")
    except Exception as e:
        logger.error(f"[EXPIRY-FUNDS] escalation failed for {symbol}: {e}")
        return False
