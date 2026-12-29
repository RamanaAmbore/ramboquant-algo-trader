"""Tasks of stage "0800-all-open" (#133, the 08:00 session reset; NSE market days):
`prev_close_marker`, then `draft_sweep`. Bodies are the existing functions of
`background_tasks.session_cycle`.

The marker writes no price: the previous close stays `daily_book.ltp` of the prior session
(protected rule). It is what the daily P&L sync gate waits for. The 08:00 price reset
(price = previous close until the open) needs no task: the readers apply it
(`helpers/price_for`, the pre-open pin of positions / holdings).

Both tasks have a time limit (#143): a hung one is cut, alerted and retried, so it cannot
keep the marker (and so the P&L sync) waiting on a dead attempt."""
from __future__ import annotations

from datetime import date

from backend.api.algo.market_cycle_stages import CYCLE, NSE_OPEN, all_open
from backend.api.algo.market_cycle_start import marker_date
from backend.api.algo.market_cycle_types import ALWAYS, Ctx
from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger(__name__)

LIMIT_S = 300                  # settings / draft-order DB work only


def _sc():
    from backend.api.background_tasks import session_cycle
    return session_cycle


async def _marker_done(d: date) -> bool:
    got = await marker_date(CYCLE.marker("prev_close_marker"))
    return got is not None and got >= d


@all_open.task("prev_close_marker", days=NSE_OPEN, catchup=ALWAYS, done=_marker_done, uses=(),
               limit_s=LIMIT_S)
async def prev_close_marker(ctx: Ctx) -> None:
    """A late start after the day's close snapshot is marked without a transition."""
    sc = _sc()
    if await sc._pcf_eod_already_fired_today(ctx.cycle_date):
        logger.warning("prev_close new-session transition SKIPPED — today's EOD snapshot "
                       "already fired (08:00 run was missed).")
        await sc._pcf_mark_done(ctx.cycle_date)
        return
    await sc._pcf_transition(ctx.cycle_date)


@all_open.task("draft_sweep", days=NSE_OPEN, catchup=ALWAYS, needs=("prev_close_marker",),
               uses=(), limit_s=LIMIT_S)
async def draft_sweep(ctx: Ctx) -> None:
    await _sc()._run_draft_sweep()
