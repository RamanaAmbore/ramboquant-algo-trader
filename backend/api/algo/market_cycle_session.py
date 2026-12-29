"""Session-open tasks (#134): `ticker_connect`, the sparkline warms and the daily instrument
dumps. Bodies are the existing functions of `background_tasks`; when and on which days they
run is what their own loops did.

All are `slotless`: each had its own loop, so none waits for a run slot and none holds one.

`ticker_connect` is `every_day` on purpose: the ticker's own calendar verdict (in the body)
decides, and it connects when the calendar is unreadable. The connection lives in the
process, so a restart inside the window connects again (`per_process`)."""
from __future__ import annotations

from datetime import date, datetime, timedelta

from backend.api.algo.market_cycle_stages import CYCLE, all_open, maint
from backend.api.algo.market_cycle_types import (
    CONNECT, EVERY_DAY, ONCE, Ctx, NotApplicableNow, next_day, offset)
from backend.shared.helpers import market_times as _mt
from backend.shared.helpers.ramboq_logger import get_logger
from backend.shared.helpers.settings_registry import USES_SPARKLINE_WARM, USES_TICKER_CONNECT

logger = get_logger(__name__)

TICKER_LIMIT_S = 120              # calendar reads only; the connect itself does not await
SPARKLINE_LIMIT_S = 1800          # a few hundred historical-data calls
_WARM_WINDOW_MIN = 10             # a warm is at its boundary or not at all

_FAILED = "failed (see the logged error)"


def _bt(module: str):
    import importlib
    return importlib.import_module(f"backend.api.background_tasks.{module}")


def _cut_or_never_started(row) -> bool:
    """Quiet, as the loops were: never started (the server was down), or cut by a restart."""
    return row.last_started_at is None or (row.last_error or "").startswith(
        ("interrupted", "orphaned"))


async def _quiet(row, rows, now) -> bool:
    return _cut_or_never_started(row)


# -- ticker ------------------------------------------------------------------------
def _ticker_until(d: date) -> datetime:
    """Just inside the connect window: it is half open, `[SESSION_RESET, window end)`."""
    end = datetime.combine(d, _bt("session_cycle")._ticker_window_end(d), tzinfo=CYCLE.tz)
    return end - timedelta(seconds=1)


async def _ticker_connected(d: date) -> bool:
    """This process has connected (or restarted) the ticker for the day."""
    return _bt("session_cycle")._ticker_restart_done_global == d


@all_open.task("ticker_connect", days=EVERY_DAY, catchup=CONNECT, done=_ticker_connected,
               until=_ticker_until, covered=_quiet, uses=USES_TICKER_CONNECT,
               limit_s=TICKER_LIMIT_S,
               per_process=True, slotless=True)
async def ticker_connect(ctx: Ctx):
    """One connect per day and process; a closed day is asked again every 5 minutes, so a
    special session added during the day is picked up."""
    sc = _bt("session_cycle")
    if not await sc._ticker_calendar_decide_and_act(
            ctx.cycle_date, sc._snapshot_restart_ticker, label="market cycle ticker_connect"):
        return NotApplicableNow("market calendar closed today")


# -- sparklines --------------------------------------------------------------------
def _gate_open(gate: str):
    """Today's open of the gate, as `_get_segments()` answers it; the session reset when
    the gate has no session."""
    def resolve(d: date) -> datetime:
        opens = [s["hours_start"] for s in _bt("market_status")._get_segments()
                 if s["name"] == gate]
        return datetime.combine(d, opens[0] if opens else _mt.SESSION_RESET, tzinfo=CYCLE.tz)
    return resolve


async def _warm(label: str) -> None:
    from backend.shared.helpers.utils import is_engine_idle
    if is_engine_idle():
        logger.info(f"sparkline warm: skipped {label} — engine idle (dev)")
        return
    await _bt("warm_tasks")._sparkline_warm_once(label)


def _sparkline(key: str, stage, at, **overrides):
    return stage.task(key, days=EVERY_DAY, catchup=ONCE, at=at,
                      until=offset(at, lambda: _WARM_WINDOW_MIN), covered=_quiet,
                      uses=USES_SPARKLINE_WARM, limit_s=SPARKLINE_LIMIT_S, slotless=True, **overrides)


def _gate_warm(key: str, gate: str) -> None:
    @_sparkline(key, all_open, _gate_open(gate))
    async def sparkline_warm(ctx: Ctx) -> None:
        # a gate with no session today has no open to warm at (the other one has)
        if any(s["name"] == gate for s in _bt("market_status")._get_segments()):
            await _warm(f"{gate}-open")


_gate_warm("sparkline_warm_nonmcx", "NON-MCX")
_gate_warm("sparkline_warm_mcx", "MCX")


# 00:30 after the cycle date, so the pre-market and weekend reads hit a warm cache
@_sparkline("sparkline_warm_night", maint,
            next_day(CYCLE.at(lambda: _mt.SPARKLINE_NIGHT_WARM)))
async def sparkline_warm_night(ctx: Ctx) -> None:
    await _warm("daily-midnight")


# -- instrument dumps --------------------------------------------------------------
# No `limit_s`: a cut cancels the await, not the download thread, and a second dump beside
# it is the double-NFO memory peak. One attempt a day, as the loops had.
_CHAIN_AFTER_MIN = 2
_RESET = CYCLE.at(lambda: _mt.SESSION_RESET)


async def _full_hydrated(ctx: Ctx) -> bool:
    """The start-up load is over: the daily dump never runs beside it."""
    return "full" in _bt("data_refresh")._HYDRATED


async def _chain_hydrated(ctx: Ctx) -> bool:
    return {"full", "chain"} <= _bt("data_refresh")._HYDRATED


async def _quiet_dump(row, rows, now) -> bool:
    """A failed warm has logged its own error."""
    return _cut_or_never_started(row) or _FAILED in (row.last_error or "")


async def _daily_dump(ctx: Ctx, kind: str, warm: str) -> None:
    dr = _bt("data_refresh")
    installed = dr._INSTALLED_AT.get(kind)
    # a start after today's trigger has just loaded it (`data_refresh` hydration)
    if installed is not None and installed >= ctx.trigger_at:
        return
    if not await getattr(dr, warm)():
        raise RuntimeError(f"{kind} instruments warm {_FAILED}")


def _dump(key: str, at, gate):
    return all_open.task(key, days=EVERY_DAY, catchup=ONCE, at=at, gate=gate,
                         covered=_quiet_dump, uses=(), slotless=True)


@_dump("instruments", _RESET, _full_hydrated)
async def instruments(ctx: Ctx) -> None:
    await _daily_dump(ctx, "full", "_warm_instruments")


# no `after`: it has its own broker fallback when the full dump is not there
@_dump("chain_instruments", offset(_RESET, lambda: _CHAIN_AFTER_MIN), _chain_hydrated)
async def chain_instruments(ctx: Ctx) -> None:
    await _daily_dump(ctx, "chain", "_warm_chain_instruments")
