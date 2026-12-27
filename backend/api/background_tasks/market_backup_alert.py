"""Routed alert for a backup-AI-provider failure (#51).

Every failure class (billing, auth, timeout, ...) raises its own
CRITICAL alert-event record once per class per IST day (restart-safe DB marker). The
record carries only the class and fixed text: never the key, URL or any
prompt/response text.
"""
from __future__ import annotations

from backend.shared.helpers.date_time_utils import timestamp_indian
from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger(__name__)

BACKUP_ALERT_MARKER_KEY = "task_markers.genai_backup_alert_date"


async def maybe_alert_backup_failure() -> bool:
    """Emit the alert when the last backup attempt failed with an actionable
    class and none was raised yet this IST day. True when emitted."""
    from backend.shared.helpers import genai_backup_diag as diag
    from backend.shared.helpers.settings import get_string, set_string

    kind = diag.last_backup_failure()
    if kind not in diag.ACTIONABLE:
        return False
    today = f"{timestamp_indian().date().isoformat()}:{kind}"   # once per failure class per IST day
    if get_string(BACKUP_ALERT_MARKER_KEY, "") == today:
        return False
    msg = diag.backup_cause_sentence()
    logger.critical(
        "[GENAI-BACKUP] %s", msg,
        extra={
            "tags": ["content", "alert"],
            "alert_event": "genai_backup_failed",
            "title": f"Backup AI provider failed ({kind})",
            "body": msg,
            "source_type": "process",
            "source_name": "Daily content refresh",
            "action_required": True,
            "backup_error_class": kind,
        },
    )
    # logged first: a death before the marker repeats the alert, never loses it
    try:
        await set_string(
            BACKUP_ALERT_MARKER_KEY, today, category="task_markers",
            description="IST date and class of the last backup AI provider failure alert (once per class per IST day).",
        )
    except Exception as e:
        logger.error(f"[GENAI-BACKUP] alert marker write failed: {type(e).__name__}")
    return True
