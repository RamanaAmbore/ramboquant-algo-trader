"""Market cycle: the ordered calendar of one IST session day (docs/features/market-cycle.md).

A **bucket** is a named time trigger (read from the exchange-schedule SSOT, never a
literal) with a day condition (`every_day` | `market_day`). An **activity** is one
unit of work assigned to one bucket: `needs` (activities that must be done first),
`done(day)` (reads an EXISTING marker, no new state) and `run(ctx)`.

**Reconcile** is the single pass: for the current session day, every bucket whose
trigger has passed runs each activity that is not done, in dependency order, each as
its own single-flight task (reconcile never blocks). **Self-heal** is one reconcile
at server start; the **heartbeat** is the 30 s tick that calls reconcile. A new
activity is one `register(Activity(...))`; nothing else schedules work.

A failed need blocks only its dependants. A failed or missed activity logs one
CRITICAL (standard alert tags) per IST day per activity.
"""
from __future__ import annotations

import asyncio
import inspect
from dataclasses import dataclass
from datetime import date, datetime, time as dtime
from typing import Any, Awaitable, Callable, Optional

from backend.shared.helpers import market_times as _mt
from backend.shared.helpers.date_time_utils import timestamp_indian
from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger(__name__)

PENDING, WAITING, RUNNING, DONE, FAILED, SKIPPED, MISSED = (
    "pending", "waiting", "running", "done", "failed", "skipped", "missed")
_SETTLED = (DONE, FAILED, MISSED, SKIPPED)
HEARTBEAT_S = 30


@dataclass(eq=False)
class Bucket:
    """A named time trigger, declared once. It owns its activities:
    `@bucket.activity("key", needs=[...], done=...)` on the function that is the
    activity's `run(ctx)` registers it (and the bucket) in the market cycle."""
    key: str
    trigger: Callable[[date], dtime]
    day_condition: str = "every_day"          # every_day | market_day
    window_end: Optional[Callable[[date], dtime]] = None

    def activity(self, key: str, *, done: Callable[[date], Any], needs=(), after=(),
                 prod_only: bool = False, gate=None, retry_s: Optional[int] = None,
                 retry_until=None, late_ok: bool = True):
        def deco(run: Callable[["Ctx"], Awaitable[Any]]):
            if MARKET_CYCLE.get(self.key) is not self:
                register_bucket(self)
            register(Activity(key, self.key, run, done, tuple(needs), tuple(after),
                              prod_only, gate, retry_s, retry_until, late_ok))
            return run
        return deco


@dataclass
class Ctx:
    """What `run` / `gate` / `done` see: the session day, the clock, and whether this
    pass is the start-up self-heal (a restart is treated as the server having been
    down for the window, so retry limits do not apply to it)."""
    day: date
    now: datetime
    self_heal: bool = False


@dataclass(frozen=True)
class Activity:
    key: str
    bucket: str
    run: Callable[[Ctx], Awaitable[Any]]
    done: Callable[[date], Any]               # sync or async; reads an existing marker
    needs: tuple = ()                         # must be DONE (a failed need blocks dependants)
    after: tuple = ()                         # must be settled (done/failed/missed/skipped)
    prod_only: bool = False
    gate: Optional[Callable[[Ctx], Any]] = None   # extra "may run now" test (sync or async)
    retry_s: Optional[int] = None             # None: a failed run is terminal
    retry_until: Optional[Callable[[date], dtime]] = None  # required with retry_s
    late_ok: bool = True                      # False: never run after the bucket's window_end


@dataclass
class _State:
    day: date
    state: str = PENDING
    attempts: int = 0
    last_attempt: Optional[datetime] = None
    cause: str = ""


MARKET_CYCLE: dict = {}      # bucket key -> Bucket
ACTIVITIES: dict = {}        # activity key -> Activity (registration order)
_STATES: dict = {}           # activity key -> _State (this process, current day)
_TASKS: dict = {}            # activity key -> asyncio.Task (single flight)
_ALERTED: set = set()        # (day, key, state) already alerted this process


def register_bucket(bucket: Bucket) -> Bucket:
    if bucket.day_condition not in ("every_day", "market_day"):
        raise ValueError(f"bucket {bucket.key}: unknown day_condition {bucket.day_condition!r}")
    MARKET_CYCLE[bucket.key] = bucket
    return bucket


def _dependency_cycle(key: str, act_needs: tuple) -> bool:
    """True when `key` (about to be registered with `act_needs`) closes a cycle."""
    seen, stack = set(), list(act_needs)
    while stack:
        k = stack.pop()
        if k == key:
            return True
        if k in seen:
            continue
        seen.add(k)
        a = ACTIVITIES.get(k)
        if a is not None:
            stack.extend(a.needs + a.after)
    return False


def register(activity: Activity) -> Activity:
    """Add one activity to its bucket. Rejects duplicates, dependency cycles and a
    retry policy without a deadline."""
    if activity.key in ACTIVITIES:
        raise ValueError(f"activity {activity.key!r} already registered")
    if (activity.retry_s is None) != (activity.retry_until is None):
        raise ValueError(f"activity {activity.key!r}: retry_s and retry_until go together")
    if _dependency_cycle(activity.key, activity.needs + activity.after):
        raise ValueError(f"activity {activity.key!r}: dependency cycle")
    ACTIVITIES[activity.key] = activity
    return activity


def unregister(key: str) -> None:
    ACTIVITIES.pop(key, None)
    _STATES.pop(key, None)


def ordered() -> list:
    """Activities in dependency order (needs/after first), stable by registration."""
    out: list = []
    seen: set = set()

    def visit(k: str) -> None:
        if k in seen or k not in ACTIVITIES:
            return
        seen.add(k)
        a = ACTIVITIES[k]
        for d in a.needs + a.after:
            visit(d)
        out.append(a)

    for k in list(ACTIVITIES):
        visit(k)
    return out


def state_of(key: str, day: "date | None" = None) -> str:
    st = _STATES.get(key)
    return st.state if st and (day is None or st.day == day) else PENDING


def _is_prod() -> bool:
    from backend.shared.helpers.utils import is_prod_branch
    return is_prod_branch()


async def _market_day(day: date) -> bool:
    """Calendar-only market-day check (weekday + NSE holidays + operator extra days);
    the single day condition behind every `market_day` bucket."""
    from backend.shared.helpers.date_time_utils import is_trading_day
    try:
        from backend.brokers.broker_apis import fetch_holidays
        holidays = fetch_holidays("NSE")
    except Exception:
        holidays = set()
    return is_trading_day(day, holidays)


async def _maybe_await(v: Any) -> Any:
    return await v if inspect.isawaitable(v) else v


async def _is_done(act: Activity, day: date) -> bool:
    try:
        return bool(await _maybe_await(act.done(day)))
    except Exception as e:
        logger.warning("[MARKET-CYCLE] done(%s) unreadable (treated as not done): %s", act.key, e)
        return False


def _alert(day: date, act: Activity, state: str, detail: str) -> None:
    """One CRITICAL per IST day per activity and state, carrying the alert tags.
    Line: bucket, the bucket's trigger time that day (IST HH:MM), activity, state, detail."""
    mark = (day, act.key, state)
    if mark in _ALERTED:
        return
    _ALERTED.add(mark)
    bucket_time = _mt.hhmm(MARKET_CYCLE[act.bucket].trigger(day))
    msg = (f"bucket={act.bucket} trigger={bucket_time} activity={act.key} "
           f"state={state} detail={detail}")
    logger.critical(
        "[MARKET-CYCLE] %s", msg,
        extra={
            "tags": ["alert", "market_cycle"],
            "alert_event": "market_cycle_activity_failed",
            "title": f"Market cycle: {act.key} {state}",
            "body": msg,
            "source_type": "process",
            "source_name": "Market cycle",
            "action_required": True,
            "bucket": act.bucket, "bucket_time": bucket_time, "activity": act.key,
            "state": state, "detail": detail, "cause": detail,
        },
    )


def _terminal(act: Activity, st: _State, now: datetime) -> bool:
    """A failed activity is terminal when it has no retry policy or its deadline passed."""
    if act.retry_s is None:
        return True
    return now.time() >= act.retry_until(st.day)


async def _execute(act: Activity, ctx: Ctx, st: _State) -> None:
    st.state, st.last_attempt, st.cause = RUNNING, ctx.now, ""
    st.attempts += 1
    try:
        await act.run(ctx)
    except asyncio.CancelledError:
        st.state = PENDING
        raise
    except Exception as e:
        st.cause = f"{type(e).__name__}: {e}"
        logger.error("[MARKET-CYCLE] %s run raised: %s", act.key, st.cause)
    finally:
        _TASKS.pop(act.key, None)
    if await _is_done(act, ctx.day):
        st.state = DONE
        return
    st.state = FAILED
    st.cause = st.cause or "run finished but the done marker is not set"
    if _terminal(act, st, ctx.now):
        _alert(ctx.day, act, FAILED, st.cause)


async def _may_run(act: Activity, ctx: Ctx, st: _State) -> "str | None":
    """None = run now; otherwise the state to record instead (and why in st.cause)."""
    for need in act.needs:
        ns = state_of(need, ctx.day)
        if ns != DONE:
            st.cause = f"need {need} is {ns}"
            if ns in (FAILED, MISSED):
                _alert(ctx.day, act, WAITING, st.cause)
            return WAITING
    for dep in act.after:
        ds = _STATES.get(dep)
        if ds is None or ds.day != ctx.day or ds.state not in _SETTLED:
            st.cause = f"waiting for {dep} to settle"
            return WAITING
    if act.gate is not None and not await _maybe_await(act.gate(ctx)):
        st.cause = "gate closed"
        return WAITING
    return None


async def _due(act: Activity, ctx: Ctx, st: _State, bucket: Bucket) -> bool:
    """True when the activity is due and not done; records pending/skipped/done."""
    if ctx.now < datetime.combine(ctx.day, bucket.trigger(ctx.day), tzinfo=ctx.now.tzinfo):
        st.state = PENDING
        return False
    if bucket.day_condition == "market_day" and not await _market_day(ctx.day):
        st.state = SKIPPED
        return False
    if act.prod_only and not _is_prod():
        st.state = SKIPPED
        return False
    if await _is_done(act, ctx.day):
        st.state = DONE
        return False
    return st.state != MISSED


def _retry_ok(act: Activity, ctx: Ctx, st: _State) -> bool:
    """A previously attempted activity re-runs only inside its retry policy."""
    if not st.attempts or ctx.self_heal:
        return True
    if _terminal(act, st, ctx.now):
        if st.state == FAILED:
            _alert(ctx.day, act, FAILED, st.cause)
        return False
    return (ctx.now - st.last_attempt).total_seconds() >= act.retry_s


def _past_window(act: Activity, ctx: Ctx, st: _State, bucket: Bucket) -> bool:
    return (not act.late_ok and bucket.window_end is not None and not st.attempts
            and ctx.now.time() > bucket.window_end(ctx.day))


async def _consider(act: Activity, ctx: Ctx) -> "asyncio.Task | None":
    st = _STATES.get(act.key)
    if st is None or st.day != ctx.day:
        st = _STATES[act.key] = _State(day=ctx.day)
    if st.state == RUNNING:
        return None
    bucket = MARKET_CYCLE[act.bucket]
    if not await _due(act, ctx, st, bucket) or not _retry_ok(act, ctx, st):
        return None
    if _past_window(act, ctx, st, bucket):
        st.state, st.cause = MISSED, "past the bucket window and never ran"
        _alert(ctx.day, act, MISSED, st.cause)
        return None
    blocked = await _may_run(act, ctx, st)
    if blocked is not None:
        st.state = blocked
        return None
    from backend.shared.helpers.tasks import spawn_retained
    st.state = RUNNING
    task = spawn_retained(_execute(act, ctx, st), name=f"market-cycle-{act.key}")
    _TASKS[act.key] = task
    return task


async def reconcile(now: "datetime | None" = None, *, self_heal: bool = False) -> list:
    """One pass over the market cycle for the session day of `now`. Starts each due,
    not-done activity (dependency order, own task, single flight) and returns the keys
    started. Safe to call any number of times; never blocks on an activity."""
    now = now or timestamp_indian()
    ctx = Ctx(day=now.date(), now=now, self_heal=self_heal)
    started = []
    for act in ordered():
        if act.bucket not in MARKET_CYCLE or act.key in _TASKS:
            continue
        try:
            if await _consider(act, ctx) is not None:
                started.append(act.key)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.error("[MARKET-CYCLE] reconcile of %s failed: %s", act.key, e)
    return started


async def self_heal(now: "datetime | None" = None) -> list:
    """Reconcile once at server start (same function as the live tick)."""
    started = await reconcile(now, self_heal=True)
    logger.info("[MARKET-CYCLE] self-heal started: %s", started or "nothing to run")
    return started


async def heartbeat(interval_s: float = HEARTBEAT_S) -> None:
    """The 30 s tick that calls reconcile. Supervised by background.py."""
    while True:
        try:
            await reconcile()
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("[MARKET-CYCLE] heartbeat reconcile crashed")
        await asyncio.sleep(interval_s)


async def cancel_all() -> None:
    for t in list(_TASKS.values()):
        t.cancel()
