"""Save-time warning for an agent `fire_at_time` that already passed today (GAP-71)."""
from __future__ import annotations

_WINDOW_MIN = 6  # agent_engine_windows._fire_at_window_active: window_sec=360


def fire_at_extra(fire_at: str | None, now=None) -> dict:
    """`{}` or `{"warnings": [...]}` to merge into the save response.

    A `fire_at_time` earlier than the current IST time silently never fires
    today (the engine's window is [fire_at, fire_at + 6 min]); the agent is
    saved correctly, so this only warns, it never blocks."""
    if not fire_at:
        return {}
    try:
        hh, mm = (int(x) for x in str(fire_at).split(":"))
    except ValueError:
        return {}
    if now is None:
        from backend.shared.helpers.date_time_utils import timestamp_indian
        now = timestamp_indian()
    if (now.hour * 60 + now.minute) - (hh * 60 + mm) > _WINDOW_MIN:
        return {"warnings": [
            f"fire_at_time {hh:02d}:{mm:02d} IST has already passed today; "
            "this agent will not fire until tomorrow."
        ]}
    return {}
