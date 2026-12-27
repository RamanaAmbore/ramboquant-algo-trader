"""Run one claimed attempt and reap orphaned `running` rows (framework C.6 and D.2)."""
from __future__ import annotations

import asyncio
import os
import socket
import time
import uuid
from dataclasses import replace
from datetime import timedelta
from typing import Any

from backend.api.algo.market_cycle_eval import probe_done, window_of
from backend.api.algo.market_cycle_log import log_transition
from backend.api.algo.market_cycle_store import CLEAR_LEASE
from backend.api.algo.market_cycle_types import (
    MAX_INTERRUPTIONS, Activity, Ctx, Cycle, FinalFailure, NotApplicableNow)
from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger(__name__)

OWNER = f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:8]}"
_WRITE_TRIES = 3


async def _write_final(store: Any, row: Any, values: dict) -> None:
    """The closing UPDATE, guarded by the lease owner. If it never lands the lease
    expires and the row is reaped."""
    for n in range(_WRITE_TRIES):
        try:
            if await store.update(row.cycle_date, row.activity, values,
                                  expect_status="running", expect_owner=row.lease_owner):
                log_transition(replace(row, **values), "running")
            return
        except Exception as e:
            logger.error("[MARKET-CYCLE] could not record the end of %s: %s", row.activity, e)
            await asyncio.sleep(2 ** n)


def failure_values(cycle: Cycle, act: Activity, row: Any, now, error: str, *,
                   retry_allowed: bool = True) -> dict:
    """`waiting(retry)` while attempts and the window allow it, else `failed`."""
    nxt = now + timedelta(seconds=act.retry.interval_s)
    try:
        end = window_of(act, cycle.buckets[act.bucket], row)
    except LookupError:
        end = None
    again = (retry_allowed and row.attempts < act.retry.max_attempts
             and (end is None or nxt < end))
    values = {"status": "waiting" if again else "failed",
              "wait_reason": "retry" if again else None, "last_error": error,
              "detail": None, "last_finished_at": now, "updated_at": now,
              "next_attempt_at": nxt if again else None, **CLEAR_LEASE}
    return values


def interrupted_values(cycle: Cycle, act: Activity, row: Any, now, error: str) -> dict:
    """Cut by a shutdown / restart. A retry activity waits, due now (even past its
    window), with the attempt given back; after MAX_INTERRUPTIONS it fails."""
    count = (row.interruptions or 0) + 1
    if act.on_interrupt != "retry":
        return {**failure_values(cycle, act, row, now, error, retry_allowed=False),
                "interruptions": count}
    if count >= MAX_INTERRUPTIONS:
        return {**failure_values(cycle, act, row, now, f"{error} ({count} interruptions)",
                                 retry_allowed=False), "interruptions": count}
    return {"status": "waiting", "wait_reason": "retry", "last_error": error, "detail": None,
            "attempts": max(row.attempts - 1, 0), "interruptions": count, "resume_at": now,
            "next_attempt_at": now, "last_finished_at": now, "updated_at": now, **CLEAR_LEASE}


async def execute(cycle: Cycle, store: Any, act: Activity, row: Any, ctx: Ctx) -> None:
    started = time.monotonic()

    def end_time():
        return ctx.now + timedelta(seconds=time.monotonic() - started)

    def timing() -> dict:
        return {"last_duration_ms": int((time.monotonic() - started) * 1000)}

    result, error, final = None, None, False
    try:
        result = await asyncio.wait_for(act.run(ctx), act.timeout_s)
    except asyncio.CancelledError:
        values = interrupted_values(cycle, act, row, end_time(), "interrupted by shutdown")
        await _write_final(store, row, {**values, **timing()})
        raise
    except asyncio.TimeoutError:
        error = f"timeout after {act.timeout_s}s"
    except FinalFailure as e:
        error, final = str(e), True
    except Exception as e:
        error = f"{type(e).__name__}: {e}"
    now = end_time()
    if error is None and isinstance(result, NotApplicableNow):
        values = {"status": "not_applicable", "wait_reason": None, "detail": result.reason,
                  "attempts": row.attempts - 1, "last_finished_at": now, "updated_at": now,
                  "next_attempt_at": now + timedelta(seconds=act.retry.interval_s),
                  **CLEAR_LEASE}
    elif error is None and (act.done is None or await probe_done(act, row) is True):
        values = {"status": "done", "wait_reason": None, "detail": None, "last_error": None,
                  "last_finished_at": now, "last_success_at": now, "updated_at": now,
                  "next_attempt_at": None, **CLEAR_LEASE}
    else:
        values = failure_values(cycle, act, row, now,
                                error or "run finished but the done marker is not set",
                                retry_allowed=not final)
    await _write_final(store, row, {**values, **timing()})


def _dead_on_this_host(owner: "str | None") -> bool:
    try:
        host, pid, _ = (owner or "").split(":")
        if host != socket.gethostname():
            return False
        os.kill(int(pid), 0)
    except ProcessLookupError:
        return True
    except (ValueError, PermissionError, OSError):
        return False
    return False


async def reap_orphans(cycle: Cycle, store: Any, rows: dict, live: set, ctx: Ctx) -> None:
    """A `running` row with no live handle here and a lapsed lease (on boot also one
    whose owner is a dead pid on this host) is closed as interrupted."""
    db_now = await store.now()
    for key, row in rows.items():
        act = cycle.activities.get(row.activity)
        if act is None or row.status != "running" or key in live:
            continue
        lapsed = row.lease_expires_at is None or row.lease_expires_at < db_now
        if not (lapsed or (ctx.boot and row.lease_owner != OWNER
                           and _dead_on_this_host(row.lease_owner))):
            continue
        error = f"orphaned: started {row.last_started_at}, never finished"
        if await probe_done(act, row) is True:
            values = {"status": "done", "wait_reason": None, "last_success_at": ctx.now,
                      "last_finished_at": ctx.now, "updated_at": ctx.now, **CLEAR_LEASE}
        else:
            if act.on_interrupt == "fail":
                error = f"interrupted, outcome unknown; {error}"
            values = interrupted_values(cycle, act, row, ctx.now, error)
        if await store.update(row.cycle_date, row.activity, values,
                              expect_status="running", expect_owner=row.lease_owner):
            rows[key] = replace(row, **values)
            log_transition(rows[key], "running", error)
