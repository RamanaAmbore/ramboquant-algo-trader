"""Lifecycle segment for currency derivatives (GAP-17, #25).

CDS/BCD trade 09:00-17:00 (``currency_hours``), not the equity 09:15-15:30
session, so ``cds:close`` / ``cds:close_settled`` (and the EOD snapshot
they trigger) must follow the currency window, not inherit the equity one.
"""
from __future__ import annotations

from datetime import time as dtime


def _t(s: str) -> dtime:
    h, m = str(s).split(":")[:2]
    return dtime(int(h), int(m))


def currency_segment(equity: dict, cur_cfg: "dict | None", name: str = "currency",
                     exchange: str = "CDS") -> dict:
    """Build a distinct lifecycle segment with its own hours (``cds``, ``nfo``).

    Uses ``currency_hours`` when configured; otherwise inherits the equity
    window (the previous behaviour) so an unconfigured install is unchanged.
    """
    sessions = list(equity["sessions"])
    start, end = equity["hours_start"], equity["hours_end"]
    if cur_cfg:
        raw = cur_cfg.get("sessions") or [
            {"start": cur_cfg.get("hours_start"), "end": cur_cfg.get("hours_end")}]
        try:
            sessions = [{"start": _t(s["start"]), "end": _t(s["end"])} for s in raw]
            start, end = sessions[0]["start"], sessions[-1]["end"]
        except Exception:
            sessions = list(equity["sessions"])
    return {
        "name": name, "exchange": exchange, "sessions": sessions,
        "hours_start": start, "hours_end": end,
        "evening_open_on_holidays": False,
    }
