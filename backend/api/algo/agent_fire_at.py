"""fire_at helpers for the `market-open-nse` info agent (GAP-34, #25).

The generic `fire_at_time` gate is a fixed HH:MM plus a short window. For the
NSE open alert that has two failure modes: a restart near 09:15 delays the
first perf cycle by a full interval so the 6 minute window is missed, and a
special session that opens at another time never matches 09:15. Both are fixed
here without touching any other agent:

* the fire time follows today's NSE special session (earliest start) when one
  exists, else the seeded `fire_at_time`;
* the window is widened to `OPEN_ALERT_CATCHUP_SEC` so a late first cycle still
  reports the open. The agent's own 22h cooldown keeps it to one fire per day.
"""
from __future__ import annotations

OPEN_ALERT_SLUG = "market-open-nse"
OPEN_ALERT_CATCHUP_SEC = 900


def effective_fire_at(agent, now) -> str:
    fire_at = agent.fire_at_time
    if getattr(agent, "slug", None) != OPEN_ALERT_SLUG:
        return fire_at
    try:
        from backend.brokers.broker_apis import fetch_special_sessions
        rows = [s for s in (fetch_special_sessions("NSE") or [])
                if s.get("date") == now.date() and s.get("start")]
        if rows:
            start = min(s["start"] for s in rows)
            return f"{start.hour:02d}:{start.minute:02d}"
    except Exception as e:  # a calendar read failure keeps the seeded time
        import logging
        logging.getLogger(__name__).debug("special-session lookup failed: %s", e)
    return fire_at


def effective_window_sec(agent, base_sec: int) -> int:
    if getattr(agent, "slug", None) == OPEN_ALERT_SLUG:
        return max(base_sec, OPEN_ALERT_CATCHUP_SEC)
    return base_sec
