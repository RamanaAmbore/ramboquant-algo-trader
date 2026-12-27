"""Market cycle runtime (docs/features/market-cycle-framework.md B to D): the one
`reconcile(now)` pass, self-heal and the 30 s heartbeat over the declared registry and
the durable `market_cycle_runs` table.

Declaration lives in `market_cycle_types` / `market_cycle_buckets`, the per-activity
decision in `market_cycle_eval`, execution and orphan reaping in `market_cycle_exec`,
the single log line in `market_cycle_log`. Nothing about a run is kept in memory except
the handles of the tasks this process started."""
from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import datetime, timedelta
from typing import Any, Optional

from backend.api.algo import market_cycle_calendar as cal
from backend.api.algo import market_cycle_eval as ev
from backend.api.algo import market_cycle_exec as ex
from backend.api.algo import market_cycle_log as mlog
from backend.api.algo.market_cycle_store import HARD_TERMINAL, DbStore, Row
from backend.api.algo.market_cycle_types import Ctx, Cycle, current_cycle_date
from backend.shared.helpers.date_time_utils import timestamp_indian
from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger(__name__)

HEARTBEAT_S = 30
MAX_CONCURRENT = 3
START_SPACING_S = 5.0
UNKNOWN_ALERT_AFTER = timedelta(minutes=10)
_UNKNOWN_REASONS = ("unknown_marker", "calendar")


class Engine:
    """One registry over one store. `modes` maps bucket -> (mode, since_date | None);
    a bucket that is absent runs; `off` is ignored; `shadow` only records."""

    def __init__(self, cycle: Cycle, store: Any, *, spacing_s: float = START_SPACING_S) -> None:
        self.cycle, self.store, self.spacing_s = cycle, store, spacing_s
        self.modes: dict = {}
        self.tasks: dict = {}                 # (cycle_date, key) -> task started here
        self._lock = asyncio.Lock()
        self._healed = False
        self._boot_pending = False
        self._granted: set = set()            # one restart grant per row per process
        self.last_pass_at: "datetime | None" = None
        self._started_in_pass = 0

    def _wanted(self, bucket: str, cycle_date) -> bool:
        mode, since = self.modes.get(bucket, ("on", None))
        return mode != "off" and (since is None or cycle_date >= since)

    def _live(self) -> set:
        return {k for k, t in self.tasks.items() if not t.done()}

    async def reconcile(self, now: "datetime | None" = None, *, boot: bool = False) -> list:
        """One pass over yesterday's and today's cycle dates. Never awaits a body."""
        async with self._lock:
            now = now or timestamp_indian()
            try:
                boot = boot or self._boot_pending
                started = await self._pass(now, boot)
                self._boot_pending, self.last_pass_at = False, timestamp_indian()
                return started
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("[MARKET-CYCLE] reconcile pass failed")
                return []

    async def _pass(self, now: datetime, boot: bool) -> list:
        current = current_cycle_date(now)
        dates = sorted({current - timedelta(days=1), current, now.date()})
        await cal.refresh_schedule()
        order = self.cycle.ordered()
        for d in dates:
            await self.store.ensure(d, [(a.key, a.bucket) for a in order
                                        if self._wanted(a.bucket, d) and self._opens(a, d, now)])
        self.tasks = {k: t for k, t in self.tasks.items() if not t.done()}
        await self.store.renew(list(self._live()), ex.OWNER)
        rows = await self.store.load(dates)
        await ex.reap_orphans(self.cycle, self.store, rows, self._live(),
                              Ctx(dates[-1], now, boot=boot))
        if boot:
            await self._grant_restarts(dates, rows, now)
        started: list = []
        self._started_in_pass = 0
        for d in dates:
            for act in order:
                row = rows.get((d, act.key))
                if (row is None or not self._wanted(act.bucket, d)
                        or row.status in HARD_TERMINAL + ("running",)):
                    continue
                try:
                    ctx = Ctx(d, now, boot=boot, resumed=row.resume_at is not None)
                    if await self._consider(act, row, rows, ctx):
                        started.append(act.key)
                except asyncio.CancelledError:
                    raise
                except Exception as e:
                    logger.error("[MARKET-CYCLE] reconcile of %s failed: %s", act.key, e)
        await self._alerts(dates, now)
        return started

    def _opens(self, act, d, now: datetime) -> bool:
        """An earlier calendar date gets new rows only while its window is still open
        (no false `missed` for yesterday on a first run)."""
        if d >= now.date():
            return True
        try:
            return now <= ev.window_of(act, self.cycle.buckets[act.bucket], Row(d, act.key, act.bucket))
        except LookupError:
            return False

    async def _grant_restarts(self, dates: list, rows: dict, now: datetime) -> None:
        for (d, key), row in list(rows.items()):
            act = self.cycle.activities.get(key)
            if (act is None or (d, key) in self._granted or (d, key) in self._live()
                    or not self._wanted(act.bucket, d)):
                continue
            values = ev.boot_grant(act, row, now)
            done = values and await self.store.update(d, key, values, expect_status=row.status)
            self._granted.add((d, key))       # after the write: a failed one is retried
            if done:
                rows[(d, key)] = replace(row, **values)
                mlog.log_transition(rows[(d, key)], row.status, "restart: one new attempt")

    async def _record(self, row: Any, rows: dict, values: dict, now: datetime) -> None:
        """Persist a non-claim transition, conditional on the status the pass read."""
        changed = any(getattr(row, k) != v for k, v in values.items())
        if not changed:
            return
        moved = (row.status, row.wait_reason) != (values.get("status", row.status),
                                                  values.get("wait_reason", row.wait_reason))
        if moved:
            values = {**values, "updated_at": now}
            if row.wait_reason in _UNKNOWN_REASONS:
                values["alerted_at"] = None
        if await self.store.update(row.cycle_date, row.activity, values, expect_status=row.status):
            new = replace(row, **values)
            rows[(row.cycle_date, row.activity)] = new
            if moved:
                mlog.log_transition(new, row.status)

    def _has_capacity(self, act) -> bool:
        live = self._live()
        if len(live) >= MAX_CONCURRENT:
            return False
        return act.resource is None or all(
            self.cycle.activities[k].resource != act.resource for _, k in live)

    async def _consider(self, act, row, rows: dict, ctx: Ctx) -> bool:
        verdict = await ev.evaluate(self.cycle, act, row, rows, ctx)
        if verdict.status == "keep":
            return False
        if verdict.status != ev.RUN:
            await self._record(row, rows, verdict.values, ctx.now)
            return False
        times = {k: verdict.values[k] for k in ("trigger_at", "window_end_at")}
        if self.modes.get(act.bucket, ("on",))[0] == "shadow":
            await self._record(row, rows, {"status": "waiting", "wait_reason": "gate",
                                           "detail": "shadow: would start", **times}, ctx.now)
            return False
        if not self._has_capacity(act):
            await self._record(row, rows, {"status": "waiting", "wait_reason": "capacity",
                                           **times}, ctx.now)
            return False
        return await self._start(act, row, rows, ctx, times)

    async def _start(self, act, row, rows: dict, ctx: Ctx, times: dict) -> bool:
        from backend.shared.helpers.tasks import spawn_retained
        if self._started_in_pass and self.spacing_s:
            await asyncio.sleep(self.spacing_s)
        attempts = await self.store.claim(
            row.cycle_date, act.key, owner=ex.OWNER, max_attempts=act.retry.max_attempts,
            seen_attempts=row.attempts, trigger_at=times["trigger_at"], now=ctx.now)
        if attempts is None:
            return False
        self._started_in_pass += 1
        claimed = replace(row, status="running", attempts=attempts, lease_owner=ex.OWNER,
                          wait_reason=None, last_started_at=ctx.now, **times)
        rows[(row.cycle_date, act.key)] = claimed
        mlog.log_transition(claimed, row.status, "started")
        ctx.attempt = attempts
        ctx.first_run = row.last_started_at is None
        self.tasks[(row.cycle_date, act.key)] = spawn_retained(
            ex.execute(self.cycle, self.store, act, claimed, ctx),
            name=f"market-cycle-{act.key}")
        return True

    async def _alerts(self, dates: list, now: datetime) -> None:
        """One CRITICAL per root: failed / missed rows, and an unknown marker or
        calendar held for 10 minutes. Emit first, stamp second."""
        for row in (await self.store.load(dates)).values():
            act = self.cycle.activities.get(row.activity)
            if act is None or row.alerted_at is not None or not self._wanted(row.bucket, row.cycle_date):
                continue
            if self.modes.get(row.bucket, ("on",))[0] == "shadow":
                continue
            stuck = (row.status == "waiting" and row.wait_reason in _UNKNOWN_REASONS
                     and row.updated_at is not None and now - row.updated_at >= UNKNOWN_ALERT_AFTER)
            if row.status not in ("failed", "missed") and not stuck:
                continue
            detail = row.wait_reason if stuck else (row.last_error or row.detail or row.status)
            mlog.alert(row, detail=detail, blocks=self.cycle.dependants(row.activity),
                       max_attempts=act.retry.max_attempts)
            await self.store.update(row.cycle_date, row.activity, {"alerted_at": now},
                                    expect_status=row.status)

    async def self_heal(self, now: "datetime | None" = None) -> list:
        """The boot pass, once per process (a supervisor restart of the heartbeat is a
        plain reconcile). Grants no bypass of attempts, windows or terminal state."""
        if not self._healed:                  # stays pending until a boot pass succeeds
            self._healed = self._boot_pending = True
        started = await self.reconcile(now)
        logger.info("[MARKET-CYCLE] self-heal started: %s", started or "nothing to run")
        return started

    async def heartbeat(self, interval_s: float = HEARTBEAT_S) -> None:
        while True:
            await asyncio.sleep(interval_s)
            await self.reconcile()

    async def cancel_all(self) -> None:
        live = [t for t in self.tasks.values() if not t.done()]
        for t in live:
            t.cancel()
        await asyncio.gather(*live, return_exceptions=True)


_ENGINE: Optional[Engine] = None


def engine() -> Engine:
    """The process engine over the real registry and the DB store."""
    global _ENGINE
    if _ENGINE is None:
        from backend.api.algo.market_cycle_buckets import CYCLE
        from backend.api.algo import market_cycle_day_start  # noqa: F401  (registers activities)
        CYCLE.finalize()
        _ENGINE = Engine(CYCLE, DbStore())
    return _ENGINE


def heartbeat_age() -> "float | None":
    """Seconds since the last successful reconcile pass (health surface); never raises."""
    try:
        last = engine().last_pass_at
        return None if last is None else round((timestamp_indian() - last).total_seconds(), 1)
    except Exception:
        return None
