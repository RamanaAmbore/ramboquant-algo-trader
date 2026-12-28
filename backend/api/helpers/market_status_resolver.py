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
from types import SimpleNamespace

from backend.shared import exchanges as _exchanges
from backend.shared.helpers import derivatives_hours as _dh
from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger(__name__)

SCHEDULE, SPECIAL, EXTRA_DAY, HOLIDAY, DEFAULT = (
    "schedule", "special_session", "extra_trading_day", "holiday", "default")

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


def connectivity_verdict(exchanges, now: datetime, hours: tuple = ()) -> "bool | None":
    """For the gate-hour pollers (connectivity, from 08:00, not clamped to the
    trading open): True if a date row has one of *exchanges* open now; False if
    date rows close all of them for the day; None = the existing check decides."""
    codes = [e for e in exchanges if _exchanges.hours_group_for_exchange(e) != "currency"]
    hits = [override(now.date(), e, time.min) for e in codes]
    if any(h is not None and h.open_at(now.time()) for h in hits):
        return True
    if hits and all(h is not None and not h.windows for h in hits):
        return False
    if hours and all(h is None for h in hits) and _extra_day_only(codes, now.date()):
        return hours[0] <= now.time() <= hours[1]
    return None


def specials_on(exchange: str, day: date) -> list:
    """Special-session rows of the exchange's holiday calendar for *day* (the
    reader only returns today's rows, and [] on a cold cache)."""
    from backend.brokers.broker_apis import fetch_special_sessions
    try:
        rows = fetch_special_sessions("MCX" if gate_of(exchange) == "MCX" else "NSE")
        return [s for s in (rows or []) if s.get("date") == day]
    except Exception as e:  # noqa: BLE001
        logger.warning("special sessions for %s unavailable: %s", exchange, e)
        return []


def _is_extra_day(day: date) -> bool:
    from backend.shared.helpers.date_time_utils import _parse_extra_trading_days
    return day in _parse_extra_trading_days()


def _extra_day_only(codes: list, day: date) -> bool:
    return _is_extra_day(day) and not any(specials_on(e, day) for e in codes)


def clock_override(exchange: str, now: datetime, hours) -> "bool | None":
    """For the schedule-row clock: False for a closing date row, else (no date
    row) the special session's or extra day's answer; None = the rows decide.
    *hours* are the windows an extra trading day keeps."""
    day, t = now.date(), now.time().replace(second=0, microsecond=0)
    if _closed_by_listing(day, exchange):
        return False
    if gate_of(exchange) is None or date_rows(day, exchange):
        return None
    special = specials_on(exchange, day)
    if special:
        return any(s["start"] <= t < s["end"] for s in special)
    if hours and _is_extra_day(day):
        return any(o <= t < c for o, c in hours)
    return None


def ec_override(exchange: str) -> "bool | None":
    """``clock_override`` for the exchange_clock predicates, now."""
    from backend.api.helpers import exchange_clock as ec
    gate = ec._exchange_to_gate(exchange)
    key = _dh.HOURS_KEY.get(_exchanges.hours_group_for_exchange(exchange))
    if key:  # currency and F&O keep their own config hours
        from backend.shared.helpers.utils import config
        cfg = config.get(key, None)
        hours = _default_windows(cfg, ec._now_ist().date()) if cfg else ()
    else:
        hours = [(r.open_time, r.close_time) for r in ec._CACHE
                 if r.gate == gate and getattr(r, "date", None) is None
                 and getattr(r, "open_time", None) and getattr(r, "close_time", None)]
    return clock_override(exchange, ec._now_ist(), hours)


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


def level2_rows(gate: str, day: date, default_rows: list) -> list:
    """Session rows for a gate the calendar shows closed but a special session or
    extra trading day opens (no date row), shaped like the default rows."""
    code = "MCX" if gate.upper() == "MCX" else "NSE"
    if not default_rows or date_rows(day, code) or _closed_by_listing(day, code):
        return []
    from backend.api.helpers.fo_close import extend_rows
    base = extend_rows(default_rows[:1])[0]
    special = [(s["start"], s["end"]) for s in specials_on(code, day) if s["start"] < s["end"]]
    if not special and not (_extra_day_only([code], day)):
        return []
    fields = ("gate", "exchanges", "snapshot_time", "snapshot_reset_time", "session_name")
    return [SimpleNamespace(date=day, is_open=True, open_time=o, close_time=c,
                            **{f: getattr(base, f, None) for f in fields})
            for o, c in (special or [(base.open_time, base.close_time)])]


def session_close(rows: list, exchange: str, day: date) -> "time | None":
    """Teardown time of a gate's session: the first row's close (date rows: the
    latest), pushed later by a special session that ends after it."""
    dated = [r.close_time for r in rows if getattr(r, "date", None) == day and r.close_time]
    close = max(dated) if dated else (rows[0].close_time if rows else None)
    if close is None:  # weekend or holiday that a special session / extra day opens
        from backend.api.helpers import exchange_clock as ec
        gate = "MCX" if gate_of(exchange) == "MCX" else "NON-MCX"
        opened = level2_rows(gate, day, [r for r in ec._CACHE if getattr(r, "gate", None) == gate
                                         and getattr(r, "date", None) is None])
        return max((r.close_time for r in opened), default=None)
    return max([close] + [s["end"] for s in specials_on(exchange, day) if s["start"] < s["end"]])


def close_override(exchange: str, day: date) -> "time | None":
    """Close time a date row or special session gives *day*; None = keep the
    default (also for a closed day: callers need a close for their arithmetic)."""
    if gate_of(exchange) is None:
        return None
    hit = override(day, exchange, time.min)
    if hit is not None:
        return hit.close_time
    ends = [s["end"] for s in specials_on(exchange, day) if s["start"] < s["end"]]
    return max(ends) if ends else None


def day_override(day: date, exchange: str) -> "bool | None":
    """Does *exchange* trade at all on *day*, as far as date rows and special
    sessions say; None = the calendar decides."""
    hit = override(day, exchange, time.min)
    if hit is not None:
        return bool(hit.windows)
    special = specials_on(exchange, day)
    return any(s["start"] < s["end"] for s in special) if special else None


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


async def warm_specials() -> None:
    """Warm the special-session cache so the sync readers above see it."""
    from backend.brokers import broker_apis
    for exch in ("NSE", "MCX"):
        try:
            await broker_apis.fetch_special_sessions_async(exch)
        except Exception as e:  # noqa: BLE001
            logger.warning("special sessions warm for %s failed: %s", exch, e)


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
    """For pollers (levels 1 and 2): True if a date row, special session or extra
    day opens any of *exchanges* now; False if those close every one; None otherwise."""
    from backend.shared.helpers.utils import config
    segments = config.get("market_segments", {}) or {}
    hits = []
    for exch in exchanges:
        cfg = _dh.cfg_for_group(_exchanges.hours_group_for_exchange(exch), segments)
        if not cfg:
            hits.append(None)
            continue
        windows = _default_windows(cfg, now.date())
        hit = override(now.date(), exch, windows[0][0])
        hits.append(clock_override(exch, now, windows) if hit is None
                    else hit.open_at(now.time()))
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
        cfg = _dh.cfg_for_group(_exchanges.hours_group_for_exchange(code), segments)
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
