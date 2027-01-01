"""Guards for the no-broker-id reject path (#56 G1).

A live row has no broker id from its seed until the place call returns and
`_ticket_seed_broker_order_id` writes it. REJECTED is final, so the active-chases
reconcile must not judge a row while its placement may still be in flight, for a
HALT-deferred take-profit row (no id by design), or when the broker book already
holds the order under the row's tag. Unknown never rejects, and a missing tag is
proof of absence only in a book that can show it (`_book_proves_absence`, #169).
This module never imports from orders.
"""
import asyncio
from datetime import datetime, timedelta, timezone

from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger("backend.api.routes.orders")

NO_ID_GRACE_S = 180
REPLACEMENT_UNCONFIRMED = "replacement unconfirmed"
_DEFERRED_MARKERS = ("[HALT] TP arm deferred", "[HALT] TP retry claimed")


def no_id_row_must_wait(r) -> bool:
    """True when the row is too young, or a HALT-deferred TP row."""
    detail = r.detail or ""
    if any(m in detail for m in _DEFERRED_MARKERS):
        return True
    ts = getattr(r, "created_at", None)
    # CANCEL_FAILED (place timeout) and an unconfirmed replacement (#227): the
    # order may have gone out just now, on an older row.
    if getattr(r, "status", None) == "CANCEL_FAILED" or REPLACEMENT_UNCONFIRMED in detail:
        ts = getattr(r, "ended_at", None) or ts
    if ts is None:
        return False
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    return (datetime.now(timezone.utc) - ts).total_seconds() < NO_ID_GRACE_S


async def _fetch_book():
    from backend.api.cache import get_or_fetch
    from backend.api.routes.orders_helpers import _ORDERS_TTL, _fetch_orders
    return await asyncio.wait_for(
        get_or_fetch("orders", _fetch_orders, ttl_seconds=_ORDERS_TTL), timeout=10.0)


_TAG_ECHO_BROKERS = frozenset({"zerodha_kite", "kite"})
_IST = timezone(timedelta(hours=5, minutes=30))


def _book_proves_absence(r, resp) -> bool:
    """True only when "no order under this tag" means the order does not exist:
    a loaded Kite account (Dhan and Groww book rows carry no tag; an account that
    is not loaded was never read), read live just now
    (not the closed-hours or carried-over snapshot), for a row created today
    (the broker book holds one day only)."""
    from backend.api.background import is_any_segment_open_cached
    from backend.api.algo.chase_recovery_guard import _known_broker_id
    from backend.shared.helpers.utils import mask_account
    try:
        if not is_any_segment_open_cached():
            return False
        # not `get_broker`: it answers "Kite" for an untyped account
        if _known_broker_id(r.account) not in _TAG_ECHO_BROKERS:
            return False
        if mask_account(r.account) in (getattr(resp, "stale_accounts", None) or []):
            return False
        ts = r.created_at
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=timezone.utc)
        return ts.astimezone(_IST).date() == datetime.now(_IST).date()
    except Exception as e:
        logger.debug(f"no-id reconcile: absence not provable for row #{r.id}: {e}")
        return False


async def find_order_id_by_tag(r) -> "tuple[bool, str | None]":
    """`_match_by_tag`, with "proven absent" only from a freshly read book: a
    cached one may predate the placement."""
    from backend.api.cache import invalidate
    answer = await _match_by_tag(r)
    if answer != (True, None):
        return answer
    invalidate("orders")
    return await _match_by_tag(r)


async def _match_by_tag(r) -> "tuple[bool, str | None]":
    """(answer_known, broker_order_id). Match is the ticket tag `rq-<row id>`
    plus symbol and side, so a neighbouring row id never matches.
    (True, None) = proven absent; (False, None) = unknown."""
    try:
        resp = await _fetch_book()
    except Exception as e:
        logger.debug(f"no-id reconcile: order book unavailable: {e}")
        return False, None
    tag = f"rq-{r.id}"
    # Basket legs placed before #169 carry the basket id, which sibling legs
    # share: such a match cannot be attributed, so it only blocks the reject.
    basket_tag = getattr(r, "basket_tag", None)
    unsure = False  # a shared basket tag, or our tag on another leg
    for o in (getattr(resp, "rows", None) or []):
        replaced = str(getattr(r, "superseded_broker_order_ids_json", None) or "")
        if not getattr(o, "order_id", "") or f'"{o.order_id}"' in replaced:
            continue   # a replaced order carries the same tag; never adopt it
        this_leg = (str(getattr(o, "tradingsymbol", "")) == str(r.symbol)
                    and str(getattr(o, "transaction_type", "")).upper()
                    == str(r.transaction_type).upper())
        if getattr(o, "tag", None) == tag:
            if this_leg:
                return True, str(o.order_id)
            unsure = True
        elif this_leg and basket_tag and getattr(o, "tag", None) == basket_tag:
            unsure = True
    # in a thread: the account type may be a blocking conn-service call
    if unsure or not await asyncio.to_thread(_book_proves_absence, r, resp):
        return False, None
    return True, None
