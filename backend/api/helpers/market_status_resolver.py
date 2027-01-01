"""ONE market-status resolver per (date, exchange/gate) (#142, docs/features/market-status.md).

First that applies wins:
  1. ``exchange_schedule`` date row, open or closed (the ONE way to declare a
     special or changed session, #98)
  2. holiday
  3. weekday default hours (the only level the broker probe belongs to)

Trading hours come from the caller's YAML segment. Schedule DEFAULT rows open at
08:00 (connectivity) and are never read here; a date row can move the trading
open later, never earlier.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time

from backend.shared import exchanges as _exchanges
from backend.shared.helpers import derivatives_hours as _dh
from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger(__name__)

SCHEDULE, HOLIDAY, DEFAULT = "schedule", "holiday", "default"

_GATE_OF_GROUP = {"equity": "NON-MCX", "derivatives": "NON-MCX", "commodity": "MCX",
                  "currency": "CURRENCY"}


@dataclass(frozen=True)
class MarketStatus:
    windows: "tuple[tuple[time, time], ...]"  # empty = closed all day
    source: str
    inclusive_end: bool = False  # default hours include the closing minute

    @property
    def state(self) -> str:
        return "open" if self.windows else "closed"

    @property
    def open_time(self) -> "time | None":
        return self.windows[0][0] if self.windows else None

    @property
    def close_time(self) -> "time | None":
        return self.windows[-1][1] if self.windows else None

    def open_at(self, t: time) -> bool:
        t = t.replace(second=0, microsecond=0)
        if self.inclusive_end:
            return any(s <= t <= e for s, e in self.windows)
        return any(s <= t < e for s, e in self.windows)


def gate_of(exchange: str) -> "str | None":
    return _GATE_OF_GROUP.get(_exchanges.hours_group_for_exchange(exchange.upper()))


def _is_today_pin(row) -> bool:
    """System copy of a default row (GAP-25), not an operator decision. A closed
    pin is still honoured."""
    return (getattr(row, "source", None) == "system" and row.is_open
            and str(getattr(row, "reason", "") or "").startswith("pinned:"))


def date_rows(day: date, exchange: str) -> list:
    """Level-1 rows: the day's dated ``exchange_schedule`` rows of the exchange's gate."""
    from backend.api.helpers import exchange_clock
    gate = gate_of(exchange)
    return [r for r in exchange_clock._CACHE
            if getattr(r, "date", None) == day and r.gate.upper() == gate
            and not _is_today_pin(r)]


def _closed_by_listing(day: date, exchange: str) -> bool:
    from backend.api.helpers import exchange_clock
    exch = exchange.upper()
    return any(
        getattr(r, "date", None) == day and exch in [e.upper() for e in (r.exchanges or [])]
        and (r.is_open is False or r.open_time is None) and not _is_today_pin(r)
        for r in exchange_clock._CACHE)


def connectivity_verdict(exchanges, now: datetime) -> "bool | None":
    """For the gate-hour pollers (connectivity, from 08:00, not clamped to the
    trading open): True if a date row has one of *exchanges* open now; False if
    date rows close all of them for the day; None = the existing check decides."""
    codes = [e for e in exchanges if _exchanges.hours_group_for_exchange(e) != "currency"]
    hits = [override(now.date(), e, time.min) for e in codes]
    if any(h is not None and h.open_at(now.time()) for h in hits):
        return True
    if hits and all(h is not None and not h.windows for h in hits):
        return False
    return None


def scheduled_open(day: date, exchange: "str | None" = None) -> bool:
    """Does a date row give *day* a session on the exchange's gate (stock market
    when no exchange is named)? Makes a weekend or holiday a trading day."""
    from backend.api.helpers import exchange_clock
    code = (exchange or "").upper()
    gate = gate_of(code) if code in _exchanges.EXCHANGES else ("MCX" if code == "MCX" else "NON-MCX")
    return any(
        getattr(r, "date", None) == day and r.gate.upper() == gate and r.is_open is not False
        and r.open_time is not None and not _is_today_pin(r)
        for r in exchange_clock._CACHE)


def ec_override(exchange: str) -> "bool | None":
    """False when a date row closes *exchange* today, else None (the rows decide)."""
    from backend.api.helpers import exchange_clock as ec
    return False if _closed_by_listing(ec._now_ist().date(), exchange) else None


def ec_hits(wanted: "set | None") -> dict:
    """``ec_override`` per exchange (all the cached rows list when None)."""
    from backend.api.helpers import exchange_clock as ec
    codes = wanted or {x.upper() for r in ec._CACHE for x in (r.exchanges or [])}
    return {e: ec_override(e) for e in codes}


def row_counts(row, wanted: "set | None", hits: dict) -> bool:
    """May this gate row make ``is_any_segment_open`` true? Not when it covers no
    wanted exchange, or every one it covers is already answered closed."""
    listed = {x.upper() for x in (row.exchanges or [])}
    if wanted is not None and not (listed & wanted):
        return False
    members = [x for x in listed if x in hits]
    return not (members and all(hits[x] is False for x in members))


def session_close(rows: list, exchange: str, day: date) -> "time | None":
    """Teardown time of a gate's session: the first row's close (date rows: the
    latest)."""
    dated = [r.close_time for r in rows if getattr(r, "date", None) == day and r.close_time]
    return max(dated) if dated else (rows[0].close_time if rows else None)


def close_override(exchange: str, day: date) -> "time | None":
    """Close time a date row gives *day*; None = keep the default (also for a
    closed day: callers need a close for their arithmetic)."""
    if gate_of(exchange) is None:
        return None
    hit = override(day, exchange, time.min)
    return None if hit is None else hit.close_time


def day_override(day: date, exchange: str) -> "bool | None":
    """Does *exchange* trade at all on *day*, as far as date rows say; None = the
    calendar decides."""
    hit = override(day, exchange, time.min)
    return None if hit is None else bool(hit.windows)


def date_row_reason(day: date, exchange: str) -> "str | None":
    from backend.api.helpers import exchange_clock
    rows = date_rows(day, exchange) or [
        r for r in exchange_clock._CACHE if getattr(r, "date", None) == day
        and exchange.upper() in [e.upper() for e in (r.exchanges or [])]]
    return next((str(r.reason) for r in rows if getattr(r, "reason", None)), None)


def schedule_nse_open(rows: list, fallback: time) -> "time | None":
    """NSE open from the day's NON-MCX rows: no row = *fallback*, closed row = None."""
    if not rows:
        return fallback
    return None if rows[0].is_open is False else rows[0].open_time


def segment_verdict(key: str, segments: list, now: datetime) -> "bool | None":
    """``override_verdict`` for a gate name (its members) or an exchange code. A
    gate's members come from the registry: a closed gate is not in *segments*, and
    currency and ungated codes do not speak for the gate."""
    if key in ("NON-MCX", "MCX"):
        group = "commodity" if key == "MCX" else "equity"
        return override_verdict(
            [e for e in _exchanges.exchanges_for_segment(group)
             if gate_of(e) == key and e != "NCO"], now)
    members = next((s["exchanges"] for s in segments if str(s.get("name")).upper() == key), None)
    return override_verdict(members or [key], now)


def override_open_time(seg_cfg: dict, day: date) -> "time | None":
    """The date row's open for a segment (``time.max`` = closed all day), else None."""
    from backend.shared.helpers import market_times as mt
    hit = override(day, representative_exchange(seg_cfg), mt.segment_hours(seg_cfg or {})[0])
    return None if hit is None else (hit.open_time or time.max)


def override(day: date, exchange: str, trading_open: time) -> "MarketStatus | None":
    """Level 1 only. None when the gate has no date row. As in exchange_clock, a
    date row suppresses the defaults: an exchange it does not list is closed.
    A CLOSED date row that lists the exchange closes it from any gate (the
    NON-MCX row lists CDS/BCD, whose own gate is CURRENCY)."""
    if _closed_by_listing(day, exchange):
        return MarketStatus((), SCHEDULE)
    rows = date_rows(day, exchange)
    if not rows:
        return None
    windows = []
    for r in rows:
        if exchange.upper() not in [e.upper() for e in (r.exchanges or [])]:
            continue
        if r.is_open and r.open_time is not None and r.close_time is not None:
            start = max(r.open_time, trading_open)
            if start < r.close_time:
                windows.append((start, r.close_time))
    return MarketStatus(tuple(sorted(windows)), SCHEDULE)


def representative_exchange(seg_cfg: dict) -> str:
    """The exchange a segment-level caller stands for."""
    from backend.shared.helpers.utils import config
    if seg_cfg and seg_cfg == config.get("currency_hours", None):
        return "CDS"
    if seg_cfg and seg_cfg == _dh.config_block():
        return "NFO"
    return "MCX" if (seg_cfg or {}).get("holiday_exchange") == "MCX" else "NSE"


def override_verdict(exchanges, now: datetime) -> "bool | None":
    """For pollers (level 1): True if a date row opens any of *exchanges* now;
    False if date rows close every one; None otherwise."""
    from backend.shared.helpers.utils import config
    segments = config.get("market_segments", {}) or {}
    hits = []
    for exch in exchanges:
        cfg = _dh.cfg_for_group(_exchanges.hours_group_for_exchange(exch), segments)
        if not cfg:
            hits.append(None)
            continue
        hit = override(now.date(), exch, _default_windows(cfg, now.date())[0][0])
        hits.append(None if hit is None else hit.open_at(now.time()))
    if any(hits):
        return True
    return False if hits and all(h is False for h in hits) else None


def schedule_unknown() -> bool:
    """True when a schedule load was attempted and nothing is loaded: a closed
    override could be missed, so order gates must block."""
    from backend.api.helpers import exchange_clock
    return exchange_clock._load_attempted and not exchange_clock._CACHE


def _default_windows(seg_cfg: dict, day: date) -> "tuple[tuple[time, time], ...]":
    from backend.shared.helpers import market_times as mt
    from backend.shared.helpers.date_time_utils import (
        _parse_session_windows, resolve_dst_aware_sessions)
    start, end = mt.segment_hours(seg_cfg)
    return tuple(_parse_session_windows(resolve_dst_aware_sessions(seg_cfg, day), start, end))


def rule_override(day: date, exchange: str, seg_cfg: dict) -> "MarketStatus | None":
    """Level 1 with the segment's YAML trading open. None = the calendar path decides."""
    return override(day, exchange, _default_windows(seg_cfg, day)[0][0])


def resolve(day: date, exchange: str, seg_cfg: dict, *, holidays: set) -> MarketStatus:
    """The full answer for (date, exchange)."""
    hit = rule_override(day, exchange, seg_cfg)
    if hit is not None:
        return hit
    windows = _default_windows(seg_cfg, day)
    if day in (holidays or set()):
        evening = seg_cfg.get("evening_open_on_holidays") and day.weekday() < 5
        from backend.shared.helpers import market_times as mt
        cut = tuple((max(s, mt.MCX_EVENING_OPEN), e) for s, e in windows) if evening else ()
        return MarketStatus(cut, HOLIDAY, inclusive_end=True)
    return MarketStatus(windows if day.weekday() < 5 else (), DEFAULT, inclusive_end=True)


def open_overrides(now: datetime, segments: dict) -> "dict[str, bool]":
    """{exchange: open now} for every exchange whose answer comes from a date row
    (per exchange: a date row may cover only some of a segment)."""
    out: dict[str, bool] = {}
    for code in _exchanges.EXCHANGES:
        cfg = _dh.cfg_for_group(_exchanges.hours_group_for_exchange(code), segments)
        if not cfg:
            continue
        try:
            hit = rule_override(now.date(), code, cfg)
        except Exception as e:  # noqa: BLE001
            logger.warning("market status override for %s failed: %s", code, e)
            continue
        if hit is not None:
            out[code.upper()] = hit.open_at(now.time())
    return out


def gate_keys(now: datetime, segments: dict, cds_cfg: "dict | None") -> dict:
    """Order-gate context keys, present only when they change an answer."""
    cfgs = {**(segments or {}), **({"currency": cds_cfg} if cds_cfg else {})}
    out: dict = {}
    overrides = open_overrides(now, cfgs)
    if overrides:
        out["market_override_open"] = overrides
    if schedule_unknown():
        out["schedule_known"] = False
    return out


def gate_verdict(exchange: str, ctx: dict) -> "bool | None":
    """The order gate's answer where the segment flags must not decide, else None."""
    if ctx.get("schedule_known") is False:
        logger.critical(
            "[EXCHANGE-GATE-NO-SCHEDULE] exchange_schedule not loaded, so a closed "
            "override for %r cannot be ruled out; blocking", exchange)
        return False
    return (ctx.get("market_override_open") or {}).get(exchange.upper())
