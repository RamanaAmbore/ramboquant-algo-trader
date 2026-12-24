"""Alert-tagged record for calendar / snapshot housekeeping findings (#25).

Same pattern as `snapshot_failure_alert`: one CRITICAL record carrying
`alert_event` + tags, which `alert_routing` resolves (an event with no
specific rule reaches the catch-all). This module never names a channel and
never forwards an account id unmasked.
"""
from __future__ import annotations

from backend.shared.helpers.ramboq_logger import get_logger
from backend.shared.helpers.utils import mask_account_in_text

logger = get_logger("backend.api.helpers.calendar_alert")


def emit_calendar_alert(event: str, title: str, findings: "list[str] | str", source: str) -> str:
    body = "; ".join(findings) if isinstance(findings, list) else str(findings)
    body = mask_account_in_text(body) or "unknown"
    logger.critical(
        "[CALENDAR-ALERT] %s: %s", title, body,
        extra={"tags": ["calendar", "alert"], "alert_event": event, "title": title, "body": body,
               "source_type": "process", "source_name": source},
    )
    return body
