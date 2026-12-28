"""Open/closed answers for exchanges the ``exchange_schedule`` gates do not
model correctly (GAP-29, GAP-17, #25).

* BCD and NCO sit in no gate, so ``is_exchange_open`` answered "always open"
  (fail-open), which also hid the closed state from every caller.
* CDS/BCD trade 09:00-17:00 (``currency_hours``) but CDS shares the NON-MCX
  gate, which closes at 15:30.

Both are answered here from the exchange's own session config. No
``exchange_schedule`` rows or DB migration are involved; an exchange with no
configured sessions keeps the prior fail-open answer.
"""
from __future__ import annotations

from datetime import datetime

from backend.api.helpers import market_status_resolver as msr
from backend.shared import exchanges as _exchanges


def _is_currency(exchange: str) -> bool:
    return _exchanges.hours_group_for_exchange(exchange) == "currency"


def _currency_window(now: datetime) -> "bool | None":
    from backend.shared.helpers.utils import config as _cfg
    cur = _cfg.get("currency_hours", None)
    if not cur:
        return None
    raw = cur.get("sessions") or [{"start": cur.get("hours_start"), "end": cur.get("hours_end")}]
    t = now.strftime("%H:%M")
    if not all(s.get("start") and s.get("end") for s in raw):
        return None  # incomplete config: keep the gate's own window
    return any(str(s["start"]) <= t < str(s["end"]) for s in raw)


def within(exchange: str, row, row_open: bool, now: datetime) -> bool:
    """Is *row* (a gate row covering *exchange*) open for *exchange* at *now*?

    Currency exchanges follow ``currency_hours`` on any day the gate row has a
    session (holiday override rows have ``open_time`` None); everything else
    keeps the row's own window (*row_open*).
    """
    dated = (getattr(row, "date", None) is not None and not msr._is_today_pin(row)
             and msr.gate_of(exchange) == row.gate.upper())  # #142: its own date row wins
    if _is_currency(exchange) and row.open_time is not None and not dated:
        win = _currency_window(now)
        if win is not None:
            return win
    return row_open


def ungated_open(exchange: str, now: datetime) -> bool:
    """Answer for an exchange that is in no gate: its own segment config
    (weekend / holiday / session aware); True when nothing is configured."""
    from backend.api.helpers.segment_cfg import segment_cfg_for_exchange
    from backend.shared.helpers.date_time_utils import _segment_is_open
    cfg = segment_cfg_for_exchange(exchange)
    if cfg is None:
        return True  # unknown exchange: fail-open, as before
    try:
        return bool(_segment_is_open(cfg, now, exchange=exchange.upper()))
    except Exception:
        return True
