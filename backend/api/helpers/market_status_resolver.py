"""ONE market-status resolver per (date, exchange/gate) (#142, docs/features/market-status.md).

First that applies wins:
  1. ``exchange_schedule`` date row, open or closed
  2. special session, then ``market.extra_trading_days``
  3. holiday
  4. weekday default hours (the only level the broker probe belongs to)

Trading hours come from the caller's YAML segment. Schedule DEFAULT rows open at
08:00 (connectivity) and are never read here; a date row can move the trading
open later, never earlier.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time

from backend.shared import exchanges as _exchanges
from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger(__name__)

SCHEDULE, SPECIAL, EXTRA_DAY, HOLIDAY, DEFAULT = (
    "schedule", "special_session", "extra_trading_day", "holiday", "default")

_GATE_OF_GROUP = {"equity": "NON-MCX", "commodity": "MCX", "currency": "CURRENCY"}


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
    return False if hits and all(h is not None and not h.windows for h in hits) else None


def segment_verdict(key: str, segments: list, now: datetime) -> "bool | None":
    """``override_verdict`` for a gate name (its members) or an exchange code."""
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
    return "MCX" if (seg_cfg or {}).get("holiday_exchange") == "MCX" else "NSE"


def override_verdict(exchanges, now: datetime) -> "bool | None":
    """For pollers (level 1 only): True if a date row opens any of *exchanges*
    now; False if date rows close every one of them; None otherwise."""
    from backend.shared.helpers.utils import config
    segments = config.get("market_segments", {}) or {}
    hits = []
    for exch in exchanges:
        group = _exchanges.hours_group_for_exchange(exch)
        cfg = config.get("currency_hours", None) if group == "currency" else segments.get(group)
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


def rule_override(day: date, exchange: str, seg_cfg: dict, *,
                  holidays: set, special: "list | None") -> "MarketStatus | None":
    """The answer where the rule differs from the calendar path (level 1, or an
    extra trading day on a holiday). None = the existing path is already right."""
    windows = _default_windows(seg_cfg, day)
    hit = override(day, exchange, windows[0][0])
    if hit is not None:
        return hit
    if day in (holidays or set()) and not any(s.get("date") == day for s in (special or [])):
        from backend.shared.helpers.date_time_utils import _parse_extra_trading_days
        if day in _parse_extra_trading_days():
            return MarketStatus(windows, EXTRA_DAY, inclusive_end=True)
    return None


def resolve(day: date, exchange: str, seg_cfg: dict, *,
            holidays: set, special: "list | None") -> MarketStatus:
    """The full four-level answer for (date, exchange)."""
    hit = rule_override(day, exchange, seg_cfg, holidays=holidays, special=special)
    if hit is not None:
        return hit
    rows = [s for s in (special or []) if s.get("date") == day]
    if rows:
        return MarketStatus(tuple((s["start"], s["end"]) for s in rows if s["start"] < s["end"]),
                            SPECIAL)
    windows = _default_windows(seg_cfg, day)
    from backend.shared.helpers.date_time_utils import _parse_extra_trading_days
    if day in _parse_extra_trading_days():
        return MarketStatus(windows, EXTRA_DAY, inclusive_end=True)
    if day in (holidays or set()):
        evening = seg_cfg.get("evening_open_on_holidays") and day.weekday() < 5
        from backend.shared.helpers import market_times as mt
        cut = tuple((max(s, mt.MCX_EVENING_OPEN), e) for s, e in windows) if evening else ()
        return MarketStatus(cut, HOLIDAY, inclusive_end=True)
    return MarketStatus(windows if day.weekday() < 5 else (), DEFAULT, inclusive_end=True)


def open_overrides(now: datetime, segments: dict, fetch_holidays, fetch_special) -> "dict[str, bool]":
    """{exchange: open now} for every exchange whose answer comes from the rule
    override (per exchange: a date row may cover only some of a segment)."""
    out: dict[str, bool] = {}
    for code in _exchanges.EXCHANGES:
        cfg = segments.get(_exchanges.hours_group_for_exchange(code))
        if not cfg:
            continue
        try:
            holiday_exchange = cfg.get("holiday_exchange", "NSE")
            hit = rule_override(now.date(), code, cfg, holidays=fetch_holidays(holiday_exchange),
                                special=fetch_special(holiday_exchange))
        except Exception as e:  # noqa: BLE001
            logger.warning("market status override for %s failed: %s", code, e)
            continue
        if hit is not None:
            out[code.upper()] = hit.open_at(now.time())
    return out


def gate_keys(now: datetime, segments: dict, cds_cfg: "dict | None") -> dict:
    """Order-gate context keys, present only when they change an answer."""
    from backend.brokers.broker_apis import fetch_holidays, fetch_special_sessions
    cfgs = {**(segments or {}), **({"currency": cds_cfg} if cds_cfg else {})}
    out: dict = {}
    overrides = open_overrides(now, cfgs, fetch_holidays, fetch_special_sessions)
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
