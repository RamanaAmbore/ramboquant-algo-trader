"""Close jobs, part b (#135): the close-time book snapshot (`nonmcx_snapshot`,
`mcx_snapshot`), `nav_interim`, `movers_snapshot`, `strategy_snapshot`, `nav_final`,
`close_summary`, `snapshot_health` and `devolve_backfill`. Bodies are the existing
functions; when and on which days they run is what their own loops did.

Packaging only: the lifecycle `<exch>:close` / `close_settled` handlers stay the other
`daily_book` writers (market-cycle-framework.md section T).

All are `slotless` (each had its own loop or handler), prod and dev, and raise no engine
alert (`covered`; a cut by the time limit is still alerted)."""
from __future__ import annotations

from datetime import date, datetime, timedelta

from backend.api.algo.market_cycle_stages import (
    CDS_OPEN, CYCLE, MCX_OPEN, NSE_OPEN, cds_close, mcx_close, nse_close)
from backend.api.algo.market_cycle_types import (
    EVERY_DAY, ONCE, POLL, SEND, Ctx, FinalFailure, next_day, offset)
from backend.shared.helpers import market_times as _mt
from backend.shared.helpers.ramboq_logger import get_logger
from backend.shared.helpers.settings_registry import (
    USES_CLOSE_SUMMARY, USES_DEVOLVE_BACKFILL, USES_SETTLED_OFFSET)

logger = get_logger(__name__)

SNAPSHOT_LIMIT_S = 900           # one broker fetch per account
NAV_LIMIT_S = 900
SUMMARY_LIMIT_S = 600            # the broker fetches inside have their own 45 s limits
REPORT_LIMIT_S = 600
_LOOKBACK = timedelta(minutes=1)
_DISPATCH_WAIT = timedelta(minutes=10)

# process state the bodies kept in their loop's `state` dict
_STATE: dict = {}
_IN_FLIGHT: dict = {}


async def _shielded(key: str, body) -> None:
    """Run `body()` so a time-limit cut never splits it (a send from its marker, an
    account's rows from its orphan pruning); a retry joins the run still going."""
    import asyncio
    from backend.shared.helpers.tasks import spawn_retained
    task = _IN_FLIGHT.get(key)
    if task is None or task.done():
        task = _IN_FLIGHT[key] = spawn_retained(body(), name=f"market-cycle-{key}-body")
    await asyncio.shield(task)


async def _latched(body, latch: str, ok: str) -> None:
    """A body that latches `_STATE[latch]` before its work: `ok` records that it came back
    latched, and a cut drops the latch so the retry runs it again."""
    try:
        await body(_STATE)
    except BaseException:
        _STATE.pop(latch, None)
        raise
    _STATE[ok] = _STATE.get(latch)


def _bt(module: str):
    import importlib
    return importlib.import_module(f"backend.api.background_tasks.{module}")


async def _quiet(row, rows, now) -> bool:
    return True


def _just_inside(end):
    """A window ends just before `end`."""
    return lambda d: end(d) - timedelta(seconds=1)


def _today() -> date:
    from backend.shared.helpers.date_time_utils import timestamp_indian
    return timestamp_indian().date()


def _not_idle() -> bool:
    from backend.shared.helpers.utils import is_engine_idle
    return not is_engine_idle()


# -- the close-time book snapshot -----------------------------------------------------
def _snapshot_rows(gate: str, d: date) -> list:
    """The gate's sessions of the date that the probe would fire for."""
    from backend.api.helpers import exchange_clock as ec
    return [r for r in ec._effective_gate_rows_for_date(gate, d)
            if r.open_time is not None and r.session_name != "settlement"]


def _first_snapshot(gate: str, exchange: str, d: date) -> datetime:
    """The earliest snapshot time of the date; the usual close + 15 min when the gate has
    no session, so the trigger always resolves (the gate then holds the task back)."""
    from backend.api.helpers import exchange_clock as ec
    found = [ec._anchor_snapshot_datetime(d, r) for r in _snapshot_rows(gate, d)]
    found = [t for t in found if t is not None]
    if found:
        return min(found).astimezone(CYCLE.tz)
    return CYCLE.close_of(exchange, regular=True)(d) + timedelta(minutes=15)


def _declare_snapshot(key: str, gate: str, exchange: str, stage) -> None:
    async def has_session(ctx: Ctx) -> bool:
        return bool(_snapshot_rows(gate, ctx.cycle_date))

    async def stored(d: date) -> bool:
        """Set by this process, or restored from `daily_book` at start-up."""
        return _bt("session_cycle")._snapshot_fired_today.get(gate) == d

    # the probe matches a snapshot time +-1 minute, on the minute
    def start(d: date) -> datetime:
        return _first_snapshot(gate, exchange, d) - timedelta(minutes=1)

    def end(d: date) -> datetime:
        return _first_snapshot(gate, exchange, d) + timedelta(minutes=2, seconds=-1)

    @stage.task(key, days=EVERY_DAY, catchup=POLL, at=start, until=end, gate=has_session,
                done=stored, covered=_quiet, uses=(), limit_s=SNAPSHOT_LIMIT_S, slotless=True)
    async def snapshot(ctx: Ctx) -> None:
        await _shielded(key, lambda: _bt("session_cycle")._snapshot_probe_nse_mcx(gate))


_declare_snapshot("nonmcx_snapshot", "NON-MCX", "NSE", nse_close)
_declare_snapshot("mcx_snapshot", "MCX", "MCX", mcx_close)


# -- what ran beside the lifecycle's close write --------------------------------------
async def _dispatched(exchange: str, event_type: str, since: datetime) -> bool:
    """The lifecycle records an event after its handlers ran."""
    from sqlalchemy import select
    from backend.api.database import async_session
    from backend.api.models import MarketLifecycleEvent as E
    try:
        async with async_session() as s:
            found = await s.execute(select(E.id).where(
                E.exchange == exchange, E.event_type == event_type,
                E.fired_at >= since).limit(1))
            return found.first() is not None
    except Exception as e:  # noqa: BLE001 - the wait is bounded either way
        logger.warning(f"market_cycle: {exchange}:{event_type} lookup failed: {e}")
        return False


def _after_dispatch(exchange: str, event_type: str, *, settles: bool = False):
    """Runs after the lifecycle's book write of the event. Without a recorded event it runs
    10 minutes after this process first looked, not after the trigger: after a restart the
    lifecycle replays the close later. `settles`: plus the settled offset, which a replay
    waits after its own close."""
    async def gate(ctx: Ctx) -> bool:
        first = _STATE.setdefault(("seen", exchange, event_type, ctx.cycle_date), ctx.now)
        wait = _DISPATCH_WAIT + timedelta(minutes=_settled_offset() if settles else 0)
        return (await _dispatched(exchange, event_type, ctx.trigger_at - _LOOKBACK)
                or ctx.now >= first + wait)
    return gate


async def _final_book_stored(ctx: Ctx) -> bool:
    """A late run (restart) after the session's settled rows would overwrite a figure with
    what the broker shows now (GAP-01)."""
    from backend.api.algo.market_lifecycle import _settled_offset_minutes
    from backend.api.algo.snapshot_replay_guard import settled_gates
    if ctx.now < ctx.trigger_at + timedelta(minutes=_settled_offset_minutes()):
        return False
    return "NON-MCX" in await settled_gates(ctx.cycle_date)


def _lifecycle():
    from backend.api.algo import market_lifecycle_handlers
    return market_lifecycle_handlers


_END_OF_DAY = _just_inside(CYCLE.end_of_day(0))


@nse_close.task("nav_interim", days=NSE_OPEN, catchup=ONCE, until=_END_OF_DAY,
                gate=_after_dispatch("nse", "close"), covered=_quiet,
                uses=(), limit_s=NAV_LIMIT_S, slotless=True)
async def nav_interim(ctx: Ctx) -> None:
    if await _final_book_stored(ctx):
        logger.info("market_cycle nav_interim skipped: settled EOD rows exist")
        return
    await _lifecycle()._snapshot_nav("nse", "close")


@nse_close.task("movers_snapshot", days=NSE_OPEN, catchup=ONCE, until=_END_OF_DAY,
                covered=_quiet, uses=(), limit_s=REPORT_LIMIT_S, slotless=True)
async def movers_snapshot(ctx: Ctx) -> None:
    if await _final_book_stored(ctx):
        logger.info("market_cycle movers_snapshot skipped: settled EOD rows exist")
        return
    await _lifecycle()._snapshot_movers("nse", "close")


def _settled_offset() -> int:
    from backend.api.algo.market_lifecycle import _settled_offset_minutes
    return _settled_offset_minutes()


def _declare_health(key: str, exchange: str, stage, days: str) -> None:
    @stage.task(key, days=days, catchup=ONCE, at=offset(stage.at, _settled_offset),
                gate=_after_dispatch(exchange, "close_settled", settles=True),
                covered=_quiet,
                uses=USES_SETTLED_OFFSET, limit_s=REPORT_LIMIT_S, slotless=True)
    async def health(ctx: Ctx) -> None:
        from backend.api.algo.snapshot_health import check_close_snapshot
        await check_close_snapshot(exchange)


_declare_health("snapshot_health_nse", "nse", nse_close, NSE_OPEN)
_declare_health("snapshot_health_cds", "cds", cds_close, CDS_OPEN)
_declare_health("snapshot_health_mcx", "mcx", mcx_close, MCX_OPEN)


# -- strategy snapshot ----------------------------------------------------------------
async def _strategy_gate(ctx: Ctx) -> bool:
    return _not_idle() and _bt("post_market").is_trading_day_today(ctx.cycle_date)


async def _strategy_written(d: date) -> bool:
    return _STATE.get("strategy_ok") == d


@nse_close.task("strategy_snapshot", days=EVERY_DAY, catchup=POLL,
                at=CYCLE.at(lambda: _mt.nse_snapshot_time()), until=_END_OF_DAY,
                gate=_strategy_gate, done=_strategy_written, covered=_quiet,
                uses=(), limit_s=REPORT_LIMIT_S, slotless=True)
async def strategy_snapshot(ctx: Ctx) -> None:
    await _latched(_bt("post_market")._run_strategy_snapshot_once, "strategy_done", "strategy_ok")


# -- final NAV ------------------------------------------------------------------------
def _nav_at(d: date) -> datetime:
    """MCX settle moment of the session (may be after midnight), else NON-MCX's, else 16:00."""
    from backend.api.algo import nav_schedule as ns
    today = _today()
    target = ns.target_datetime(d, ns.rows_for_session("MCX", d, today),
                                ns.rows_for_session("NON-MCX", d, today))
    return target.replace(tzinfo=CYCLE.tz)


async def _nav_written(d: date) -> bool:
    from backend.api.helpers.post_market_markers import NAV_KEY, marker_is
    return marker_is(NAV_KEY, d) or _STATE.get("nav_ok") == d


async def _engine_busy(ctx: Ctx) -> bool:
    return _not_idle()


# until the 08:00 session rollover, after which the run would write the next session
@mcx_close.task("nav_final", days=EVERY_DAY, catchup=POLL, at=_nav_at,
                until=_just_inside(next_day(CYCLE.at(lambda: _mt.SESSION_RESET))),
                gate=_engine_busy, done=_nav_written, covered=_quiet,
                uses=(), limit_s=NAV_LIMIT_S, slotless=True)
async def nav_final(ctx: Ctx) -> None:
    await _latched(_bt("post_market")._run_nav_compute_once, "nav_done", "nav_ok")


# -- close summary --------------------------------------------------------------------
def _summary_window(d: date) -> "tuple[datetime, datetime]":
    """(trigger, deadline) of the MCX close summary, as `_run_close_once` computes it."""
    from backend.api.helpers.post_market_markers import close_window
    from backend.shared.helpers.date_time_utils import mcx_close_time
    from backend.shared.helpers.settings import get_int
    from backend.shared.helpers.utils import config
    ends = [s["hours_end"] for s in _bt("post_market")._get_segments() if s["name"] == "MCX"]
    minutes = get_int("performance.close_summary_offset_min",
                      config.get("close_summary_offset_minutes", 15))
    return close_window(datetime(d.year, d.month, d.day, tzinfo=CYCLE.tz),
                        ends[0] if ends else mcx_close_time(d), minutes)


async def _summary_due(ctx: Ctx) -> bool:
    """Capability on, engine busy and MCX traded (a failed calendar read sends anyway)."""
    from backend.api.algo.grammar_tokens.action_send_market_status import (
        _market_status_for_segment)
    from backend.shared.helpers.utils import is_enabled
    if not (is_enabled("market_summary") and _not_idle()):
        return False
    try:
        return bool((await _market_status_for_segment("commodity", ctx.trigger_at)).get("open"))
    except Exception:
        return True


async def _summary_sent(d: date) -> bool:
    from backend.api.helpers.post_market_markers import CLOSE_KEY, marker_is
    return marker_is(CLOSE_KEY, d)


@mcx_close.task("close_summary", days=EVERY_DAY, catchup=SEND,
                at=lambda d: _summary_window(d)[0],
                until=_just_inside(lambda d: _summary_window(d)[1]),
                gate=_summary_due, done=_summary_sent, covered=_quiet,
                uses=USES_CLOSE_SUMMARY, limit_s=SUMMARY_LIMIT_S, slotless=True)
async def close_summary(ctx: Ctx) -> None:
    await _shielded("close_summary", lambda: _bt("post_market")._run_close_once(_STATE))
    if await _summary_sent(ctx.cycle_date):
        return
    latch = _STATE.get("close_seg_state", {}).get("MCX", {}).get("last_close")
    if latch == ctx.cycle_date:        # latched before the send (GAP-19)
        raise FinalFailure("close summary was latched but not marked sent")


# -- expiry devolvement ---------------------------------------------------------------
def _mcx_close_row(d: date):
    from backend.api.helpers import exchange_clock as ec
    rows = ec._effective_gate_rows_for_date("MCX", d)
    return rows[0].close_time if rows else None


def _devolve_at(d: date) -> datetime:
    from backend.api.algo.expiry_cycle_offsets import offset_minutes
    close = _mcx_close_row(d) or CYCLE.close_of("MCX", regular=True)(d).time()
    return (datetime.combine(d, close, tzinfo=CYCLE.tz)
            + timedelta(minutes=offset_minutes("expiry.devolve_backfill_after_close_min")))


async def _mcx_traded(ctx: Ctx) -> bool:
    return _mcx_close_row(ctx.cycle_date) is not None


async def _devolve_ran(d: date) -> bool:
    return await _bt("session_cycle")._edb_marker_date() == d


@mcx_close.task("devolve_backfill", days=EVERY_DAY, catchup=ONCE, at=_devolve_at,
                until=_just_inside(next_day(CYCLE.at(lambda: _mt.POST_MIDNIGHT_GUARD))),
                gate=_mcx_traded, done=_devolve_ran, covered=_quiet,
                uses=USES_DEVOLVE_BACKFILL, limit_s=SNAPSHOT_LIMIT_S, slotless=True)
async def devolve_backfill(ctx: Ctx) -> None:
    from backend.shared.helpers.date_time_utils import timestamp_indian
    now = timestamp_indian()
    await _bt("session_cycle")._ds_tick_expiry_devolve_backfill(now, now.date(), [None])
