"""The ONE task line of the market cycle (framework section E) and its alert.

Every transition, self-heal decision, orphan reap and alert body is built by
`fmt_task`; no other module writes a `[MARKET-CYCLE]` task line."""
from __future__ import annotations

from datetime import datetime
from typing import Any

from backend.api.algo.market_cycle_types import zone_of
from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger("backend.api.algo.market_cycle")


def _iso(v: "datetime | None", code: str) -> str:
    return v.astimezone(zone_of(code)).isoformat(timespec="seconds") if v else "never"


def fmt_task(row: Any, detail: "str | None" = None) -> str:
    code = row.cycle_code
    trig = row.trigger_at.astimezone(zone_of(code)).strftime("%H:%M") if row.trigger_at else "unresolved"
    text = detail if detail is not None else _detail(row)
    return (f"cycle={code} stage={row.stage} at={trig} task={row.task} state={row.status} "
            f"last_run={_iso(row.last_started_at, code)} "
            f"last_success={_iso(row.last_success_at, code)} "
            f"attempts={row.attempts} detail={text}")


def _detail(row: Any) -> str:
    if row.status == "blocked":
        return f"blocked by {row.blocked_by}"
    return row.detail or row.wait_reason or row.last_error or "-"


def _extra(row: Any, **more: Any) -> dict:
    code = row.cycle_code
    return {"cycle": code, "stage": row.stage, "task": row.task, "state": row.status,
            "cycle_date": str(row.cycle_date), "trigger_at": _iso(row.trigger_at, code),
            "last_run": _iso(row.last_started_at, code),
            "last_success": _iso(row.last_success_at, code),
            "last_finished_at": _iso(row.last_finished_at, code), "attempts": row.attempts,
            "duration_ms": row.last_duration_ms, **more}


def log_transition(row: Any, from_state: str, detail: "str | None" = None) -> None:
    logger.info("[MARKET-CYCLE] %s", fmt_task(row, detail),
                extra=_extra(row, from_state=from_state))


def alert(row: Any, *, detail: str, blocks: list, max_attempts: int,
          event: str = "market_cycle_task_failed", what: "str | None" = None) -> None:
    if blocks:
        detail = f"{detail}; blocks={','.join(blocks)}"
    msg = fmt_task(row, detail)
    logger.critical(
        "[MARKET-CYCLE] %s", msg,
        extra={
            "tags": ["alert", "market_cycle"],
            "alert_event": event,
            "title": f"Market cycle: {row.task} {what or row.status}",
            "body": msg,
            "source_type": "process",
            "source_name": "Market cycle",
            "action_required": True,
            "detail": detail, "cause": detail,
            **_extra(row, max_attempts=max_attempts, blocks=blocks,
                     stage_time=msg.split(" at=")[1].split(" ")[0]),
        },
    )
