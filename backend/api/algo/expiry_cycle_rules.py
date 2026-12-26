"""Staging rules of a close cycle (#110 R6).

Whether a cycle may stage at `mins` minutes before the resolved close, with
what hold, and which legs cycle 2 stages again:

  cycle 1  is skipped when its chase could not end before cycle 2's fresh
           scan (cycle 2 is minutes away and stages with the stronger tier);
           otherwise the hold is cut so hold + sweep + chase end before it.
  cycle 2  the hold is cut so the auto-release is no later than
           `expiry.latest_release_before_close_min` (T-8) before the close;
           it is "too late" only when hold + sweep + chase no longer fit.
  again    a leg whose newest row was staged in cycle 2 and ended without a
           fill (UNFILLED / REJECTED) is staged again with a zero hold while
           a chase still fits, at most `MAX_RESTAGES` times. An operator
           cancel or kill is never staged again. In either cycle a leg whose
           newest row FILLED but which the fresh scan still shows open (a
           freeze-quantity slice, R11) is staged again the same way, at most
           `MAX_SLICES` times. Never before the newest row has been quiet
           for `RESTAGE_SETTLE_SECONDS`.
"""

from __future__ import annotations

from datetime import datetime

from backend.api.algo.expiry_cycle_offsets import offset_minutes

SWEEP_LATENCY_MIN = 1.0   # auto-release sweep period plus placement, worst case
MAX_RESTAGES = 3
MAX_SLICES = 10           # R11: FILLED rows of one leg in one cycle (freeze-quantity slices)
RESTAGE_STATUSES = ("UNFILLED", "REJECTED")
# A leg is staged again only when its newest row has been quiet this long, so
# the fresh scan has seen the position after that row's fills (positions are
# cached for 30 s; a stale residual would be closed twice).
RESTAGE_SETTLE_SECONDS = 90.0
LATEST_RELEASE_KEY = "expiry.latest_release_before_close_min"


def _numbers(cycle: int) -> tuple[float, float, float]:
    from backend.api.algo import expiry_cycles as ec
    return (ec.cycle_hold_minutes(cycle), ec.chase_worst_case_minutes(ec.cycle_tier(cycle)),
            ec.cycle_starts()[2])


def effective_hold(cycle: int, mins: float) -> float:
    """Hold in minutes for a leg staged `mins` before the close."""
    hold, chase, c2_start = _numbers(cycle)
    room = (mins - c2_start - chase - SWEEP_LATENCY_MIN) if cycle == 1 \
        else (mins - offset_minutes(LATEST_RELEASE_KEY))
    return max(0.0, min(hold, room))


def decide(cycle: int, mins: float) -> tuple[str, float]:
    """('stage', hold) | ('skip', 0) cycle 1 has no room | ('late', 0)."""
    _hold, chase, c2_start = _numbers(cycle)
    if cycle == 1:
        if mins - c2_start < chase + SWEEP_LATENCY_MIN:
            return "skip", 0.0
        return "stage", effective_hold(1, mins)
    hold = effective_hold(2, mins)
    if hold + SWEEP_LATENCY_MIN + chase > mins:
        return "late", 0.0
    return "stage", hold


def zero_hold_fits(cycle: int, mins: float) -> bool:
    return SWEEP_LATENCY_MIN + _numbers(cycle)[1] <= mins


def _last_activity(row) -> datetime | None:
    from datetime import timezone
    stamps = []
    for name in ("created_at", "filled_at"):
        t = getattr(row, name, None)
        if t is not None:
            stamps.append(t if t.tzinfo else t.replace(tzinfo=timezone.utc))
    epoch = getattr(row, "last_attempt_at", None)
    if epoch:
        stamps.append(datetime.fromtimestamp(float(epoch), tz=timezone.utc))
    return max(stamps) if stamps else None


def _settled(row, now_utc: datetime | None) -> bool:
    if now_utc is None:
        return True
    last = _last_activity(row)
    return last is None or (now_utc - last).total_seconds() >= RESTAGE_SETTLE_SECONDS


def _may_restage(row, cycle: int, non_fills: int, fills: int) -> bool:
    status = (row.status or "").upper()
    if "operator" in (getattr(row, "detail", "") or "").lower():
        return False
    if status == "FILLED":
        return fills <= MAX_SLICES
    return cycle == 2 and status in RESTAGE_STATUSES and non_fills <= MAX_RESTAGES


def restage_keys(rows, cycle: int, close_utc: datetime,
                 now_utc: datetime | None = None) -> set[tuple]:
    """(account, symbol, side) of legs already staged in `cycle` that are
    staged again if the fresh scan still lists them."""
    from backend.api.algo.expiry_cycles import cycle_of_instant
    newest: dict[tuple, object] = {}
    fills: dict[tuple, int] = {}
    non_fills: dict[tuple, int] = {}
    for r in rows:
        if cycle_of_instant(r.created_at, close_utc) != cycle:
            continue
        key = (r.account, r.symbol, r.transaction_type)
        bucket = fills if (r.status or "").upper() == "FILLED" else non_fills
        bucket[key] = bucket.get(key, 0) + 1
        if key not in newest or r.id > newest[key].id:
            newest[key] = r
    return {k for k, r in newest.items()
            if _may_restage(r, cycle, non_fills.get(k, 0), fills.get(k, 0))
            and _settled(r, now_utc)}
