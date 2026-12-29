"""#172: between a close and the book write of that close the newest batch is older than
the session, so the closed-hours grid showed the session before's price as LTP. Such rows
take the stored close of the session (`price_snapshot`), as the quote routes do."""
from __future__ import annotations

from datetime import datetime

import msgspec

from backend.api.algo import price_session as ps
from backend.api.helpers import price_for
from backend.shared.helpers import market_times as _mt
from backend.shared.helpers.date_time_utils import INDIAN_TIMEZONE
from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger(__name__)


def _at_close(row, price: float, same_session: bool = False):
    """`row` (from an older batch) marked at `price`: its own price becomes the previous
    close and its total the baseline, so day P&L is this session's move only.
    `same_session`: the batch was written during this session, so its previous close
    and day P&L stand and only the move since the write is added."""
    old = float(row.last_price or 0.0)
    prev = old or float(row.prev_close or 0.0)
    qty = row.quantity
    pnl = row.pnl + (price - old) * qty if old > 0 else (price - row.average_price) * qty
    day = (price - prev) * qty if prev > 0 else 0.0
    if same_session and old > 0 and row.prev_close:
        prev = float(row.prev_close)
        day = float(row.day_change_val or 0.0) + (price - old) * qty
    # NAV prefers `m2m`: move it with the price, or drop it (NAV then takes `day`).
    m2m = row.m2m + (price - old) * qty if same_session and old > 0 and row.m2m is not None else None
    return msgspec.structs.replace(
        row, m2m=m2m, last_price=price, current_price=price, pnl=pnl, unrealised=pnl,
        prev_close=prev or None, prev_settlement_pnl=(pnl - day) if prev > 0 else None,
        day_change=(price - prev) if prev > 0 else 0.0, day_change_val=day,
        day_change_percentage=(day / abs(prev * qty) * 100.0) if prev > 0 else 0.0)


async def with_session_close(rows: list, captured: dict) -> list:
    """`captured[(account, symbol)]` is the row's batch stamp. Never raises."""
    try:
        now = price_for.clock()
        views = await price_for.views({(r.exchange, r.tradingsymbol) for r in rows}, now)
        out = []
        for row in rows:
            view = views.get((row.exchange, row.tradingsymbol))
            stamp = captured.get((row.account, row.tradingsymbol))
            if (view is None or view.kind != "closed" or not view.price or view.estimated
                    or not row.quantity or stamp is None):
                out.append(row)
                continue
            market = ps.market_of(row.exchange)
            session = (await price_for.phase(market, now)).session
            started = datetime.combine(session, _mt.SESSION_RESET, INDIAN_TIMEZONE)
            out.append(row if stamp >= ps.close_at(market, session)
                       else _at_close(row, view.price, stamp >= started))
        return out
    except Exception as e:
        logger.warning("[POSITIONS] session close not applied: %s", e)
        return rows
