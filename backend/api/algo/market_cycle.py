"""Market cycle: the ordered calendar of one IST session day (docs/features/market-cycle.md).

A **bucket** is a named time trigger (read from the exchange-schedule SSOT, never a
literal) with a day condition (`every_day` | `market_day`). An **activity** is one unit
of work assigned to one bucket: `needs` (activities that must be done first),
`done(day)` (reads an EXISTING marker) and `run(ctx)`; declared with
`@bucket.activity("key", done=..., needs=[...])`.

**Reconcile** is the single pass: for the cycle dates of now (today, and yesterday for
activities whose own window is still open after midnight) every bucket whose trigger
has passed runs each activity that is not done, in dependency order, each as its own
single-flight task with a run timeout (reconcile never blocks). **Self-heal** is one
reconcile at server start (staggered, broker-ready gated); the **heartbeat** is the 30 s
tick that calls reconcile.

Rules: times are absolute IST datetimes for a cycle date (a resolver returns a `time`,
taken on that date, or a `datetime`); state is keyed on (cycle_date, activity); a strict
activity (`late_ok=False`, the default) never runs after its window; an unreadable marker
blocks an activity that declares `unknown_blocks` (sends, snapshots); a CRITICAL is raised
once per IST day per activity, only for a terminal failed or missed activity, and the
dependants of a retrying need stay silent ("blocked by <root>").

Persistence of attempts / terminal state across restarts is NOT here yet: it follows the
framework spec (docs/features/market-cycle-framework.md).
"""
from __future__ import annotations

import asyncio
import inspect
import time
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any, Awaitable, Callable, Optional

from backend.shared.helpers import market_times as _mt
from backend.shared.helpers.date_time_utils import INDIAN_TIMEZONE, timestamp_indian
from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger(__name__)

PENDING, WAITING, RUNNING, DONE, FAILED, SKIPPED, MISSED, NOT_APPLICABLE = (
    "pending", "waiting", "running", "done", "failed", "skipped", "missed", "not_applicable")
_SETTLED = (DONE, FAILED, MISSED, SKIPPED, NOT_APPLICABLE)
_DEAD_ENDS = (FAILED, MISSED, SKIPPED, NOT_APPLICABLE)
HEARTBEAT_S = 30
MAX_CONCURRENT = 4          # activities running at once (self-heal must not start all at T+0)
SELF_HEAL_STAGGER_S = 5.0
DEFAULT_TIMEOUT_S = 3600


class _NotApplicable:
    """Returned from `run` when the activity does not apply right now (quota-blocked,
    external publisher active): neither done nor failed, no attempt used, no alert."""
    def __repr__(self) -> str:
        return "NOT_APPLICABLE_NOW"


NOT_APPLICABLE_NOW = _NotApplicable()


@dataclass(eq=False)
class Bucket:
    """A named time trigger, declared once. It owns its activities."""
    key: str
    trigger: Callable[[date], Any]            # cycle_date -> time | datetime (IST)
    day_condition: str = "every_day"          # every_day | market_day
    window_end: Optional[Callable[[date], Any]] = None   # default for its activities

    def activity(self, key: str, *, done: Callable[[date], Any], needs=(), after=(),
                 prod_only: bool = False, gate=None, retry_s: Optional[int] = None,
                 retry_until=None, late_ok: bool = False, window_end=None, starts_at=None,
                 max_attempts: int = 1, timeout_s: Optional[int] = DEFAULT_TIMEOUT_S,
                 unknown_blocks: bool = False, needs_broker: bool = False):
        def deco(run: Callable[["Ctx"], Awaitable[Any]]):
            if MARKET_CYCLE.get(self.key) is not self:
                register_bucket(self)
            register(Activity(key, self.key, run, done, tuple(needs), tuple(after), prod_only,
                              gate, retry_s, retry_until, late_ok, window_end, starts_at,
                              max_attempts, timeout_s, unknown_blocks, needs_broker))
            return run
        return deco


@dataclass
class Ctx:
    """What `run` / `gate` see: the cycle date, the clock, and whether this pass is the
    start-up self-heal."""
    day: date
    now: datetime
    self_heal: bool = False


@dataclass(frozen=True)
class Activity:
    key: str
    bucket: str
    run: Callable[[Ctx], Awaitable[Any]]
    done: Callable[[date], Any]               # sync or async; reads an existing marker
    needs: tuple = ()                         # must be DONE (a dead-end need blocks dependants)
    after: tuple = ()                         # must be settled
    prod_only: bool = False
    gate: Optional[Callable[[Ctx], Any]] = None
    retry_s: Optional[int] = None             # seconds from the END of the previous attempt
    retry_until: Optional[Callable[[date], Any]] = None   # required with retry_s
    late_ok: bool = False                     # False: never run after its window
    window_end: Optional[Callable[[date], Any]] = None    # per activity (bucket's is the default)
    starts_at: Optional[Callable[[date], Any]] = None     # later than the bucket trigger
    max_attempts: int = 1
    timeout_s: Optional[int] = DEFAULT_TIMEOUT_S
    unknown_blocks: bool = False              # an unreadable done marker means "do not run"
    needs_broker: bool = False                # waits for the broker-ready hook


@dataclass
class _State:
    day: date
    state: str = PENDING
    attempts: int = 0
    last_end: Optional[datetime] = None
    cause: str = ""
    terminal: bool = False


MARKET_CYCLE: dict = {}      # bucket key -> Bucket
ACTIVITIES: dict = {}        # activity key -> Activity (registration order)
_STATES: dict = {}           # (cycle_date, key) -> _State
_TASKS: dict = {}            # (cycle_date, key) -> asyncio.Task (single flight)
_ALERTED: set = set()        # (day, key, state) already alerted (in memory for now)
_broker_ready: Callable[[], bool] = lambda: True
_healed = False


def set_broker_ready_hook(fn: Callable[[], bool]) -> None:
    global _broker_ready
    _broker_ready = fn


def register_bucket(bucket: Bucket) -> Bucket:
    if bucket.day_condition not in ("every_day", "market_day"):
        raise ValueError(f"bucket {bucket.key}: unknown day_condition {bucket.day_condition!r}")
    MARKET_CYCLE[bucket.key] = bucket
    return bucket


def _dependency_cycle(key: str, act_needs: tuple) -> bool:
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
    """Add one activity. Rejects duplicates, dependency cycles and an inconsistent retry policy."""
    if activity.key in ACTIVITIES:
        raise ValueError(f"activity {activity.key!r} already registered")
    if (activity.retry_s is None) != (activity.retry_until is None):
        raise ValueError(f"activity {activity.key!r}: retry_s and retry_until go together")
    if activity.max_attempts > 1 and activity.retry_s is None:
        raise ValueError(f"activity {activity.key!r}: max_attempts > 1 needs retry_s")
    if _dependency_cycle(activity.key, activity.needs + activity.after):
        raise ValueError(f"activity {activity.key!r}: dependency cycle")
    ACTIVITIES[activity.key] = activity
    return activity


def unregister(key: str) -> None:
    ACTIVITIES.pop(key, None)
    for k in [k for k in _STATES if k[1] == key]:
        _STATES.pop(k, None)


def ordered() -> list:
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
    if day is not None:
        st = _STATES.get((day, key))
        return st.state if st else PENDING
    days = sorted((d for (d, k) in _STATES if k == key), reverse=True)
    return _STATES[(days[0], key)].state if days else PENDING


# -- absolute times ------------------------------------------------------------
def at(day: date, v: Any) -> datetime:
    """Absolute IST datetime of a resolver value for a cycle date (a `time` is taken on
    that date; a `datetime` is already absolute, so a trigger may fall after midnight)."""
    if isinstance(v, datetime):
        return v if v.tzinfo else v.replace(tzinfo=INDIAN_TIMEZONE)
    return datetime.combine(day, v, tzinfo=INDIAN_TIMEZONE)


def _trigger(act: Activity, day: date) -> datetime:
    f = act.starts_at or MARKET_CYCLE[act.bucket].trigger
    return at(day, f(day))


def _window_end(act: Activity, day: date) -> "datetime | None":
    f = act.window_end or MARKET_CYCLE[act.bucket].window_end
    return at(day, f(day)) if f is not None else None


def _retry_deadline(act: Activity, day: date) -> "datetime | None":
    return at(day, act.retry_until(day)) if act.retry_until is not None else None


# -- collaborators -------------------------------------------------------------
def _is_prod() -> bool:
    from backend.shared.helpers.utils import is_prod_branch
    return is_prod_branch()


async def _market_day(day: date) -> bool:
    """The single day condition behind every `market_day` bucket: the calendar-only
    check (weekday + NSE holidays + operator extra days), the function the retired close
    reset used. A holiday-read failure RAISES (logged by reconcile; the activity does not
    run) instead of silently treating the day as open."""
    from backend.shared.helpers.date_time_utils import is_trading_day
    from backend.brokers.broker_apis import fetch_holidays
    return is_trading_day(day, fetch_holidays("NSE"))


async def _maybe_await(v: Any) -> Any:
    return await v if inspect.isawaitable(v) else v


async def _done_state(act: Activity, day: date) -> "bool | None":
    """True/False, or None when the marker is unreadable and the activity declares
    `unknown_blocks` (never run a send/snapshot on a guess)."""
    try:
        return bool(await _maybe_await(act.done(day)))
    except Exception as e:
        logger.warning("[MARKET-CYCLE] done(%s) unreadable: %s", act.key, e)
        return None if act.unknown_blocks else False


async def _alert(day: date, act: Activity, state: str, detail: str) -> None:
    """One CRITICAL per IST day per activity and state, with the alert tags."""
    mark = (day, act.key, state)
    if mark in _ALERTED:
        return
    _ALERTED.add(mark)
    bucket_time = _mt.hhmm(_trigger(act, day).time())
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


# -- execution -----------------------------------------------------------------
def _terminal(act: Activity, st: _State, now: datetime) -> bool:
    """A failed activity is terminal once its attempts are used or its retry deadline passed."""
    if st.attempts >= act.max_attempts:
        return True
    dl = _retry_deadline(act, st.day)
    return dl is None or now >= dl


async def _execute(act: Activity, ctx: Ctx, st: _State) -> None:
    st.state, st.cause = RUNNING, ""
    st.attempts += 1
    result: Any = None
    t0 = time.monotonic()
    try:
        result = await asyncio.wait_for(act.run(ctx), act.timeout_s)
    except asyncio.CancelledError:
        st.state = PENDING
        raise
    except asyncio.TimeoutError:
        st.cause = f"TimeoutError: run exceeded {act.timeout_s}s"
        logger.error("[MARKET-CYCLE] %s %s", act.key, st.cause)
    except Exception as e:
        st.cause = f"{type(e).__name__}: {e}"
        logger.error("[MARKET-CYCLE] %s run raised: %s", act.key, st.cause)
    finally:
        _TASKS.pop((ctx.day, act.key), None)
    st.last_end = ctx.now + timedelta(seconds=time.monotonic() - t0)   # END of this attempt
    if result is NOT_APPLICABLE_NOW:
        st.attempts -= 1
        st.state, st.cause = NOT_APPLICABLE, "not applicable right now"
        return
    if await _done_state(act, ctx.day):
        st.state = DONE
        return
    st.state = FAILED
    st.cause = st.cause or "run finished but the done marker is not set"
    st.terminal = _terminal(act, st, st.last_end)
    if st.terminal:
        await _alert(ctx.day, act, FAILED, st.cause)


def _root_of_block(key: str, day: date) -> str:
    """Follow unmet needs down to the dead-end or retrying root."""
    seen: set = set()
    while key not in seen:
        seen.add(key)
        nxt = next((n for n in ACTIVITIES[key].needs if state_of(n, day) != DONE), None)
        if nxt is None:
            return key
        if state_of(nxt, day) != WAITING:
            return nxt
        key = nxt
    return key


def _settled(key: str, day: date) -> bool:
    """Settled = finished one way or another, or parked behind a need that can no longer
    be met (so it will not move on its own)."""
    st = _STATES.get((day, key))
    if st is None:
        return False
    if st.state in _SETTLED:
        return True
    return st.state == WAITING and any(
        state_of(n, day) in _DEAD_ENDS for n in ACTIVITIES[key].needs)


async def _may_run(act: Activity, ctx: Ctx, st: _State) -> "str | None":
    """None = run now; otherwise the state to record instead."""
    for need in act.needs:
        ns = state_of(need, ctx.day)
        if ns == DONE:
            continue
        if ns == SKIPPED:                       # dev / day-condition skip: dependants skip too
            st.cause = f"need {need} skipped"
            return SKIPPED
        root = _root_of_block(need, ctx.day) if ns == WAITING else need
        st.cause = f"blocked by {root} ({state_of(root, ctx.day)})"
        return WAITING
    for dep in act.after:
        if not _settled(dep, ctx.day):
            st.cause = f"waiting for {dep} to settle"
            return WAITING
    if act.needs_broker and not _broker_ready():
        st.cause = "broker not ready"
        return WAITING
    if len(_TASKS) >= MAX_CONCURRENT:
        st.cause = "concurrency cap"
        return WAITING
    if act.gate is not None and not await _maybe_await(act.gate(ctx)):
        st.cause = "gate closed"
        return WAITING
    return None


async def _due(act: Activity, ctx: Ctx, st: _State, bucket: Bucket) -> bool:
    """True when due and not done; records pending/skipped/done/unknown."""
    if ctx.now < _trigger(act, ctx.day):
        st.state = PENDING
        return False
    if bucket.day_condition == "market_day" and not await _market_day(ctx.day):
        st.state = SKIPPED
        return False
    if act.prod_only and not _is_prod():
        st.state = SKIPPED
        return False
    done = await _done_state(act, ctx.day)
    if done is None:
        st.state, st.cause = WAITING, "done marker unreadable"
        return False
    if done:
        st.state = DONE
        return False
    return st.state != MISSED


def _retry_verdict(act: Activity, ctx: Ctx, st: _State) -> str:
    """'run' | 'wait' (inside the retry spacing) | 'final' (attempts used or deadline passed)."""
    if not st.attempts or ctx.self_heal:
        return "run"
    if st.terminal or st.attempts >= act.max_attempts:
        return "final"
    dl = _retry_deadline(act, st.day)
    if dl is not None and ctx.now >= dl:
        return "final"
    if st.last_end is None or (ctx.now - st.last_end).total_seconds() >= (act.retry_s or 0):
        return "run"
    return "wait"


async def _consider(act: Activity, ctx: Ctx) -> "asyncio.Task | None":
    st = _STATES.get((ctx.day, act.key))
    if st is None:
        st = _STATES[(ctx.day, act.key)] = _State(day=ctx.day)
    if st.state == RUNNING:
        return None
    bucket = MARKET_CYCLE[act.bucket]
    if not await _due(act, ctx, st, bucket):
        return None
    verdict = _retry_verdict(act, ctx, st)
    if verdict != "run":
        if verdict == "final" and st.state == FAILED:
            st.terminal = True            # attempts used or deadline passed: alert the root cause once
            await _alert(ctx.day, act, FAILED, st.cause)
        return None
    we = _window_end(act, ctx.day)
    if not act.late_ok and we is not None and ctx.now > we:
        if not st.attempts:
            st.state, st.cause = MISSED, "past its window and never ran"
            await _alert(ctx.day, act, MISSED, st.cause)
        return None
    blocked = await _may_run(act, ctx, st)
    if blocked is not None:
        st.state = blocked
        return None
    from backend.shared.helpers.tasks import spawn_retained
    st.state = RUNNING
    task = spawn_retained(_execute(act, ctx, st), name=f"market-cycle-{act.key}")
    _TASKS[(ctx.day, act.key)] = task
    return task


def _eligible(act: Activity, day: date, now: datetime) -> bool:
    """Today: every activity. Yesterday: only an activity whose own window is still open
    after midnight (MCX evening, post-midnight work); never a late-ok catch-all."""
    if day == now.date():
        return True
    we = _window_end(act, day)
    return we is not None and now <= we


async def reconcile(now: "datetime | None" = None, *, self_heal: bool = False,
                    stagger_s: float = 0.0) -> list:
    """One pass over the market cycle for the cycle dates of `now` (yesterday, today).
    Starts each due, not-done activity (dependency order, own task, single flight) and
    returns the keys started. Safe to call any number of times; never blocks on an
    activity."""
    now = now or timestamp_indian()
    started = []
    for day in (now.date() - timedelta(days=1), now.date()):
        ctx = Ctx(day=day, now=now, self_heal=self_heal)
        for act in ordered():
            if (act.bucket not in MARKET_CYCLE or (day, act.key) in _TASKS
                    or not _eligible(act, day, now)):
                continue
            try:
                if await _consider(act, ctx) is not None:
                    started.append(act.key)
                    if stagger_s:
                        await asyncio.sleep(stagger_s)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                logger.error("[MARKET-CYCLE] reconcile of %s failed: %s", act.key, e)
    return started


async def self_heal(now: "datetime | None" = None, *,
                    stagger_s: float = SELF_HEAL_STAGGER_S) -> list:
    """Reconcile once at server start (same function as the live tick, staggered). A
    second call in the same process (a supervisor restart of the heartbeat task) is a
    plain reconcile: it never re-enters the start-up pass."""
    global _healed
    if _healed:
        logger.info("[MARKET-CYCLE] self-heal already ran in this process: plain reconcile")
        return await reconcile(now)
    _healed = True
    started = await reconcile(now, self_heal=True, stagger_s=stagger_s)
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
