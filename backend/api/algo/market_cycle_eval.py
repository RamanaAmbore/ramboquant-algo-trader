"""One activity's decision in a reconcile pass (framework C.5.1 to C.5.7): from the
persisted row, the clock, the calendar and the done probe to either a target state or
"claim and run". Writes nothing."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Optional

from backend.api.algo import market_cycle_calendar as cal
from backend.api.algo.market_cycle_store import HARD_TERMINAL
from backend.api.algo.market_cycle_types import (
    MARKET_CLOSED_DAYS, MARKET_OPEN_DAYS, MAX_INTERRUPTIONS, Activity, Bucket, Ctx, Cycle,
    end_of_day)

PROBE_TIMEOUT_S = 20

RUN = "run"
_HELD = ("failed", "missed", "blocked")


@dataclass
class Verdict:
    status: str                       # target status, RUN, or "keep"
    values: dict = field(default_factory=dict)


def _is_prod() -> bool:
    from backend.shared.helpers.utils import is_prod_branch
    return is_prod_branch()


def _engine_idle() -> bool:
    from backend.shared.helpers.utils import is_engine_idle
    return is_engine_idle()


def _to(status: str, **values: Any) -> Verdict:
    return Verdict(status, {"status": status, "wait_reason": None, "blocked_by": None,
                            "detail": None, **values})


def _wait(reason: str, **values: Any) -> Verdict:
    return _to("waiting", wait_reason=reason, **values)


def trigger_of(act: Activity, bucket: Bucket, row: Any) -> datetime:
    """Frozen at the first start; recomputed while the activity never started."""
    if row.first_started_at is not None and row.trigger_at is not None:
        return row.trigger_at
    return (act.starts_at or bucket.trigger)(row.cycle_date)


def window_of(act: Activity, bucket: Bucket, row: Any) -> datetime:
    return (act.window or bucket.window)(row.cycle_date)


def late_cap(act: Activity, row: Any) -> datetime:
    return (act.late_until or end_of_day(1))(row.cycle_date)


async def _day_rule(bucket: Bucket, row: Any) -> Optional[Verdict]:
    if bucket.day_rule not in (MARKET_OPEN_DAYS, MARKET_CLOSED_DAYS):
        return None
    verdicts = [await cal.market_day(row.cycle_date, x) for x in bucket.exchanges]
    combine = any if bucket.match == "any" else all
    want = cal.OPEN if bucket.day_rule == MARKET_OPEN_DAYS else cal.CLOSED
    if combine(v == want for v in verdicts):
        return None
    if cal.UNKNOWN in verdicts:
        return _wait("calendar")
    return _to("skipped", detail="day rule false")


async def probe_done(act: Activity, row: Any) -> "bool | None":
    """True / False; None when unreadable and the activity declares `unknown_blocks`."""
    if act.done is None:
        return False
    try:
        return bool(await asyncio.wait_for(act.done(row.cycle_date), PROBE_TIMEOUT_S))
    except Exception as e:
        return None if act.unknown_blocks else bool(not e)


def _past_window(act: Activity, row: Any, now: datetime) -> Verdict:
    """The window closed: missed (never started), failed (attempts used), or for a gate
    that never opened, not_applicable. Soft-terminal rows stay as they are."""
    if row.status in ("not_applicable", "skipped", "blocked"):
        return Verdict("keep")
    if row.cycle_date < now.date() and row.last_started_at is None:
        return _to("not_applicable", detail="an earlier date, window closed, never started")
    if act.late_until is not None and now >= late_cap(act, row):
        # its body writes by calendar date: record it quietly, no alert
        return _to("not_applicable", detail="past the end of the cycle date")
    if row.wait_reason in ("gate", "idle"):
        return _to("not_applicable", detail=f"{row.wait_reason} closed until the window ended")
    if row.last_started_at is None:
        return _to("missed", detail="window closed, never started")
    return _to("failed", detail=row.last_error or "window closed with attempts used")


def _may_start_late(act: Activity, row: Any, now: datetime) -> bool:
    """A restart grant, or a first start of a `late_ok` activity, both under the cap."""
    if row.resume_at is not None and now < late_cap(act, row):
        return True
    return _late_allowed(act, row, now)


def boot_grant(act: Activity, row: Any, now: datetime) -> "dict | None":
    """`retry_on_boot`: an unfinished row (failed included) gets one new attempt."""
    if (not act.retry_on_boot or row.last_started_at is None or now >= late_cap(act, row)
            or (row.interruptions or 0) >= MAX_INTERRUPTIONS
            or row.status not in ("waiting", "failed", "not_applicable")):
        return None
    return {"status": "waiting", "wait_reason": "retry", "resume_at": now, "next_attempt_at": now,
            "attempts": min(row.attempts, act.retry.max_attempts - 1), "updated_at": now}


def _parents(act: Activity, rows: dict, row: Any) -> Optional[Verdict]:
    d = row.cycle_date
    states = [(n, rows.get((d, n))) for n in act.needs]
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
    for name in act.after:
        p = rows.get((d, name))
        if p is None or p.status not in HARD_TERMINAL + ("skipped", "not_applicable", "blocked"):
            return _wait("after", detail=f"waiting for {name} to settle")
    return None


def _environment(act: Activity, row: Any, ctx: Ctx, window: datetime) -> Optional[Verdict]:
    if act.prod_only and not _is_prod():
        return _to("skipped", detail="prod only")
    if act.idle_gate and _engine_idle():
        if ctx.now > window:
            return _to("not_applicable", detail="engine idle until the window ended")
        return _wait("idle")
    return None


def _on_done(row: Any, ctx: Ctx) -> Verdict:
    detail = "marker already set" if not row.attempts else None
    return _to("done", last_success_at=row.last_success_at or ctx.now, detail=detail,
               next_attempt_at=None)


def _late_allowed(act: Activity, row: Any, now: datetime) -> bool:
    """A late START of a never-run activity only: no new attempt after the window."""
    return act.late_ok and row.attempts == 0 and now < late_cap(act, row)


async def _runnable(act: Activity, ctx: Ctx, row: Any) -> Verdict:
    """Gate, retry time and attempts (the last checks before capacity and claim)."""
    held = row.status == "not_applicable"
    due_at_boot = held and ctx.boot      # a restart re-tries a not-applicable row once
    if not due_at_boot and row.next_attempt_at is not None and row.next_attempt_at > ctx.now:
        return Verdict("keep") if held else _wait("retry")
    if act.gate is not None and not await asyncio.wait_for(act.gate(ctx), PROBE_TIMEOUT_S):
        return _wait("gate")
    if row.attempts >= act.retry.max_attempts:
        return _to("failed", detail=row.last_error or "attempts used")
    return Verdict(RUN)


async def evaluate(cycle: Cycle, act: Activity, row: Any, rows: dict, ctx: Ctx) -> Verdict:
    bucket = cycle.buckets[act.bucket]
    try:
        trigger = trigger_of(act, bucket, row)
        window = window_of(act, bucket, row)
    except LookupError:
        return _wait("calendar")
    ctx.trigger_at = trigger
    times = {"trigger_at": trigger, "window_end_at": window}
    if ctx.now < trigger:
        return _to("pending", **times)
    verdict = await _day_rule(bucket, row) or _environment(act, row, ctx, window)
    if verdict is None:
        verdict = await _after_environment(act, ctx, row, rows, window)
    if verdict.status != "keep":
        verdict.values = {**times, **verdict.values}
    return verdict


async def _after_environment(act: Activity, ctx: Ctx, row: Any, rows: dict,
                             window: datetime) -> Verdict:
    done = await probe_done(act, row)
    if done:
        return _on_done(row, ctx)
    if done is None:
        if ctx.now > window and not _may_start_late(act, row, ctx.now):
            return _past_window(act, row, ctx.now)
        return _wait("unknown_marker")
    parents = _parents(act, rows, row)
    if parents is not None and parents.status == "blocked":
        return parents
    if ctx.now > window and not _may_start_late(act, row, ctx.now):
        return _past_window(act, row, ctx.now)
    return parents or await _runnable(act, ctx, row)
