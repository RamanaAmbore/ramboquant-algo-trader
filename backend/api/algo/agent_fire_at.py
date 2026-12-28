"""fire_at helpers for the per-exchange market-open info agents (GAP-34, #25).

Two seeded agents, one per exchange, never "any segment":

* `market-open-nse`  - the NSE (equity) open, 09:15; fires only on NSE trading days.
* `market-open-mcx`  - the MCX open, 09:00; fires on MCX trading days, including
  an NSE holiday (on an MCX holiday with an evening session it fires at 17:00).

The generic `fire_at_time` gate is a fixed HH:MM plus a short window, which has
three failure modes fixed here without touching any other agent:

* a restart near the open delays the first perf cycle a full interval, so the
  6 minute window is missed -> the window is widened to `OPEN_ALERT_CATCHUP_SEC`
  (the agent's own 22 h cooldown keeps it to one fire per day);
* a special session that opens at another time never matches the seeded time ->
  the fire time follows today's special session start;
* the agent fired whenever ANY segment was open, so the NSE alert fired on an NSE
  holiday while MCX traded -> each agent checks its own exchange's trading day
  (special session > weekend > holiday list > exchange gate row; fails open).
"""
from __future__ import annotations

from backend.shared.helpers import market_times as _mt

OPEN_ALERT_CATCHUP_SEC = 900
# slug -> (config market_segments key, special-session exchange)
OPEN_ALERTS = {"market-open-nse": ("equity", "NSE"), "market-open-mcx": ("commodity", "MCX")}


def _hhmm(t) -> str:
    return f"{t.hour:02d}:{t.minute:02d}"


def _gate_row_open(exch: str, day) -> bool:
    """False only when the exchange's gate has a row for `day` with no open time."""
    try:
        from backend.api.helpers import exchange_clock as ec
        gate = ec._exchange_to_gate(exch)
        if gate is None or not ec._CACHE:
            return True
        rows = ec._effective_gate_rows_for_date(gate, day)
        return not rows or any(r.open_time is not None for r in rows)
    except Exception:
        return True


def _scheduled(today, exch: str, seg: dict, fire_at: str) -> "tuple[bool, str] | None":
    """Date row (#142), then special session (a zero-width one means closed)."""
    from backend.api.helpers import market_status_resolver as msr
    from backend.brokers.broker_apis import fetch_special_sessions
    row = msr.override(today, exch, _mt.segment_hours(seg)[0])
    if row is not None:
        return bool(row.windows), _hhmm(row.open_time) if row.windows else fire_at
    special = [s for s in (fetch_special_sessions(exch) or [])
               if s.get("date") == today and s.get("start")]
    if not special:
        return None
    real = [s["start"] for s in special if s.get("end") != s["start"]]
    return (True, _hhmm(min(real))) if real else (False, fire_at)


def open_plan(agent, now) -> "tuple[bool, str]":
    """(trades_today, fire_at HH:MM) for an open-alert agent; other agents
    return (True, their own fire_at_time)."""
    fire_at = agent.fire_at_time
    spec = OPEN_ALERTS.get(getattr(agent, "slug", None))
    if spec is None:
        return True, fire_at
    seg_key, exch = spec
    try:
        from backend.brokers.broker_apis import fetch_holidays
        from backend.shared.helpers.date_time_utils import _parse_extra_trading_days
        from backend.shared.helpers.utils import config
        today = now.date()
        seg = (config.get("market_segments", {}) or {}).get(seg_key, {}) or {}
        if (hit := _scheduled(today, exch, seg, fire_at)) is not None:
            return hit
        if today in _parse_extra_trading_days():
            return True, fire_at
        if today.weekday() >= 5:
            return False, fire_at
        if today in (fetch_holidays(seg.get("holiday_exchange") or exch) or set()):
            if seg.get("evening_open_on_holidays"):
                return _gate_row_open(exch, today), _hhmm(_mt.MCX_EVENING_OPEN)
            return False, fire_at
        return _gate_row_open(exch, today), fire_at
    except Exception:
        return True, fire_at  # a calendar read failure keeps the seeded time


def effective_window_sec(agent, base_sec: int) -> int:
    if getattr(agent, "slug", None) in OPEN_ALERTS:
        return max(base_sec, OPEN_ALERT_CATCHUP_SEC)
    return base_sec
