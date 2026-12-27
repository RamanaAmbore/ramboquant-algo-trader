"""Market cycle admin surface (framework E and G.3): read the persisted runs and reset
one hard-terminal row. Reads the table and the registry only (no broker call)."""
from __future__ import annotations

from dataclasses import asdict
from datetime import date, timedelta
from typing import Optional

from litestar import Controller, Request, get, post
from litestar.exceptions import HTTPException

from backend.api.algo import market_cycle
from backend.api.algo import market_cycle_calendar as cal
from backend.api.algo import market_cycle_exec, market_cycle_log
from backend.api.algo.market_cycle_store import HARD_TERMINAL, reset_values
from backend.api.algo.market_cycle_types import current_cycle_date
from backend.api.audit import write_audit_event
from backend.api.auth_guard import admin_guard
from backend.shared.helpers.date_time_utils import timestamp_indian

_HIDDEN = ("lease_owner", "lease_expires_at", "child_pid")


def _iso(v):
    return v.isoformat() if hasattr(v, "isoformat") else v


async def _bucket_view(engine, bucket, rows: dict, d: date) -> dict:
    acts, counts = [], {}
    for a in engine.cycle.ordered():
        row = rows.get((d, a.key))
        if a.bucket != bucket.key or row is None:
            continue
        counts[row.status] = counts.get(row.status, 0) + 1
        item = {k: _iso(v) for k, v in asdict(row).items() if k not in _HIDDEN}
        item.update(key=a.key, needs=list(a.needs), after=list(a.after),
                    max_attempts=a.retry.max_attempts, alerted=row.alerted_at is not None)
        acts.append(item)
    try:
        trigger, window = bucket.trigger(d).isoformat(), bucket.window(d).isoformat()
    except LookupError:
        trigger, window = None, None
    verdicts = [await cal.market_day(d, x) for x in bucket.exchanges]
    return {"key": bucket.key, "trigger_at": trigger, "window_end_at": window,
            "day_rule": bucket.day_rule, "exchanges": list(bucket.exchanges),
            "day_verdict": verdicts[0], "mode": engine.modes.get(bucket.key, ("off",))[0],
            "counts": counts, "activities": acts}


class MarketCycleController(Controller):
    path = "/api/admin/market-cycle"
    guards = [admin_guard]

    @get("/")
    async def read(self, cycle_date: Optional[date] = None, days: int = 1) -> dict:
        engine = market_cycle.engine()
        today = cycle_date or current_cycle_date(timestamp_indian())
        dates = [today - timedelta(days=n) for n in range(min(max(days, 1), 7))]
        rows = await engine.store.load(dates)
        return {"now": timestamp_indian().isoformat(), "process": market_cycle_exec.OWNER,
                "days": [{"cycle_date": d.isoformat(),
                          "buckets": [await _bucket_view(engine, b, rows, d)
                                      for b in engine.cycle.buckets.values()]} for d in dates]}

    @post("/{cycle_date:date}/{activity:str}/reset")
    async def reset(self, request: Request, cycle_date: date, activity: str) -> dict:
        engine = market_cycle.engine()
        row = (await engine.store.load([cycle_date])).get((cycle_date, activity))
        if row is None:
            raise HTTPException(status_code=404, detail="no such run")
        if row.status not in HARD_TERMINAL or not await engine.store.update(
                cycle_date, activity, reset_values(timestamp_indian()), expect_status=row.status):
            raise HTTPException(status_code=409, detail="only a done, failed or missed run can be reset")
        line = market_cycle_log.fmt_activity(row, "reset by operator")
        market_cycle_log.logger.info("[MARKET-CYCLE] %s", line)
        who = getattr(request.state, "token_payload", None) or {}
        uid = str(who.get("user_id") or "")
        write_audit_event(actor_user_id=int(uid) if uid.isdigit() else None,
                          actor_username=str(who.get("sub") or "unknown"),
                          actor_role=str(who.get("role") or "admin"),
                          category="system.market_cycle", action="reset", target_type="market_cycle_run",
                          target_id=f"{cycle_date}/{activity}", summary=line)
        return {"ok": True}
