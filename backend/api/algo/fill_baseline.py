"""The position held just before an order was placed, and the post-fill check
that compares against it (#198).

A first read taken after the fill has usually been booked already shows the
new quantity, so no change is ever seen. The figure is noted before placement,
keyed by (account, symbol): a postback can arrive before the order id is known
and a chase changes the id on every re-quote. A failed or stale read is
"unknown", never 0.
"""
from __future__ import annotations

import asyncio
from datetime import datetime
from zoneinfo import ZoneInfo

from backend.api.algo.account_positions import fetch_account_positions
from backend.brokers.priority import order_to_thread
from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger(__name__)

_NOTE_TIMEOUT_S = 1.5     # an order is never held back longer than this
_MAX_ENTRIES = 500
_BEFORE: dict[tuple[str, str], tuple[str, int]] = {}   # key -> (IST day, qty)


def _today() -> str:
    return datetime.now(ZoneInfo("Asia/Kolkata")).date().isoformat()


async def _read_frames(account: str, run=asyncio.to_thread) -> list:
    """The account's positions. Raises on a stale or failed substitute."""
    dfs = await run(fetch_account_positions, account=account, force_refresh=True)
    if account and any(df.attrs.get("stale") or df.attrs.get("fetch_failed") for df in dfs or []):
        raise RuntimeError("positions read is stale")
    return dfs or []


def _qty(dfs: list, symbol: str) -> int:
    """Signed contracts of `symbol`, summed across products."""
    return sum(
        int(r.get("quantity", 0))
        for df in dfs
        for r in df.to_dict(orient="records")
        if r.get("tradingsymbol") == symbol
    )


async def note_before_order(account: str, *symbols: str) -> None:
    """Call before a live placement; one read covers all of an account's symbols.
    Read at order priority. Best effort, never raises."""
    if not account:
        return
    for symbol in symbols:     # an older figure must not stand in for this order
        _BEFORE.pop((account, symbol), None)
    try:
        dfs = await asyncio.wait_for(_read_frames(account, order_to_thread), _NOTE_TIMEOUT_S)
        noted = {(account, s): (_today(), _qty(dfs, s)) for s in symbols}
    except Exception as e:
        logger.debug("[FILL-POLL] no figure before order symbols=%s: %r", symbols, e)
        return
    _BEFORE.update(noted)
    while len(_BEFORE) > _MAX_ENTRIES:
        _BEFORE.pop(next(iter(_BEFORE)))


class FillCheck:
    """Decides, for one fill, when a positions read shows it."""

    def __init__(self, account: str, symbol: str, qty_delta: int) -> None:
        self.key = (account, symbol)
        self.qty_delta = qty_delta
        self.before: int | None = None
        self.noted = False      # True: `before` predates the order
        self.moved = False      # a change was seen that this fill does not explain

    async def start(self) -> None:
        day, qty = _BEFORE.get(self.key, ("", 0))
        if day == _today():
            self.before, self.noted = qty, True
            return
        try:
            self.before = await self._read_now()
        except Exception as e:
            logger.debug("[FILL-POLL] baseline read failed: %s", e)

    async def _read_now(self) -> int:
        return _qty(await _read_frames(self.key[0]), self.key[1])

    async def read(self) -> int | None:
        try:
            return await self._read_now()
        except Exception as e:
            logger.debug("[FILL-POLL] read failed: %s", e)
            return None

    def should_refresh(self, qty: int | None, *, last: bool) -> bool:
        if self.before is None:     # nothing to compare with
            return last
        exact = qty is not None and qty == self.before + self.qty_delta
        if not self.noted:
            return qty is not None and (exact or qty != self.before)
        if exact:
            _BEFORE[self.key] = (_today(), qty)   # the next fill starts here
            return True
        # Moved, but not by this fill alone: refresh at the end, trust no figure.
        self.moved |= qty is not None and qty != self.before
        if last and self.moved:
            _BEFORE.pop(self.key, None)
            return True
        return False
