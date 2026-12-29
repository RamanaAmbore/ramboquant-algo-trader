"""Which expiry legs count as still open near and after the close (#110 D4).

The T-10 urgent alert and the T+5 report used to list only rows that were
HELD / OPEN / UNFILLED / CANCEL_FAILED. A leg whose newest row was REJECTED
(or killed, or superseded and not staged again) was silently left out, and a
leg the agent never staged at all had no row to list.

Now: the newest row per leg counts as open unless it is FILLED or the system
resolved it because the position was flat. That list is unioned with a fresh
position scan (the same scan the close agent runs): a leg that still needs
closing and has no open row is listed as having no close order.
"""

from __future__ import annotations

from types import SimpleNamespace

from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger(__name__)

FLAT_RESOLVED_MARK = "auto-resolved by auto-release"   # written by order_release._release_settle_flat
NO_ORDER = "NO CLOSE ORDER"


def is_resolved(row) -> bool:
    """The leg of this (newest) row needs nothing more: filled, or cancelled
    by the system because the position was confirmed flat."""
    status = (getattr(row, "status", "") or "").upper()
    if status == "FILLED":
        return True
    return status == "CANCELLED" and FLAT_RESOLVED_MARK in (getattr(row, "detail", "") or "")


def newest_open_rows(rows, in_bucket) -> list:
    """Newest row per (account, symbol, side) among rows `in_bucket` accepts,
    kept when not resolved."""
    latest: dict[tuple, object] = {}
    for r in rows:
        if not in_bucket(r):
            continue
        key = (r.account, r.symbol, r.transaction_type)
        if key not in latest or r.id > latest[key].id:
            latest[key] = r
    return sorted((r for r in latest.values() if not is_resolved(r)),
                  key=lambda r: (r.account, r.symbol))


def unstaged_scan_legs(scan_legs, open_rows) -> list:
    """Scanned legs with no open row, as row-shaped records for the report."""
    have = {(r.account, r.symbol, r.transaction_type) for r in open_rows}
    out = []
    for p in scan_legs or []:
        try:
            qty = int(p.residual_qty)
        except (TypeError, ValueError):
            continue
        if qty == 0:
            continue
        side = "SELL" if qty > 0 else "BUY"
        if (p.account, p.tradingsymbol, side) in have:
            continue
        out.append(SimpleNamespace(id=None, account=p.account, symbol=p.tradingsymbol,
                                   exchange=p.exchange, transaction_type=side,
                                   quantity=abs(qty), filled_quantity=0, status=NO_ORDER,
                                   detail="", broker_order_id=""))
    return sorted(out, key=lambda r: (r.account, r.symbol))


# -- the live book (#157) -------------------------------------------------------
_ROW_FIELDS = ("id", "account", "symbol", "exchange", "transaction_type", "quantity",
               "filled_quantity", "status", "detail", "broker_order_id", "created_at")


def _read_book() -> tuple[dict, set]:
    """({(account, symbol): net quantity}, accounts whose positions were read fresh).
    An account is fresh only when an unflagged frame naming it came back."""
    from backend.api.algo.expiry_frame_flags import FLAGS
    from backend.brokers import broker_apis
    qty: dict = {}
    fresh: set = set()
    for df in broker_apis.fetch_positions(force_refresh=True):
        if any(df.attrs.get(flag) for flag in FLAGS):
            continue
        if df.attrs.get("account"):
            fresh.add(df.attrs["account"])
        if df.empty:
            continue
        for account, symbol, quantity in zip(df["account"], df["tradingsymbol"], df["quantity"]):
            fresh.add(account)
            qty[(account, symbol)] = qty.get((account, symbol), 0) + int(quantity or 0)
    return qty, fresh


async def prod_live() -> "tuple[dict, set] | None":
    """The broker positions now. Prod only, like `prod_scan`."""
    from backend.shared.helpers.utils import is_prod_branch
    if not is_prod_branch():
        return None
    import asyncio
    return await asyncio.to_thread(_read_book)


def _still_open(row, qty: dict):
    """The row with `quantity - filled_quantity` set to what the live position still
    needs on this side; None when the position is closed or reversed."""
    have = qty.get((row.account, row.symbol), 0)
    left = -have if row.transaction_type == "BUY" else have
    if left <= 0:
        return None
    values = {f: getattr(row, f, None) for f in _ROW_FIELDS}
    values["quantity"] = max(int(row.quantity or 0), left)
    values["filled_quantity"] = values["quantity"] - left
    return SimpleNamespace(**values)


async def live_or_note(live, rows: list) -> tuple[list, str]:
    """(rows whose position is still open, note). A row of an account that could not be
    read stays as the order says, and the note names the account."""
    if live is None or not rows:
        return rows, ""
    try:
        book = await live()
    except Exception as e:
        logger.error(f"[EXPIRY-TERMINAL] live positions unreadable: {e}")
        return rows, "Live positions unreadable: this list is from order rows only. Check the book."
    if book is None:
        return rows, ""
    qty, fresh = book
    kept = [r if r.account not in fresh else _still_open(r, qty) for r in rows]
    unread = sorted({r.account for r in rows} - fresh)
    note = ""
    if unread:
        from backend.shared.helpers.utils import mask_account
        note = ("Live positions not confirmed for " + ", ".join(map(mask_account, unread))
                + ": their legs are from order rows. Check the book.")
    return [r for r in kept if r is not None], note


async def prod_scan(exchange: str, expiry_day) -> list:
    """Fresh scan for the terminal check. Prod only (dev is paper and must
    not page on a scan); a failure is the caller's to report."""
    from backend.shared.helpers.utils import is_prod_branch
    if not is_prod_branch():
        return []
    from backend.api.algo.expiry_deadman import _scan_legs
    return await _scan_legs(exchange, expiry_day)


async def scan_or_note(scan, exchange: str, expiry_day) -> tuple[list, str]:
    """(scan legs, note). A failed scan never hides the row-based list: the
    note says the list is from order rows only."""
    if scan is None:
        return [], ""
    try:
        return list(await scan(exchange, expiry_day)), ""
    except Exception as e:
        logger.error(f"[EXPIRY-TERMINAL] {exchange}: position scan failed: {e}")
        return [], "Position scan failed: this list is from order rows only. Check the book."
