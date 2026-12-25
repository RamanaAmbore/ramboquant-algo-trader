"""Keep a failed account's orders in the book (#56 G17).

When one account's broker fetch fails, its rows must not silently vanish from
the response and from the saved snapshot. They are carried from the last good
snapshot and the account is listed in `stale_accounts` so the UI can say so.
"""
import msgspec

from backend.shared.helpers.ramboq_logger import get_logger
from backend.shared.helpers.utils import mask_account

logger = get_logger("backend.api.routes.orders")


def carry_failed_accounts(rows: list, failed: list) -> list:
    """`rows` plus the last-snapshot rows of the `failed` raw accounts."""
    if not failed:
        return rows
    from backend.api.routes.orders_helpers import _load_order_book_snapshot_sync
    from backend.api.schemas import OrderRow
    try:
        snap = _load_order_book_snapshot_sync("orders")
        old = msgspec.json.decode(snap[0].encode(), type=list[OrderRow]) if snap else []
    except Exception as e:
        logger.warning(f"orders carry-over decode failed: {e}")
        return rows
    have = {r.order_id for r in rows}
    return rows + [r for r in old if r.account in failed and r.order_id not in have]


def masked(accounts: list) -> list:
    return sorted({mask_account(a) for a in accounts})
