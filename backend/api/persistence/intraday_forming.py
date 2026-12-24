"""Forming-bar filter for intraday persistence (GAP-41, #25).

`intraday_bars` writes use INSERT .. DO NOTHING (first write wins), so a bar
persisted while it was still forming would stay frozen mid-formation. The
broker bar timestamp is the bar START (Kite historical_data), so a bar is
complete only once start + interval <= now.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

_RE = re.compile(r"^(\d+)\s*(minute|min|hour|h|m)?$", re.I)


def interval_minutes(interval: str) -> int:
    """'30minute' -> 30, '60minute' -> 60, '2hour' -> 120; 0 when unknown
    (day / garbage: nothing is dropped)."""
    m = _RE.match(str(interval or "").strip())
    if not m:
        return 0
    n = int(m.group(1))
    unit = (m.group(2) or "minute").lower()
    return n * 60 if unit in ("hour", "h") else n


def drop_forming_bars(bars: list, interval: str, now: "datetime | None" = None) -> list:
    """Bars whose window has fully elapsed; an unparseable bar_ts is kept."""
    step = interval_minutes(interval)
    if not step or not bars:
        return list(bars)
    now = now or datetime.now(timezone.utc)
    out = []
    for b in bars:
        try:
            ts = datetime.fromisoformat(str(b["bar_ts"]).replace("Z", "+00:00"))
            if ts.tzinfo is None:
                ts = ts.replace(tzinfo=timezone.utc)
            if ts + timedelta(minutes=step) > now:
                continue
        except Exception:
            pass
        out.append(b)
    return out
