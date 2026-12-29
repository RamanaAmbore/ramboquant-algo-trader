"""Close jobs, part a (#139): `nonmcx_unsub`, `mcx_ticker_stop`, `broker_daily` and
`visitor_log`. Bodies are the existing functions of `background_tasks`; when and on which
days they run is what their own schedulers did.

The two ticker jobs are `every_day`: whether the gate has a session is `session_close`'s
answer, as before, not `market_day` (they differ, e.g. on a zero-width special-session row).

All are `slotless` (each had its own loop or tick) and quiet: their bodies log their own
errors, and a server that was down past a window raises nothing, as before.

The unsubscribe and the stop act on this process's own ticker only: under the conn service
(prod and dev share its ticker) both bodies are no-ops. A restart inside the window does
them again (`per_process`), since start-up connects the ticker at any hour."""
from __future__ import annotations

from datetime import date, datetime, time as dtime, timedelta

from backend.api.algo.market_cycle_stages import CYCLE, mcx_close, nse_close
from backend.api.algo.market_cycle_types import EVERY_DAY, ONCE, Ctx, NotApplicableNow, next_day
from backend.shared.helpers import market_times as _mt
from backend.shared.helpers.ramboq_logger import get_logger
from backend.shared.helpers.settings_registry import USES_VISITOR_LOG

logger = get_logger(__name__)

UNSUB_LIMIT_S = 120              # may read the MCX instrument list from the broker
STOP_LIMIT_S = 60
REPORT_LIMIT_S = 900             # DB rollup; log parse with geo look-ups

_TICKER_AFTER_CLOSE_MIN = 1
_BROKER_AFTER_CLOSE_MIN = 15


def _bt(module: str):
    import importlib
    return importlib.import_module(f"backend.api.background_tasks.{module}")


async def _quiet(row, rows, now) -> bool:
    return True


# -- ticker ------------------------------------------------------------------------
def _session_close(gate: str, exchange: str, d: date) -> "dtime | None":
    """The gate's close of the date (date rows, special sessions); None = no session."""
    from backend.api.helpers import exchange_clock
    from backend.api.helpers.market_status_resolver import session_close
    return session_close(exchange_clock._effective_gate_rows_for_date(gate, d), exchange, d)


def _after_close(gate: str, exchange: str):
    """A minute after the gate's close; the usual close when there is no session, so the
    trigger always resolves (the body then does nothing)."""
    def resolve(d: date) -> datetime:
        close = _session_close(gate, exchange, d) or CYCLE.close_of(exchange, regular=True)(d).time()
        return datetime.combine(d, close, tzinfo=CYCLE.tz) + timedelta(minutes=_TICKER_AFTER_CLOSE_MIN)
    return resolve


def _just_inside(end):
    """The windows below are half open: a run at `end` itself is too late."""
    return lambda d: end(d) - timedelta(seconds=1)


async def _unsubscribed(d: date) -> bool:
    return _bt("session_cycle")._unsub_nonmcx_done_global == d


async def _stopped(d: date) -> bool:
    return _bt("session_cycle")._ticker_stop_done_global == d


# never after midnight
@nse_close.task("nonmcx_unsub", days=EVERY_DAY, catchup=ONCE, at=_after_close("NON-MCX", "NSE"),
                until=_just_inside(CYCLE.end_of_day(0)), done=_unsubscribed, covered=_quiet,
                uses=(), limit_s=UNSUB_LIMIT_S, per_process=True, slotless=True)
async def nonmcx_unsub(ctx: Ctx):
    if _session_close("NON-MCX", "NSE", ctx.cycle_date) is None:
        return NotApplicableNow("no NON-MCX session")
    sc = _bt("session_cycle")
    logger.info("Background: unsubscribing non-MCX tokens")
    await sc._snapshot_unsub_nonmcx()
    sc._mark_unsubscribed(ctx.cycle_date)


# until 02:00 and not a minute later: a later stop would hit the next day's ticker
@mcx_close.task("mcx_ticker_stop", days=EVERY_DAY, catchup=ONCE, at=_after_close("MCX", "MCX"),
                until=_just_inside(next_day(CYCLE.at(lambda: _mt.POST_MIDNIGHT_GUARD))),
                done=_stopped, covered=_quiet, uses=(), limit_s=STOP_LIMIT_S,
                per_process=True, slotless=True)
async def mcx_ticker_stop(ctx: Ctx):
    if _session_close("MCX", "MCX", ctx.cycle_date) is None:
        return NotApplicableNow("no MCX session")
    sc = _bt("session_cycle")
    logger.info("Background: stopping KiteTicker (post-MCX-settlement)")
    sc._snapshot_stop_ticker()
    sc._mark_ticker_stopped(ctx.cycle_date)


# -- broker daily ------------------------------------------------------------------
def _broker_at(d: date) -> datetime:
    from backend.shared.helpers.date_time_utils import mcx_close_time
    return (datetime.combine(d, mcx_close_time(d), tzinfo=CYCLE.tz)
            + timedelta(minutes=_BROKER_AFTER_CLOSE_MIN))


@mcx_close.task("broker_daily", days=EVERY_DAY, catchup=ONCE, at=_broker_at, covered=_quiet,
                uses=(), limit_s=REPORT_LIMIT_S, slotless=True)
async def broker_daily(ctx: Ctx) -> None:
    await _bt("ops_tasks")._broker_issue_daily_once(ctx.cycle_date)


# -- visitor report ----------------------------------------------------------------
_BAD_TIMES: set = set()          # invalid `visitors.report_time_ist` values already logged


def _report_at(d: date) -> datetime:
    """`visitors.report_time_ist` on the date (default: MCX close + 5 min). A 00:xx time
    is the next morning: it reports the day that just closed."""
    from backend.shared.helpers.date_time_utils import mcx_report_clock
    from backend.shared.helpers.settings import get_string, seed_default
    raw = get_string("visitors.report_time_ist", seed_default("visitors.report_time_ist"))
    try:
        hh, mm = mcx_report_clock(raw, d)
    except (ValueError, AttributeError) as e:
        if raw not in _BAD_TIMES:
            _BAD_TIMES.add(raw)
            logger.warning(f"Background: visitor log report_time_ist={raw!r} is invalid ({e}); "
                           "falling back to MCX close + 5 min")
        hh, mm = mcx_report_clock("auto", d)
    day = d + timedelta(days=1) if hh == 0 else d
    return datetime.combine(day, dtime(hh, mm), tzinfo=CYCLE.tz)


@mcx_close.task("visitor_log", days=EVERY_DAY, catchup=ONCE, at=_report_at, covered=_quiet,
                uses=USES_VISITOR_LOG, limit_s=REPORT_LIMIT_S, slotless=True)
async def visitor_log(ctx: Ctx) -> None:
    await _bt("ops_tasks")._visitor_log_once(ctx.cycle_date)
