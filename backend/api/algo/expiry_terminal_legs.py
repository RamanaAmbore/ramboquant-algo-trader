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


def _confirm_account(account: str) -> "dict | None":
    """{symbol: quantity} from the account's own uncached read, or None when it is
    not a good one. The combined frame cannot vouch for an account holding nothing
    (its empty frame carries no account mark)."""
    from backend.api.algo.order_release import _positions_data_unreliable
    from backend.api.algo.account_positions import fetch_account_positions
    try:
        dfs = fetch_account_positions(account)
    except Exception as e:
        logger.warning(f"[EXPIRY-TERMINAL] positions of one account not read: {e}")
        return None
    if not dfs or _positions_data_unreliable(dfs):
        return None
    held: dict = {}
    for df in dfs:
        if df.empty:
            continue
        for symbol, quantity in zip(df["tradingsymbol"], df["quantity"]):
            held[symbol] = held.get(symbol, 0) + int(quantity or 0)
    return held


def _read_book(accounts=()) -> tuple[dict, set]:
    """({(account, symbol): net quantity}, accounts whose positions were read fresh).
    An account is fresh when an unflagged mark names it, or (of `accounts`) when
    its own read is good."""
    from backend.api.algo.expiry_frame_flags import account_states
    from backend.brokers import broker_apis
    qty: dict = {}
    dfs = broker_apis.fetch_positions(force_refresh=True)
    states = account_states(dfs)
    fresh = {a for a, flags in states if not flags} - {a for a, flags in states if flags}
    for df in dfs:
        if df.empty:
            continue
        for account, symbol, quantity in zip(df["account"], df["tradingsymbol"], df["quantity"]):
            if account in fresh:
                qty[(account, symbol)] = qty.get((account, symbol), 0) + int(quantity or 0)
    for account in set(accounts) - fresh:
        held = _confirm_account(account)
        if held is None:
            continue
        fresh.add(account)
        qty.update({(account, symbol): q for symbol, q in held.items()})
    return qty, fresh


async def prod_live(accounts=()) -> "tuple[dict, set] | None":
    """The broker positions now. Prod only, like `prod_scan`."""
    from backend.shared.helpers.utils import is_prod_branch
    if not is_prod_branch():
        return None
    import asyncio
    return await asyncio.to_thread(_read_book, accounts)


def _still_open(row, qty: dict, needs: "dict | None"):
    """The row with `quantity - filled_quantity` set to what still needs closing:
    the held quantity on this side, cut to the residual after netting. None when
    the position is closed, reversed or netted."""
    have = qty.get((row.account, row.symbol), 0)
    left = -have if row.transaction_type == "BUY" else have
    cap = (needs or {}).get((row.account, row.symbol, row.transaction_type))
    if cap is not None:
        left = min(left, cap)
    if left <= 0:
        return None
    values = {f: getattr(row, f, None) for f in _ROW_FIELDS}
    values["quantity"] = max(int(row.quantity or 0), left)
    values["filled_quantity"] = values["quantity"] - left
    return SimpleNamespace(**values)


async def live_or_note(live, rows: list, *, needs: "dict | None" = None,
                       drop_unread: bool = False) -> tuple[list, str]:
    """(legs the book still holds and that netting leaves to close, note naming the
    accounts not read). `drop_unread` (after the close): a leg of an unread account is
    never claimed open. Before the close it stays as the order says."""
    if live is None or not rows:
        return rows, ""
    try:
        book = await live({r.account for r in rows})
    except Exception as e:
        logger.error(f"[EXPIRY-TERMINAL] live positions unreadable: {e}")
        book = ({}, set())
    if book is None:
        return rows, ""
    qty, fresh = book
    kept = [_still_open(r, qty, needs) if r.account in fresh
            else (None if drop_unread else r) for r in rows]
    unread = sorted({r.account for r in rows} - fresh)
    note = ""
    if unread:
        from backend.shared.helpers.utils import mask_account
        tail = ("nothing is claimed about their legs" if drop_unread
                else "their legs are from order rows")
        note = (f"Positions could not be read for {', '.join(map(mask_account, unread))}: "
                f"{tail}. Check the book.")
    return [r for r in kept if r is not None], note


class ScanLegs(list):
    """Legs to close, plus `needs`: (account, symbol, side) -> quantity the scan's
    netting leaves to close, and `unneeded`: the keys that are 0 only because the
    leg is out of the money (it can move back in before the close)."""
    needs: "dict | None" = None
    unneeded: frozenset = frozenset()


def _leg_needs(engine) -> tuple[dict, frozenset]:
    """`needs` and `unneeded` of the legs the scan classified. A leg of unknown
    moneyness, or of an account whose scan frame is not a fresh read, is absent:
    only the book caps it."""
    from backend.api.algo.expiry_frame_flags import degraded_frames
    bad = {a for a, _ in degraded_frames(getattr(engine, "_position_frames", None))}
    needs: dict = {}
    otm: set = set()
    for p in engine.state.positions or []:
        if p.account in bad or p.moneyness == "UNKNOWN":
            continue
        residual = int(p.residual_qty) if p.needs_close else 0
        for side, left in (("SELL", residual), ("BUY", -residual)):
            key = (p.account, p.tradingsymbol, side)
            needs[key] = needs.get(key, 0) + max(left, 0)
        if not p.needs_close and p.moneyness in ("OTM", "ATM"):
            otm.add((p.account, p.tradingsymbol, "SELL" if p.quantity > 0 else "BUY"))
    return needs, frozenset(otm)


def report_needs(scanned, phase: str) -> "dict | None":
    """The netting caps of this phase. Before the close an out-of-the-money leg is
    still listed."""
    needs = getattr(scanned, "needs", None)
    if needs is None or phase == "post":
        return needs
    return {k: v for k, v in needs.items() if k not in scanned.unneeded}


async def prod_scan(exchange: str, expiry_day) -> list:
    """Fresh scan for the terminal check. Prod only (dev is paper and must
    not page on a scan); a failure is the caller's to report."""
    from backend.shared.helpers.utils import is_prod_branch
    if not is_prod_branch():
        return []
    from backend.api.algo.expiry import ExpiryEngine
    from backend.api.algo.expiry_deadman import _scan_legs
    engine = ExpiryEngine()
    legs = ScanLegs(await _scan_legs(exchange, expiry_day, engine=engine))
    legs.needs, legs.unneeded = _leg_needs(engine)
    return legs


async def scan_or_note(scan, exchange: str, expiry_day) -> tuple[list, str]:
    """(scan legs, note). A failed scan never hides the row-based list: the
    note says the list is from order rows only."""
    if scan is None:
        return [], ""
    try:
        legs = await scan(exchange, expiry_day)
        return (legs if isinstance(legs, ScanLegs) else list(legs)), ""
    except Exception as e:
        logger.error(f"[EXPIRY-TERMINAL] {exchange}: position scan failed: {e}")
        return [], "Position scan failed: this list is from order rows only. Check the book."
