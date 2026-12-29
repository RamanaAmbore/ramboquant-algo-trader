"""Action-required alerts for the expiry close cycle (#110).

One sender for every "the automatic close is not going to happen by
itself" case: a blind scan (#113), legs still open near the close (#114),
HALT or a non-live mode blocking the close (#116). It writes one record on
the existing event pipeline with `alert_event="agent_close_hold"`, so the
`agent-close-hold-alert` event agent renders it: event agents have no
cooldown and no market-hours gate, and `action_required=True` forces ntfy
and email on top of Telegram. Nothing here places or changes an order.

Each alert is sent once per episode: the `episode` key plus the IST
session date. A process restart forgets the episodes and may repeat an
alert once, which is the safe direction.
"""

from __future__ import annotations

from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger(__name__)

# episode key -> IST date (iso) it was last sent on.
_SENT: dict[str, str] = {}


def _today_iso(now=None) -> str:
    if now is None:
        from backend.shared.helpers.date_time_utils import timestamp_indian
        now = timestamp_indian()
    return now.date().isoformat()


def episode_already_sent(episode: str, now=None) -> bool:
    return _SENT.get(episode) == _today_iso(now)


def reset_episodes() -> None:
    """Test hook; also safe to call at a session rollover."""
    _SENT.clear()


def send_expiry_action_alert(title: str, body: str, *, episode: str,
                             agent=None, now=None) -> bool:
    """Send one action-required expiry alert unless this episode already
    went out today. Returns True when a record was written. Never raises."""
    try:
        day = _today_iso(now)
        if _SENT.get(episode) == day:
            return False
        for key in [k for k, v in _SENT.items() if v != day]:
            _SENT.pop(key, None)
        _SENT[episode] = day
        from backend.shared.helpers.alert_utils import _DISPATCH_LOGGER
        _DISPATCH_LOGGER.critical(
            f"[EXPIRY-ACTION] {title}: {body}",
            extra={
                "tags": ["agent", "alert"], "alert_event": "agent_close_hold",
                "title": title, "body": body, "action_required": True,
                "priority": "urgent",
                "agent_id": getattr(agent, "id", None),
                "agent_name": getattr(agent, "name", None),
            },
        )
        return True
    except Exception as e:  # an alert failure must not break the close cycle
        _SENT.pop(episode, None)     # not sent: the next pass may try again
        logger.error(f"[EXPIRY-ACTION] alert failed for episode {episode}: {e}")
        return False
