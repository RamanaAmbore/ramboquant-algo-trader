"""Today's trading window per segment for GET /api/market/status (GAP-79, #25).

The frontend gates (`frontend/src/lib/marketHours.js`) carried their own NSE /
MCX / CDS open and close literals. This returns the window the backend itself
resolves for today (YAML segment sessions, MCX DST-aware, a same-day special
session such as Muhurat replacing the regular window), so the UI follows the
backend instead of a second copy. The frontend keeps literals only as the
cold-start fallback, in one place.
"""
from __future__ import annotations

from backend.shared.helpers import market_times as mt


def _hhmm(t) -> str:
    return mt.hhmm(t)


def _regular_window(cfg: dict, today) -> "tuple":
    from backend.shared.helpers.date_time_utils import resolve_dst_aware_sessions
    sessions = resolve_dst_aware_sessions(cfg, today)
    if sessions:
        return (mt.parse_hhmm(sessions[0]["start"], mt.NSE_OPEN),
                mt.parse_hhmm(sessions[-1]["end"], mt.NSE_CLOSE))
    return mt.segment_hours(cfg)


def window_for(cfg: dict, today, special_rows: "list[dict] | None") -> dict:
    """{"open": "HH:MM", "close": "HH:MM", "special": bool} for one segment."""
    rows = [r for r in (special_rows or []) if r.get("start") and r.get("end")]
    if rows:
        return {"open": _hhmm(min(r["start"] for r in rows)),
                "close": _hhmm(max(r["end"] for r in rows)), "special": True}
    o, c = _regular_window(cfg or {}, today)
    return {"open": _hhmm(o), "close": _hhmm(c), "special": False}


def _with_schedule(cfg: dict, key: str, today, special: list) -> list:
    """A schedule date row replaces the special rows (#142); zero-width = closed."""
    from backend.api.helpers import market_status_resolver as msr
    exchange = {"nse": "NSE", "mcx": "MCX", "cds": "CDS", "nfo": "NFO"}[key]
    hit = msr.override(today, exchange, _regular_window(cfg or {}, today)[0])
    if hit is None:
        return special
    opens = _regular_window(cfg or {}, today)[0]
    return [{"start": s, "end": e} for s, e in hit.windows] or [{"start": opens, "end": opens}]


async def today_session_windows(now) -> dict:
    """{"nse": {...}, "mcx": {...}, "cds": {...}}; never raises (a segment
    that cannot be resolved is simply omitted so the client keeps its fallback)."""
    from backend.shared.helpers.utils import config
    today = now.date()
    segs = config.get("market_segments", {}) or {}
    cfgs = {"nse": segs.get("equity"), "mcx": segs.get("commodity"),
            "cds": config.get("currency_hours", None),
            "nfo": config.get("derivatives_hours", None)}
    out: dict = {}
    for key, cfg in cfgs.items():
        if not cfg:
            continue
        try:
            from backend.brokers.broker_apis import fetch_special_sessions_async
            special = await fetch_special_sessions_async(str(cfg.get("holiday_exchange", "NSE")).upper())
            out[key] = window_for(cfg, today, _with_schedule(cfg, key, today, special))
        except Exception:
            continue
    return out
