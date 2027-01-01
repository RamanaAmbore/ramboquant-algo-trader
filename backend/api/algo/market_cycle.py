"""The market cycle engine: the one `reconcile(now)` pass, the decision per task, one
claimed attempt, restart handling and the 30 s heartbeat, over the declared registry and
the durable `market_cycle_runs` table.

Exactly one process runs it (one uvicorn worker per environment, the old process is gone
before the new one starts), so there are no leases: at start every `running` row is an
interrupted attempt. Nothing about a run is kept in memory except the handles of the
asyncio tasks this process started."""
from __future__ import annotations

import asyncio
import importlib
import time
import weakref
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from backend.api.algo import market_cycle_log as mlog
from backend.api.algo.market_cycle_store import HARD_TERMINAL, DbStore, Row, reset_values
from backend.api.algo.market_cycle_types import (
    CLOSED, EVERY_DAY, MAX_INTERRUPTIONS, OPEN, UNKNOWN, Ctx, Cycle, FinalFailure,
    NotApplicableNow, Task, set_zone)
from backend.shared.helpers.ramboq_logger import get_logger
from backend.shared.helpers.settings_country import storage_key
from backend.shared.helpers.settings_live import keys_of, subscribe, wait_or_change

logger = get_logger(__name__)

HEARTBEAT_S = 30
MAX_CONCURRENT = 3
START_SPACING_S = 5.0
PROBE_TIMEOUT_S = 20
UNKNOWN_ALERT_AFTER = timedelta(minutes=10)
_UNKNOWN_REASONS = ("unknown_marker", "calendar")
_WRITE_TRIES = 3
_HELD = ("failed", "missed", "blocked")
_SETTLED = HARD_TERMINAL + ("skipped", "not_applicable", "blocked")
RUN = "run"


@dataclass
class Verdict:
    status: str                       # target status, RUN, or "keep"
    values: dict = field(default_factory=dict)


def clock() -> datetime:
    """The engine's one clock (aware; each cycle converts to its own zone)."""
    return datetime.now(timezone.utc)


def _is_prod() -> bool:
    from backend.shared.helpers.utils import is_prod_branch
    return is_prod_branch()


def _to(status: str, **values: Any) -> Verdict:
    return Verdict(status, {"status": status, "wait_reason": None, "blocked_by": None,
                            "detail": None, **values})


def _wait(reason: str, **values: Any) -> Verdict:
    return _to("waiting", wait_reason=reason, **values)


# -- windows -------------------------------------------------------------------
def trigger_of(cycle: Cycle, task: Task, row: Any) -> datetime:
    """Frozen at the first start; recomputed while the task never started."""
    if row.first_started_at is not None and row.trigger_at is not None:
        return row.trigger_at
    return (task.at or cycle.stages[task.stage].at)(row.cycle_date)


def window_of(cycle: Cycle, task: Task, row: Any) -> datetime:
    return (task.until or cycle.stages[task.stage].until)(row.cycle_date)


def late_cap(cycle: Cycle, task: Task, row: Any) -> datetime:
    """A late start ends with the cycle date (bodies write by calendar date). A window
    whose hours are unknown counts as the end of that date."""
    end = cycle.end_of_day(0)(row.cycle_date)
    try:
        return max(window_of(cycle, task, row), end)
    except LookupError:
        return end


def _may_start_late(cycle: Cycle, task: Task, row: Any, now: datetime) -> bool:
    """A late `catchup` only: a first start, or an attempt granted back by a restart."""
    return (task.catchup.late and (row.resume_at is not None or row.attempts == 0)
            and now < late_cap(cycle, task, row))


# -- the decision ----------------------------------------------------------------
async def day_verdict(cycle: Cycle, days: str, d) -> str:
    if days == EVERY_DAY:
        return OPEN
    found = [await cycle.calendar.market_day(d, x) for x in cycle.day_rules[days]]
    return OPEN if OPEN in found else UNKNOWN if UNKNOWN in found else CLOSED


async def probe_done(task: Task, row: Any) -> "bool | None":
    """True / False; None when the evidence is unreadable (that blocks the run)."""
    if task.done is None:
        return False
    try:
        return bool(await asyncio.wait_for(task.done(row.cycle_date), PROBE_TIMEOUT_S))
    except Exception:
        return None


def _past_window(cycle: Cycle, task: Task, row: Any, now: datetime) -> Verdict:
    """The window closed: missed (never started), failed (attempts used), or for a gate
    that never opened, not_applicable. Soft-terminal rows stay as they are."""
    if row.status in ("not_applicable", "skipped", "blocked"):
        return Verdict("keep")
    if row.cycle_date < now.date() and row.last_started_at is None:
        return _to("not_applicable", detail="an earlier date, window closed, never started")
    if task.catchup.late and now >= late_cap(cycle, task, row):
        # its body writes by calendar date: record it quietly, no alert
        return _to("not_applicable", detail="past the end of the cycle date")
    if row.wait_reason == "gate":
        return _to("not_applicable", detail=f"{row.wait_reason} closed until the window ended")
    if row.last_started_at is None:
        return _to("missed", detail="window closed, never started")
    return _to("failed", detail=row.last_error or "window closed with attempts used")


def boot_grant(cycle: Cycle, task: Task, row: Any, now: datetime) -> "dict | None":
    """A `boot` catchup: an unfinished row (failed included) gets one new attempt."""
    if (not task.catchup.boot or row.last_started_at is None
            or now >= late_cap(cycle, task, row)
            or (row.interruptions or 0) >= MAX_INTERRUPTIONS
            or row.status not in ("waiting", "failed", "not_applicable")):
        return None
    return {"status": "waiting", "wait_reason": "retry", "resume_at": now, "next_attempt_at": now,
            "attempts": min(row.attempts, task.catchup.max_attempts - 1), "updated_at": now}


def _parents(task: Task, rows: dict, row: Any) -> Optional[Verdict]:
    d = row.cycle_date
    states = [(n, rows.get((d, n))) for n in task.needs]
    for name, p in states:
        if p is not None and p.status in _HELD:
            root = p.blocked_by if p.status == "blocked" and p.blocked_by else name
            return _to("blocked", blocked_by=root)
    for name, p in states:
        if p is not None and p.status == "not_applicable":
            return _to("not_applicable", detail=f"need {name} not applicable")
    for name, p in states:
        if p is None or p.status not in ("done", "skipped"):
            return _wait("need", detail=f"waiting for {name}")
    for name in task.after:
        p = rows.get((d, name))
        if p is None or p.status not in _SETTLED:
            return _wait("after", detail=f"waiting for {name} to settle")
    return None


async def _environment(cycle: Cycle, task: Task, row: Any) -> Optional[Verdict]:
    today = await day_verdict(cycle, task.days, row.cycle_date)
    if today == UNKNOWN:
        return _wait("calendar")
    if today == CLOSED:
        return _to("skipped", detail="closed day")
    if task.prod_only and not _is_prod():
        return _to("skipped", detail="prod only")
    return None


async def _runnable(task: Task, ctx: Ctx, row: Any) -> Verdict:
    """Gate, retry time and attempts (the last checks before capacity and claim)."""
    held = row.status == "not_applicable"
    due_at_boot = held and ctx.boot      # a restart re-tries a not-applicable row once
    if not due_at_boot and row.next_attempt_at is not None and row.next_attempt_at > ctx.now:
        return Verdict("keep") if held else _wait("retry")
    if task.gate is not None and not await asyncio.wait_for(task.gate(ctx), PROBE_TIMEOUT_S):
        return _wait("gate")
    if row.attempts >= task.catchup.max_attempts:
        return _to("failed", detail=row.last_error or "attempts used")
    return Verdict(RUN)


async def _after_environment(cycle: Cycle, task: Task, ctx: Ctx, row: Any, rows: dict,
                             window: datetime) -> Verdict:
    done = await probe_done(task, row)
    if done:
        return _to("done", last_success_at=row.last_success_at or ctx.now, next_attempt_at=None,
                   detail=None if row.attempts else "marker already set")
    late = ctx.now > window and not _may_start_late(cycle, task, row, ctx.now)
    if done is None:
        return _past_window(cycle, task, row, ctx.now) if late else _wait("unknown_marker")
    parents = _parents(task, rows, row)
    if parents is not None and parents.status == "blocked":
        return parents
    if late:
        return _past_window(cycle, task, row, ctx.now)
    return parents or await _runnable(task, ctx, row)


async def evaluate(cycle: Cycle, task: Task, row: Any, rows: dict, ctx: Ctx) -> Verdict:
    """From the persisted row, the clock, the calendar and the done probe to a target
    state or "claim and run". Writes nothing."""
    try:
        trigger = trigger_of(cycle, task, row)
        window = window_of(cycle, task, row)
    except LookupError:
        return _wait("calendar")
    ctx.trigger_at = trigger
    times = {"trigger_at": trigger, "window_end_at": window}
    if ctx.now < trigger:
        return _to("pending", **times)
    verdict = await _environment(cycle, task, row)
    if verdict is None:
        verdict = await _after_environment(cycle, task, ctx, row, rows, window)
    if verdict.status != "keep":
        verdict.values = {**times, **verdict.values}
    return verdict


# -- one attempt -----------------------------------------------------------------
def failure_values(cycle: Cycle, task: Task, row: Any, now, error: str, *,
                   retry_allowed: bool = True) -> dict:
    """`waiting(retry)` while attempts and the window allow it, else `failed`."""
    nxt = now + timedelta(seconds=task.catchup.interval_s)
    try:
        end = window_of(cycle, task, row)
    except LookupError:
        end = None
    again = (retry_allowed and row.attempts < task.catchup.max_attempts
             and (end is None or nxt < end))
    return {"status": "waiting" if again else "failed",
            "wait_reason": "retry" if again else None, "last_error": error, "detail": None,
            "last_finished_at": now, "updated_at": now, "next_attempt_at": nxt if again else None}


def interrupted_values(cycle: Cycle, task: Task, row: Any, now, error: str) -> dict:
    """Cut by a shutdown / restart. A retrying task waits, due now, with the attempt
    given back; after MAX_INTERRUPTIONS it fails."""
    count = (row.interruptions or 0) + 1
    if task.catchup.on_interrupt != "retry" or count >= MAX_INTERRUPTIONS:
        if task.catchup.on_interrupt == "retry":
            error = f"{error} ({count} interruptions)"
        return {**failure_values(cycle, task, row, now, error, retry_allowed=False),
                "interruptions": count}
    return {"status": "waiting", "wait_reason": "retry", "last_error": error, "detail": None,
            "attempts": max(row.attempts - 1, 0), "interruptions": count, "resume_at": now,
            "next_attempt_at": now, "last_finished_at": now, "updated_at": now}


async def _write_final(store: Any, row: Any, values: dict) -> None:
    """The closing UPDATE of a running row. If it never lands, the next pass finds a
    finished handle over a `running` row and treats it as interrupted."""
    for n in range(_WRITE_TRIES):
        try:
            if await store.update(row.cycle_date, row.task, values, expect_status="running"):
                mlog.log_transition(replace(row, **values), "running")
            return
        except Exception as e:
            logger.error("[MARKET-CYCLE] could not record the end of %s: %s", row.task, e)
            await asyncio.sleep(2 ** n)


def _alert_overrun(cycle: Cycle, task: Task, row: Any, elapsed: float) -> None:
    """A declared time limit cut the attempt: say so now, not only once the attempts are used.
    Not repeated while the previous attempt ended the same way (`row.last_error`), nor for
    a body's own TimeoutError raised well inside the limit."""
    if (task.limit_s is None or elapsed < task.limit_s * 0.9
            or (row.last_error or "").startswith("timeout")):
        return
    mlog.alert(row, detail=f"running too long: cut after {task.limit_s}s",
               blocks=cycle.dependants(task.key), max_attempts=task.catchup.max_attempts,
               event="market_cycle_task_overrun", what="running too long")


async def execute(cycle: Cycle, store: Any, task: Task, row: Any, ctx: Ctx) -> None:
    started = time.monotonic()

    def end_time():
        return ctx.now + timedelta(seconds=time.monotonic() - started)

    def timing() -> dict:
        return {"last_duration_ms": int((time.monotonic() - started) * 1000)}

    result, error, final = None, None, False
    limit = task.limit_s or task.catchup.timeout_s
    try:
        result = await asyncio.wait_for(task.run(ctx), limit)
    except asyncio.CancelledError:
        values = interrupted_values(cycle, task, row, end_time(), "interrupted by shutdown")
        await _write_final(store, row, {**values, **timing()})
        raise
    except asyncio.TimeoutError:
        error = f"timeout after {limit}s"
        _alert_overrun(cycle, task, row, time.monotonic() - started)
    except FinalFailure as e:
        error, final = str(e), True
    except Exception as e:
        error = f"{type(e).__name__}: {e}"
    now = end_time()
    if error is None and isinstance(result, NotApplicableNow):
        values = {"status": "not_applicable", "wait_reason": None, "detail": result.reason,
                  "attempts": row.attempts - 1, "last_finished_at": now, "updated_at": now,
                  "next_attempt_at": now + timedelta(seconds=task.catchup.interval_s)}
    elif error is None and (task.done is None or await probe_done(task, row) is True):
        values = {"status": "done", "wait_reason": None, "detail": None, "last_error": None,
                  "last_finished_at": now, "last_success_at": now, "updated_at": now,
                  "next_attempt_at": None}
    else:
        values = failure_values(cycle, task, row, now,
                                error or "run finished but the done marker is not set",
                                retry_allowed=not final)
    await _write_final(store, row, {**values, **timing()})


# -- the engine ------------------------------------------------------------------
_LIVE_ENGINES: "weakref.WeakSet" = weakref.WeakSet()


def _settings_changed(keys: set) -> None:
    """Saved here or picked up by the periodic reload (`settings_live.notify`)."""
    for eng in list(_LIVE_ENGINES):
        eng.note_changed(keys)


subscribe(("",), _settings_changed)


class Engine:
    """One registry over one store: the only owner of the tasks it declares."""

    def __init__(self, cycle: Cycle, store: Any, *, spacing_s: float = START_SPACING_S) -> None:
        self.cycle, self.store, self.spacing_s = cycle, store, spacing_s
        set_zone(cycle.code, cycle.tz)        # log and alert lines of this code
        self.handles: dict = {}               # (cycle_date, key) -> asyncio task started here
        self._lock = asyncio.Lock()
        self._healed = False
        self._boot_pending = False
        self._granted: set = set()            # one restart grant per row per process
        self._changed: set = set()            # tasks to treat as after a restart (settings)
        _LIVE_ENGINES.add(self)
        self.last_pass_at: "datetime | None" = None
        self._started_in_pass = 0
        self._manual: "asyncio.Task | None" = None   # the pass asked for by an operator

    def _live(self) -> set:
        return {k for k, t in self.handles.items() if not t.done()}

    def note_changed(self, keys: set) -> None:
        """Remember the tasks that use one of `keys` (stored under this cycle's country);
        the next pass treats them, and no other, as after a restart. Saves coalesce."""
        self._changed |= {t.key for t in self.cycle.tasks.values()
                          if any(storage_key(u, self.cycle.code) in keys for u in t.uses)}

    async def reconcile(self, now: "datetime | None" = None, *, boot: bool = False) -> list:
        """One pass over yesterday's and today's cycle dates. Never awaits a body."""
        async with self._lock:
            now = (now or clock()).astimezone(self.cycle.tz)
            changed, self._changed = self._changed, set()    # later saves: next pass
            try:
                boot = boot or self._boot_pending
                started = await self._pass(now, boot, changed)
                self._boot_pending = False
                self.last_pass_at = clock().astimezone(self.cycle.tz)
                return started
            except asyncio.CancelledError:
                raise
            except Exception:
                self._changed |= changed
                logger.exception("[MARKET-CYCLE] reconcile pass failed")
                return []

    def request_pass(self) -> "str | None":
        """One ordinary pass on an operator's request, in its own task so that a dropped
        request never cuts a claim. None when started, else why not: `starting` (the start
        pass has not succeeded, so this one would skip the startup wait or be a boot pass)
        or `busy`. Synchronous: two requests cannot both get through."""
        from backend.shared.helpers.tasks import spawn_retained
        if not self._healed or self._boot_pending:
            return "starting"
        if self._lock.locked() or (self._manual and not self._manual.done()):
            return "busy"
        self._manual = spawn_retained(self.reconcile(), name="market-cycle-reconcile-now")
        return None

    async def _pass(self, now: datetime, boot: bool, changed: set) -> list:
        current = self.cycle.cycle_date(now)
        dates = sorted({current - timedelta(days=1), current, now.date()})
        await self.cycle.calendar.refresh_schedule()
        order = self.cycle.ordered()
        for d in dates:
            await self.store.ensure(d, [(t.key, t.stage) for t in order if self._opens(t, d, now)])
        ended = {k for k, t in self.handles.items() if t.done()}   # before the load
        rows = await self.store.load(dates)
        await self._reap(rows, ended, now, boot)
        for key in ended:
            del self.handles[key]
        if boot:                              # the start pass covers every earlier save
            await self._grant_restarts(dates, rows, now)
            changed.clear()
        else:
            self._hold_running(changed, rows)
            await self._grant_changed(rows, now, changed)
        started: list = []
        self._started_in_pass = 0
        # oldest date first, but a deferred stage never takes a slot from another task
        pairs = sorted(((d, t) for d in dates for t in order),
                       key=lambda p: self.cycle.stages[p[1].stage].defer)
        for d, task in pairs:
            row = rows.get((d, task.key))
            if row is None or row.status in HARD_TERMINAL + ("running",):
                continue
            try:
                ctx = Ctx(d, now, boot=boot or task.key in changed,
                          resumed=row.resume_at is not None)
                if await self._consider(task, row, rows, ctx):
                    started.append(task.key)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                logger.error("[MARKET-CYCLE] reconcile of %s failed: %s", task.key, e)
        await self._alerts(dates, now)
        return started

    async def _reap(self, rows: dict, ended: set, now: datetime, boot: bool) -> None:
        """A `running` row nobody is running: on the start pass any row without a handle
        here, later only one whose handle ended without recording its result."""
        for key, row in rows.items():
            task = self.cycle.tasks.get(row.task)
            if (task is None or row.status != "running" or key in self._live()
                    or not (boot or key in ended)):
                continue
            error = f"orphaned: started {row.last_started_at}, never finished"
            if await probe_done(task, row) is True:
                values = {"status": "done", "wait_reason": None, "last_success_at": now,
                          "last_finished_at": now, "updated_at": now}
            else:
                if task.catchup.on_interrupt == "fail":
                    error = f"interrupted, outcome unknown; {error}"
                values = interrupted_values(self.cycle, task, row, now, error)
            if await self.store.update(row.cycle_date, row.task, values, expect_status="running"):
                rows[key] = replace(row, **values)
                mlog.log_transition(rows[key], "running", error)

    def _opens(self, task: Task, d, now: datetime) -> bool:
        """An earlier calendar date gets new rows only while its window is still open
        (no false `missed` for yesterday on a first run)."""
        if d >= now.date():
            return True
        try:
            row = Row(d, task.key, task.stage, cycle_code=self.cycle.code)
            return now <= window_of(self.cycle, task, row)
        except LookupError:
            return False

    def _hold_running(self, changed: set, rows: dict) -> None:
        """A running task is never cut: its change waits until it has ended."""
        busy = {key for _, key in self._live()}
        busy |= {r.task for r in rows.values() if r.status == "running"}
        self._changed |= changed & busy
        changed -= busy

    async def _grant(self, at: tuple, rows: dict, now: datetime, why: str) -> bool:
        """`boot_grant` of one row; False only when the write lost to another change."""
        row = rows[at]
        task = self.cycle.tasks.get(row.task)
        values = task and boot_grant(self.cycle, task, row, now)
        if not values:
            return True
        if not await self.store.update(*at, values, expect_status=row.status):
            return False
        rows[at] = replace(row, **values)
        mlog.log_transition(rows[at], row.status, why)
        return True

    async def _grant_restarts(self, dates: list, rows: dict, now: datetime) -> None:
        for at in list(rows):
            if at in self._granted or at in self._live():
                continue
            await self._grant(at, rows, now, "restart: one new attempt")
            await self._reopen(at, rows, now)
            self._granted.add(at)             # after the write: a failed one is retried

    async def _reopen(self, at: tuple, rows: dict, now: datetime) -> None:
        """A `per_process` task done by the old process is run again by this one, in the
        current cycle date and inside its window only."""
        row = rows[at]
        task = self.cycle.tasks.get(row.task)
        if (task is None or not task.per_process or row.status != "done"
                or row.cycle_date != self.cycle.cycle_date(now)
                or now > window_of(self.cycle, task, row)
                or await probe_done(task, row) is not False):
            return
        # as an operator reset: the new run is alerted and retried on its own record
        values = {**reset_values(now), "detail": None}
        if await self.store.update(*at, values, expect_status="done"):
            rows[at] = replace(row, **values)
            mlog.log_transition(rows[at], "done", "restart: this process has not done it yet")

    def _slots_used(self) -> int:
        return sum(1 for _, key in self._live()
                   if not getattr(self.cycle.tasks.get(key), "slotless", False))

    async def _grant_changed(self, rows: dict, now: datetime, changed: set) -> None:
        """As a restart, for the changed tasks only, and again on every later save."""
        for at in [k for k in rows if k[1] in changed]:
            if not await self._grant(at, rows, now, "settings changed: one new attempt"):
                self._changed.add(at[1])

    async def _record(self, row: Any, rows: dict, values: dict, now: datetime) -> None:
        """Persist a non-claim transition, conditional on the status the pass read."""
        if not any(getattr(row, k) != v for k, v in values.items()):
            return
        moved = (row.status, row.wait_reason) != (values.get("status", row.status),
                                                  values.get("wait_reason", row.wait_reason))
        if moved:
            values = {**values, "updated_at": now}
            if row.wait_reason in _UNKNOWN_REASONS:
                values["alerted_at"] = None
        if await self.store.update(row.cycle_date, row.task, values, expect_status=row.status):
            new = replace(row, **values)
            rows[(row.cycle_date, row.task)] = new
            if moved:
                mlog.log_transition(new, row.status)

    async def _consider(self, task: Task, row: Any, rows: dict, ctx: Ctx) -> bool:
        verdict = await evaluate(self.cycle, task, row, rows, ctx)
        if verdict.status == "keep":
            return False
        if verdict.status != RUN:
            await self._record(row, rows, verdict.values, ctx.now)
            return False
        times = {k: verdict.values[k] for k in ("trigger_at", "window_end_at")}
        if not task.slotless and self._slots_used() >= MAX_CONCURRENT:
            await self._record(row, rows, {"status": "waiting", "wait_reason": "capacity",
                                           **times}, ctx.now)
            return False
        return await self._start(task, row, rows, ctx, times)

    async def _start(self, task: Task, row: Any, rows: dict, ctx: Ctx, times: dict) -> bool:
        from backend.api.priority_levels import activity_level
        from backend.brokers.priority import at_level
        from backend.shared.helpers.tasks import spawn_retained
        if self._started_in_pass and self.spacing_s:
            await asyncio.sleep(self.spacing_s)
        attempts = await self.store.claim(
            row.cycle_date, task.key, max_attempts=task.catchup.max_attempts,
            seen_attempts=row.attempts, trigger_at=times["trigger_at"], now=ctx.now)
        if attempts is None:
            return False
        self._started_in_pass += 1
        claimed = replace(row, status="running", attempts=attempts, wait_reason=None,
                          last_started_at=ctx.now, **times)
        rows[(row.cycle_date, task.key)] = claimed
        mlog.log_transition(claimed, row.status, "started")
        ctx.attempt = attempts
        ctx.first_run = row.last_started_at is None
        with at_level(activity_level(task.key)):  # the task keeps it
            self.handles[(row.cycle_date, task.key)] = spawn_retained(
                execute(self.cycle, self.store, task, claimed, ctx),
                name=f"market-cycle-{task.key}")
        return True

    async def _alerts(self, dates: list, now: datetime) -> None:
        """One CRITICAL per root: failed / missed rows, and an unknown marker or
        calendar held for 10 minutes. A failure the task's `covered` hook reports as
        alerted elsewhere is only stamped. Emit first, stamp second."""
        rows = await self.store.load(dates)
        for row in rows.values():
            task = self.cycle.tasks.get(row.task)
            if task is None or row.alerted_at is not None:
                continue
            stuck = (row.status == "waiting" and row.wait_reason in _UNKNOWN_REASONS
                     and row.updated_at is not None and now - row.updated_at >= UNKNOWN_ALERT_AFTER)
            if row.status not in ("failed", "missed") and not stuck:
                continue
            covered = False if stuck else await self._covered(task, row, rows, now)
            if covered is None:
                continue
            if covered:
                mlog.log_transition(row, row.status, "alerted by the task's own alert")
            else:
                self._alert(task, row, stuck)
            await self.store.update(row.cycle_date, row.task, {"alerted_at": now},
                                    expect_status=row.status)

    async def _covered(self, task: Task, row: Any, rows: dict, now: datetime) -> "bool | None":
        if task.covered is None:
            return False
        try:
            return await asyncio.wait_for(task.covered(row, rows, now), PROBE_TIMEOUT_S)
        except Exception as e:
            logger.error("[MARKET-CYCLE] alert cover check of %s failed: %s", task.key, e)
            return False

    def _alert(self, task: Task, row: Any, stuck: bool) -> None:
        detail = row.wait_reason if stuck else (row.last_error or row.detail or row.status)
        mlog.alert(row, detail=detail, blocks=self.cycle.dependants(row.task),
                   max_attempts=task.catchup.max_attempts)

    async def self_heal(self, now: "datetime | None" = None) -> list:
        """The start pass, once per process (a supervisor restart of the heartbeat is a
        plain reconcile). Grants no bypass of attempts, windows or terminal state."""
        if not self._healed:                  # stays pending until a start pass succeeds
            self._healed = self._boot_pending = True
        started = await self.reconcile(now)
        logger.info("[MARKET-CYCLE] self-heal started: %s", started or "nothing to run")
        return started

    async def heartbeat(self, interval_s: float = HEARTBEAT_S) -> None:
        while True:
            # a saved setting a gate, calendar or body reads is picked up at once (#147);
            # done markers and attempt limits still decide what may run
            await wait_or_change(interval_s, *keys_of("bg-market-cycle"))
            await self.reconcile()

    async def cancel_all(self) -> None:
        live = [t for t in (self._manual, *self.handles.values()) if t and not t.done()]
        for t in live:
            t.cancel()
        await asyncio.gather(*live, return_exceptions=True)


_ENGINES: dict = {}                       # ISO-2 code -> the process engine


def engine(code: str = "IN") -> Engine:
    """The process engine of one declared cycle, over its own DB store."""
    if code not in _ENGINES:
        from backend.api.algo.market_cycle_stages import CYCLES, TASK_MODULES
        cycle = CYCLES[code]
        for name in TASK_MODULES:
            importlib.import_module(f"backend.api.algo.{name}")
        cycle.finalize()
        _ENGINES[code] = Engine(cycle, DbStore(code=code))
    return _ENGINES[code]


def heartbeat_ages() -> dict:
    """code -> seconds since that cycle's last successful pass, None before the first
    (health surface); never raises."""
    from backend.api.algo.market_cycle_stages import CYCLES
    ages: dict = {}
    for code in CYCLES:
        try:
            last = engine(code).last_pass_at
            ages[code] = None if last is None else round(
                (datetime.now(timezone.utc) - last.astimezone(timezone.utc)).total_seconds(), 1)
        except Exception:
            ages[code] = None
    return ages


def heartbeat_age() -> "float | None":
    """The oldest cycle's age; None while any cycle reports no pass."""
    ages = list(heartbeat_ages().values())
    return None if not ages or None in ages else max(ages)
