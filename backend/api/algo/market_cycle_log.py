"""The ONE task line of the market cycle (framework section E) and its alert.

Every transition, self-heal decision, orphan reap and alert body is built by
`fmt_task`; no other module writes a `[MARKET-CYCLE]` task line."""
from __future__ import annotations

from datetime import datetime
from typing import Any

from backend.shared.helpers.date_time_utils import INDIAN_TIMEZONE
from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger("backend.api.algo.market_cycle")


def _iso(v: "datetime | None") -> str:
    return v.astimezone(INDIAN_TIMEZONE).isoformat(timespec="seconds") if v else "never"


def fmt_task(row: Any, detail: "str | None" = None) -> str:
    trig = row.trigger_at.astimezone(INDIAN_TIMEZONE).strftime("%H:%M") if row.trigger_at else "unresolved"
    text = detail if detail is not None else _detail(row)
    return (f"stage={row.stage} trigger={trig} task={row.task} state={row.status} "
            f"last_run={_iso(row.last_started_at)} last_success={_iso(row.last_success_at)} "
            f"attempts={row.attempts} detail={text}")


def _detail(row: Any) -> str:
    if row.status == "blocked":
        return f"blocked by {row.blocked_by}"
    return row.detail or row.wait_reason or row.last_error or "-"


def _extra(row: Any, **more: Any) -> dict:
    return {"stage": row.stage, "task": row.task, "state": row.status,
            "cycle_date": str(row.cycle_date), "trigger_at": _iso(row.trigger_at),
            "last_run": _iso(row.last_started_at), "last_success": _iso(row.last_success_at),
            "last_finished_at": _iso(row.last_finished_at), "attempts": row.attempts,
            "duration_ms": row.last_duration_ms, **more}


def log_transition(row: Any, from_state: str, detail: "str | None" = None) -> None:
    logger.info("[MARKET-CYCLE] %s", fmt_task(row, detail),
                extra=_extra(row, from_state=from_state))


def alert(row: Any, *, detail: str, blocks: list, max_attempts: int) -> None:
    if blocks:
        detail = f"{detail}; blocks={','.join(blocks)}"
    msg = fmt_task(row, detail)
    logger.critical(
        "[MARKET-CYCLE] %s", msg,
        extra={
            "tags": ["alert", "market_cycle"],
            "alert_event": "market_cycle_task_failed",
            "title": f"Market cycle: {row.task} {row.status}",
            "body": msg,
            "source_type": "process",
            "source_name": "Market cycle",
            "action_required": True,
            "detail": detail, "cause": detail,
            **_extra(row, max_attempts=max_attempts, blocks=blocks,
                     stage_time=msg.split("trigger=")[1].split(" ")[0]),
        },
    )
