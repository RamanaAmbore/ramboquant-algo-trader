"""The ONE writer of `exchange_schedule` date rows (#98).

A special or changed trading session is a date row and nothing else: an open row
gives the hours, a closed row closes the day. The admin page, the NSE holiday
feed and the one-time migration of the two retired stores all write through
here; every reader reads the schedule.
"""
from __future__ import annotations

from datetime import date, time

from backend.shared.helpers import market_times as mt
from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger(__name__)

FEED_SOURCE = "nse_auto"
_FEED_REASON = "MCX evening session closed (NSE holiday feed)"
_OLD_SETTING = "market.extra_trading_days"
_GATES_OF_OLD_KEY = {"NSE": ("NON-MCX", "CURRENCY"), "MCX": ("MCX",)}


def _gate_exchanges(gate: str) -> list:
    """The registry's exchanges of a gate, for a gate with no default row."""
    from backend.api.helpers.market_status_resolver import gate_of
    from backend.shared.exchanges import EXCHANGES
    return [e for e in EXCHANGES if gate_of(e) == gate]


def _is_pin(row) -> bool:
    return (row.source == "system" and bool(row.is_open)
            and str(row.reason or "").startswith("pinned:"))


async def supersede(session, gate: str, day: "date | None", session_name: str,
                    source: str, keep_id: "int | None" = None) -> bool:
    """Apply the precedence between rows of one gate and date before a write.

    An operator's row replaces the feed's closure (a closed row would otherwise
    beat the operator's open window) and the today-pin of its session name; the
    feed never writes over an operator's row. Returns False = do not write."""
    if day is None:
        return True
    from sqlalchemy import select
    from backend.api.models import ExchangeSchedule
    found = (await session.execute(select(ExchangeSchedule).where(
        ExchangeSchedule.gate == gate, ExchangeSchedule.date == day))).scalars().all()
    others = [r for r in found if keep_id is None or r.id != keep_id]
    if source == FEED_SOURCE:
        return not any(r.source != FEED_SOURCE and not _is_pin(r) for r in others)
    dropped = [r for r in others if r.source == FEED_SOURCE
               or (_is_pin(r) and r.session_name == session_name)]
    for r in dropped:
        await session.delete(r)
    if dropped:
        await session.flush()
    return True


async def write_row(session, row) -> bool:
    """Add one `ExchangeSchedule` row under the precedence of `supersede`."""
    if not _is_pin(row) and not await supersede(
            session, row.gate, row.date, row.session_name, row.source):
        return False
    session.add(row)
    return True


async def invalidate_caches() -> None:
    """A schedule write reaches every in-process reader at once."""
    from backend.api.background_tasks import market_status
    from backend.api.helpers import exchange_clock
    exchange_clock._cache_loaded_at = 0.0  # type: ignore[attr-defined]
    await exchange_clock.refresh()
    market_status._MARKET_STATUS_CACHE_DATE = None


async def sync_evening_closed(dates: set) -> int:
    """Reconcile the feed's closed MCX days into the schedule.

    *dates* must come from a successful fetch. An empty weekday set while feed
    rows exist is treated as a bad reply (nothing is removed). Only feed rows
    dated today or later are ever removed. Returns the weekday dates offered."""
    from sqlalchemy import select
    from backend.api.database import async_session
    from backend.api.models import ExchangeSchedule
    from backend.shared.helpers.date_time_utils import mcx_close_time, timestamp_indian
    closed = {d for d in dates if d.weekday() < 5}
    today = timestamp_indian().date()
    async with async_session() as s:
        mine = (await s.execute(select(ExchangeSchedule).where(
            ExchangeSchedule.gate == "MCX", ExchangeSchedule.source == FEED_SOURCE,
        ))).scalars().all()
        ahead = [r for r in mine if r.date >= today]
        if not closed and ahead:
            logger.warning(
                "[MCX-EVENING-CLOSED] refusing to reconcile: fresh weekday closed-set is "
                "empty but %d feed row(s) exist", len(ahead))
        else:
            for r in ahead:
                if r.date not in closed:
                    await s.delete(r)
                    logger.info("[MCX-EVENING-CLOSED] %s no longer closed in the feed", r.date)
        default = (await s.execute(select(ExchangeSchedule).where(
            ExchangeSchedule.gate == "MCX", ExchangeSchedule.date.is_(None),
        ))).scalars().first()
        exchanges = list(default.exchanges) if default else _gate_exchanges("MCX")
        for day in sorted(closed - {r.date for r in mine}):
            await write_row(s, ExchangeSchedule(
                gate="MCX", exchanges=exchanges, date=day, session_name="holiday_feed",
                is_open=False, close_time=mcx_close_time(day), snapshot_reset_time=mt.SESSION_RESET,
                reason=_FEED_REASON, source=FEED_SOURCE))
        await s.commit()
    await invalidate_caches()
    return len(closed)


# ── one-time move of the two retired stores into date rows ──────────────────

def _gate_row(gate: str, day: date, defaults: dict, session_name: str, *,
              open_time, close_time, reason: str, source: str) -> dict:
    base = defaults.get(gate) or {}
    exchanges = list(base.get("exchanges") or _gate_exchanges(gate))
    if gate == "NON-MCX":  # CDS/BCD answer from their own CURRENCY row
        exchanges = [e for e in exchanges if e not in _gate_exchanges("CURRENCY")]
    return {"gate": gate, "exchanges": exchanges, "date": day, "session_name": session_name,
            "is_open": open_time is not None, "open_time": open_time, "close_time": close_time,
            "snapshot_reset_time": base.get("snapshot_reset_time") or mt.SESSION_RESET,
            "reason": (reason or ("Special closure" if open_time is None else "Special session"))[:200], "source": source}


def _usual_close(gate: str, day: date, defaults: dict):
    from backend.shared.helpers.date_time_utils import mcx_close_time
    if gate == "MCX":  # by the US DST rule, never the stored default
        return mcx_close_time(day)
    return (defaults.get(gate) or {}).get("close_time")


def _special_rows(specials: list, defaults: dict, taken: set) -> list:
    by_day: dict = {}
    for s in specials:
        for gate in _GATES_OF_OLD_KEY.get(str(s["exchange"]).upper(), ()):
            if (gate, s["date"]) not in taken:
                by_day.setdefault((gate, s["date"]), []).append(s)
    out = []
    for (gate, day), found in sorted(by_day.items()):
        windows = sorted((s for s in found if s["start_time"] < s["end_time"]),
                         key=lambda s: s["start_time"])
        if not windows:  # zero-width = closed all day
            source = FEED_SOURCE if found[0].get("source") == FEED_SOURCE else "operator"
            name = "holiday_feed" if source == FEED_SOURCE else "special"
            # a closed row keeps the usual close: the day-end teardown still runs on it
            out.append(_gate_row(gate, day, defaults, name, open_time=None,
                                 close_time=_usual_close(gate, day, defaults),
                                 reason=found[0].get("reason"), source=source))
        for n, s in enumerate(windows, 1):
            out.append(_gate_row(
                gate, day, defaults, "special" if n == 1 else f"special_{n}",
                open_time=s["start_time"], close_time=s["end_time"],
                reason=s.get("reason"), source="operator"))
    return out


def _extra_day_rows(days: set, defaults: dict, taken: set) -> list:
    from backend.shared.helpers.date_time_utils import mcx_close_time
    from backend.shared.helpers.utils import config
    out = []
    for day in sorted(days):
        currency = mt.segment_hours(config.get("currency_hours", None) or {})[1]
        closes = {"NON-MCX": mt.NSE_CLOSE, "MCX": mcx_close_time(day), "CURRENCY": currency}
        for gate, close in closes.items():
            if (gate, day) in taken:
                continue
            base = defaults.get(gate) or {}
            if gate != "MCX":  # MCX closes by the US DST rule, never the stored default
                close = base.get("close_time") or close
            out.append(_gate_row(
                gate, day, defaults, "extra_day", open_time=base.get("open_time") or mt.SESSION_RESET,
                close_time=close, reason="Extra trading day", source="operator"))
    return out


def plan_migration(specials: list, csv_days: set, defaults: dict, taken: set) -> list:
    """Date rows that keep today's answers. A gate and date that already has a
    date row keeps it; a special session wins over a CSV day."""
    rows = _special_rows(specials, defaults, taken)
    return rows + _extra_day_rows(csv_days, defaults, taken | {(r["gate"], r["date"]) for r in rows})


def _parse_days(raw: str) -> set:
    out = set()
    for part in filter(None, (p.strip() for p in (raw or "").split(","))):
        try:
            out.add(date.fromisoformat(part))
        except ValueError:
            logger.warning("%s: invalid date %r not migrated", _OLD_SETTING, part)
    return out


async def migrate_old_stores(conn) -> None:
    """Move (not copy, so a deleted row never returns) both retired stores into
    `exchange_schedule`. The old table stays, empty: conn_service processes of
    the previous release still query it until they restart."""
    from sqlalchemy import text
    specials: list = []
    if (await conn.execute(text("SELECT to_regclass('market_special_sessions')"))).scalar():
        found = await conn.execute(text("SELECT * FROM market_special_sessions"))
        specials = [dict(r) for r in found.mappings().all()]
    raw = (await conn.execute(text("SELECT value FROM settings WHERE key = :k"),
                              {"k": _OLD_SETTING})).scalar()
    if specials or raw:
        defaults = {r["gate"]: dict(r) for r in (await conn.execute(text(
            "SELECT gate, exchanges, open_time, close_time, snapshot_reset_time "
            "FROM exchange_schedule WHERE date IS NULL AND session_name = 'regular'"
        ))).mappings().all()}
        taken = {(r[0], r[1]) for r in (await conn.execute(text(
            "SELECT gate, date FROM exchange_schedule WHERE date IS NOT NULL AND NOT "
            "(source = 'system' AND is_open AND COALESCE(reason, '') LIKE 'pinned:%')"
        ))).fetchall()}
        rows = plan_migration(specials, _parse_days(raw or ""), defaults, taken)
        for row in rows:
            await conn.execute(text(
                "INSERT INTO exchange_schedule (gate, exchanges, date, session_name, is_open, "
                "open_time, close_time, snapshot_reset_time, reason, source) VALUES "
                "(:gate, :exchanges, :date, :session_name, :is_open, :open_time, :close_time, "
                ":snapshot_reset_time, :reason, :source) ON CONFLICT ON CONSTRAINT "
                "uq_exchange_schedule_gate_date_session DO NOTHING"), row)
        logger.info("[SCHEDULE-MIGRATE] %d special row(s) and setting %r -> %d date row(s)",
                    len(specials), raw or "", len(rows))
    if specials:
        await conn.execute(text("DELETE FROM market_special_sessions"))
    await conn.execute(text("DELETE FROM settings WHERE key = :k"), {"k": _OLD_SETTING})
