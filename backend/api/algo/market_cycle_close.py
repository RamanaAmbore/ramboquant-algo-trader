"""Close-price tasks (#141): per exchange family `price_close_*` at the close,
`price_settle_*` from close+15, and the daily `price_fill` for sessions still missing
prices or a close write of the held book (weekends, holidays, restarts). Every body refuses to store after 08:00 of that
exchange's next open day (`price_capture`).

Every task has a time limit (#160, the #143 pattern): a hung one would hold one of the run
slots and keep the 08:00 marker waiting. A cut is alerted as running too long and retried;
every write is one idempotent commit, and the held-book write is never split."""
from __future__ import annotations

from backend.api.algo import price_capture as pc
from backend.api.algo import price_session as ps
from backend.api.algo.market_cycle_stages import (
    CDS_OPEN, CYCLE, MCX_OPEN, NSE_OPEN, cds_close, mcx_close, nfo_close, nse_close, start)
from backend.api.algo.market_cycle_types import (
    ALWAYS, EVERY_DAY, Ctx, next_day, offset)
from backend.shared.helpers import market_times as _mt
from backend.shared.helpers.settings_registry import USES_PRICE_SNAPSHOT

_DAYS = {"NSE": NSE_OPEN, "NFO": NSE_OPEN, "CDS": CDS_OPEN, "MCX": MCX_OPEN}
_STAGES = {"NSE": nse_close, "NFO": nfo_close, "CDS": cds_close, "MCX": mcx_close}
_NEXT_MORNING = next_day(CYCLE.at(lambda: _mt.SESSION_RESET))
LIMIT_S = 900                  # one family's close: quote batches and price writes
LONG_LIMIT_S = 1800            # held book and sparklines too (`price_fill`: every family)


def _settle_offset() -> int:
    from backend.api.algo.market_lifecycle import _settled_offset_minutes
    return _settled_offset_minutes()


async def _sparkline(session) -> None:
    """The close set has sparklines too, dated to its session."""
    from backend.api.algo.daily_snapshot import snapshot_sparkline
    await snapshot_sparkline(settled=True, target_date=session)


def _declare(market: str) -> None:
    stage = _STAGES[market]
    name = market.lower()

    @stage.task(f"price_close_{name}", days=_DAYS[market], catchup=ALWAYS,
                uses=USES_PRICE_SNAPSHOT, limit_s=LIMIT_S)
    async def price_close(ctx: Ctx) -> None:
        await pc.capture(market, ctx.cycle_date)

    @stage.task(f"price_settle_{name}", days=_DAYS[market], catchup=ALWAYS,
                uses=USES_PRICE_SNAPSHOT, at=offset(stage.at, _settle_offset), limit_s=LONG_LIMIT_S)
    async def price_settle(ctx: Ctx) -> None:
        await pc.settle_session(market, ctx.cycle_date, refetch=True)
        await _sparkline(ctx.cycle_date)


for _market in ps.MARKETS:
    _declare(_market)


@start.task("price_fill", days=EVERY_DAY, catchup=ALWAYS, uses=USES_PRICE_SNAPSHOT,
            until=_NEXT_MORNING, limit_s=LONG_LIMIT_S)
async def price_fill(ctx: Ctx) -> None:
    """The last session of each exchange family: whatever is still unpriced or has no
    book rows. One family's failure does not stop the others."""
    errors = []
    for market in ps.MARKETS:
        try:
            session = await ps.last_session(market, pc.clock())
            if session is None:
                errors.append(f"{market}: calendar unreadable")
                continue
            if await pc.settle_session(market, session):
                await _sparkline(session)
        except Exception as e:
            errors.append(f"{market}: {type(e).__name__}: {e}")
    if errors:
        raise pc.FetchFailed("; ".join(errors))
