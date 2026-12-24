"""Failed close-snapshot reporting (GAP-03, #25).

A close snapshot that fails (broker/conn-service error, raised exception) must
never look like success and must never be marked done silently. This module
holds the alert-tagged log (routed by `alert_routing`, never by this module)
and a bounded per-day retry counter so a systemic failure cannot storm.
"""
from __future__ import annotations

from datetime import date

from backend.shared.helpers.ramboq_logger import get_logger
from backend.shared.helpers.utils import mask_account_in_text

logger = get_logger("backend.api.algo.snapshot_failure_alert")

MAX_ATTEMPTS = 3
_attempts: dict[tuple[str, date], int] = {}


def note_failed_attempt(label: str, day: date) -> bool:
    """Count one failed attempt for (*label*, *day*). True while a retry is
    still allowed (the caller leaves its daily sentinel unset)."""
    n = _attempts.get((label, day), 0) + 1
    _attempts[(label, day)] = n
    return n < MAX_ATTEMPTS


def emit_snapshot_failure_alert(label: str, errors: list[str], *, final: bool) -> None:
    """Log one alert-tagged CRITICAL record (account ids masked)."""
    detail = mask_account_in_text("; ".join(errors)) or "unknown error"
    verdict = "giving up for today" if final else "will retry"
    msg = f"daily_book close snapshot [{label}] failed, {verdict}: {detail}"
    logger.critical(
        "[SNAPSHOT-FAIL] %s", msg,
        extra={
            "tags": ["snapshot", "alert"], "alert_event": "close_snapshot_failed",
            "title": "Close snapshot failed", "body": msg,
            "source_type": "process", "source_name": "Close snapshot",
        },
    )


def report_failure(label: str, errors: list[str]) -> bool:
    """Alert on a failed close snapshot. True when the caller should retry
    (leave its sentinel unset), False once the attempts are exhausted."""
    from backend.shared.helpers.date_time_utils import timestamp_indian
    retry = note_failed_attempt(label, timestamp_indian().date())
    emit_snapshot_failure_alert(label, errors, final=not retry)
    return retry
