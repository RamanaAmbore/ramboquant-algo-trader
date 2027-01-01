"""Test helper (#98): the date rows that the one-time migration makes from the
retired stores, so a scenario written as "special session" or "extra trading
day" runs on the real mapping."""
from datetime import time
from types import SimpleNamespace

from backend.api.helpers.schedule_store import plan_migration

_GATE_DEFAULTS = {
    "NON-MCX": {"exchanges": ["NSE", "BSE", "NFO", "BFO"], "open_time": time(8),
                "close_time": time(15, 30), "snapshot_reset_time": time(8)},
    "MCX": {"exchanges": ["MCX", "NCO"], "open_time": time(8), "close_time": time(23, 55),
            "snapshot_reset_time": time(8)},
    "CURRENCY": {"exchanges": ["CDS", "BCD"], "open_time": time(8), "close_time": time(17),
                 "snapshot_reset_time": time(8)},
}


def migrated(special: "dict[str, list] | None" = None, extra=()) -> list:
    """`special` maps the retired calendar key ("NSE"/"MCX") to its rows
    (`date`, `start`, `end`); `extra` are the retired CSV dates."""
    old = [{"exchange": key, "date": s["date"], "start_time": s["start"], "end_time": s["end"],
            "reason": s.get("reason"), "source": s.get("source")}
           for key, rows in (special or {}).items() for s in rows]
    return [SimpleNamespace(weekdays=None, snapshot_time=None, **row)
            for row in plan_migration(old, set(extra), _GATE_DEFAULTS, set())]


def as_dicts(rows: list) -> list:
    return [dict(vars(r)) for r in rows]
