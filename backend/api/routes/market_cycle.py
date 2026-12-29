"""Market cycle admin surface (framework E and G.3): read the persisted runs, ask for one
ordinary reconcile pass, and reset one hard-terminal row. The read uses the table and the
registry only (no broker call)."""
from __future__ import annotations

from dataclasses import asdict
from datetime import date, timedelta
from typing import Optional

from litestar import Controller, Request, get, post
from litestar.exceptions import HTTPException

from backend.api.algo import market_cycle
from backend.api.algo import market_cycle_log
from backend.api.algo.market_cycle_store import HARD_TERMINAL, reset_values
from backend.api.algo.market_cycle_types import FIVE_TRIES, NEVER_REPEAT, SEND
from backend.api.audit import write_audit_event
from backend.api.auth_guard import admin_guard
from backend.shared.helpers.date_time_utils import timestamp_indian


def _iso(v):
    return v.isoformat() if hasattr(v, "isoformat") else v


async def _stage_view(engine, stage, rows: dict, d: date) -> dict:
    tasks, counts = [], {}
    for t in engine.cycle.ordered():
        row = rows.get((d, t.key))
        if t.stage != stage.key or row is None:
            continue
        counts[row.status] = counts.get(row.status, 0) + 1
        item = {k: _iso(v) for k, v in asdict(row).items()}
        item.update(key=t.key, days=t.days, catchup=t.catchup.name, needs=list(t.needs),
                    after=list(t.after), day_verdict=await market_cycle.day_verdict(engine.cycle, t.days, d),
                    max_attempts=t.catchup.max_attempts, alerted=row.alerted_at is not None)
        tasks.append(item)
    try:
        trigger, window = stage.at(d).isoformat(), stage.until(d).isoformat()
    except LookupError:
        trigger, window = None, None
    return {"key": stage.key, "trigger_at": trigger, "window_end_at": window,
            "counts": counts, "tasks": tasks}


# a second run of the body cannot be taken back: a message goes out again, or (five_tries,
# the Kite P&L sync) new attempts may each log in to the broker console (#162)
_CONFIRM_RESET = (SEND, NEVER_REPEAT, FIVE_TRIES)


def _engine(code: str):
    try:
        return market_cycle.engine(code)
    except KeyError:
        raise HTTPException(status_code=404, detail="no market cycle for that country code")


def _audit(request: Request, action: str, target_type: str, target_id: str, summary: str) -> None:
    who = getattr(request.state, "token_payload", None) or {}
    uid = str(who.get("user_id") or "")
    write_audit_event(actor_user_id=int(uid) if uid.isdigit() else None,
                      actor_username=str(who.get("sub") or "unknown"),
                      actor_role=str(who.get("role") or "admin"),
                      category="system.market_cycle", action=action, target_type=target_type,
                      target_id=target_id, summary=summary)


class MarketCycleController(Controller):
    path = "/api/admin/market-cycle"
    guards = [admin_guard]

    @get("/")
    async def read(self, cycle_date: Optional[date] = None, days: int = 1,
                   cycle: str = "IN") -> dict:
        engine = _engine(cycle)
        now = timestamp_indian().astimezone(engine.cycle.tz)
        today = cycle_date or engine.cycle.cycle_date(now)
        dates = [today - timedelta(days=n) for n in range(min(max(days, 1), 7))]
        rows = await engine.store.load(dates)
        return {"cycle": engine.cycle.code, "now": now.isoformat(),
                "days": [{"cycle_date": d.isoformat(),
                          "stages": [await _stage_view(engine, s, rows, d)
                                      for s in engine.cycle.stages.values()]} for d in dates]}

    @post("/reconcile", status_code=202)
    async def reconcile_now(self, request: Request, cycle: str = "IN") -> dict:
        """The heartbeat's own pass, now: same lock, attempts, windows and terminal states."""
        reason = _engine(cycle).request_pass()
        if reason is None:
            _audit(request, "reconcile", "market_cycle", cycle, "reconcile pass asked by operator")
        return {"started": reason is None, "reason": reason}

    @post("/{cycle_date:date}/{task:str}/reset")
    async def reset(self, request: Request, cycle_date: date, task: str,
                    cycle: str = "IN", confirm: bool = False) -> dict:
        engine = _engine(cycle)
        row = (await engine.store.load([cycle_date])).get((cycle_date, task))
        if row is None:
            raise HTTPException(status_code=404, detail="no such run")
        declared = engine.cycle.tasks.get(task)     # undeclared: nothing known, so ask
        if (row.status in HARD_TERMINAL and not confirm
                and (declared is None or declared.catchup in _CONFIRM_RESET)):
            raise HTTPException(status_code=409, detail=(
                f"resetting {task} can repeat a message or a broker console login; "
                "check what already happened, then repeat with confirm=true"))
        if row.status not in HARD_TERMINAL or not await engine.store.update(
                cycle_date, task, reset_values(timestamp_indian()), expect_status=row.status):
            raise HTTPException(status_code=409, detail="only a done, failed or missed run can be reset")
        line = market_cycle_log.fmt_task(
            row, "reset by operator (confirmed)" if confirm else "reset by operator")
        market_cycle_log.logger.info("[MARKET-CYCLE] %s", line)
        _audit(request, "reset", "market_cycle_run", f"{cycle}/{cycle_date}/{task}", line)
        return {"ok": True}
