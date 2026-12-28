"""Shared world of the #141 tests: SQLite tables, a fake exchange calendar, a fake broker
and an injected clock. Real store, session and capture code runs on them.

Calendar: Fri 2026-12-18 session, Sat/Sun closed, Mon 2026-12-21 open (NSE can be made a
holiday, MCX then trades its evening from 17:00)."""
from __future__ import annotations

from datetime import date, datetime, time
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from backend.api.algo import market_cycle_calendar as cal
from backend.api.algo import price_capture as pc
from backend.api.algo import price_session as ps
from backend.api.algo.market_cycle_types import CLOSED, OPEN, Hours
from backend.api.models import DailyBook, MoversSnapshot, Watchlist, WatchlistItem
from backend.api.models_price_snapshot import PriceSnapshot
from backend.api.persistence import price_snapshot_store as store

IST = ZoneInfo("Asia/Kolkata")
THU, FRI, SAT, SUN, MON, TUE = (date(2026, 12, d) for d in (17, 18, 19, 20, 21, 22))
_HOURS = {"NSE": (time(9, 15), time(15, 30)), "NFO": (time(9, 15), time(15, 45)),
          "CDS": (time(9, 0), time(17, 0)),
          "MCX": (time(9, 0), time(23, 30))}


def at(d: date, h: int, m: int = 0) -> datetime:
    return datetime(d.year, d.month, d.day, h, m, tzinfo=IST)


class World:
    def __init__(self):
        self.now = at(FRI, 16)
        self.holidays: set = set()            # (market, date)
        self.hours: dict = {}                 # (market, date) -> (open, close)
        self.quotes: dict = {}                # "EXCH:SYM" -> last_price
        self.asked: list = []
        self.fail = False
        self.accounts = ["A1"]
        self.book_writes: list = []
        self.on_quote = None

    def quote(self, keys):
        self.asked.append(list(keys))
        if self.on_quote:
            self.on_quote()
        if self.fail:
            raise ConnectionError("broker down")
        return {k: {"last_price": self.quotes.get(k, 0)} for k in keys}

    async def market_day(self, d, market):
        calendar = "NSE" if market == "NFO" else market      # F&O follows the NSE calendar
        if d.weekday() >= 5 or (calendar, d) in self.holidays and market != "MCX":
            return CLOSED
        return OPEN

    def market_hours(self, d, market, *, regular=False):
        o, c = self.hours.get((market, d), _HOURS[market])
        if market == "MCX" and ("MCX", d) in self.holidays:
            o = time(17, 0)
        return Hours(o, c, "default")

    async def sql(self, query, **params):
        async with self.factory() as s:
            result = await s.execute(text(query), params)
            rows = result.all() if result.returns_rows else []
            await s.commit()
        return rows

    async def price(self, symbol, session=FRI):
        rows = await self.sql("SELECT price, settled FROM price_snapshot "
                              "WHERE symbol=:s AND session_date=:d", s=symbol, d=session)
        return (None if rows[0][0] is None else float(rows[0][0])) if rows else "absent"

    async def watch(self, *pairs):
        async with self.factory() as s:
            for exchange, symbol in pairs:
                s.add(WatchlistItem(watchlist_id=1, exchange=exchange, tradingsymbol=symbol))
            await s.commit()

    async def book(self, symbol, *, exchange="NSE", account="A1", session=FRI, ltp=None,
                   qty=5, kind="positions", captured=None):
        async with self.factory() as s:
            s.add(DailyBook(date=session, account=account, segment="equity", kind=kind,
                            symbol=symbol, exchange=exchange, qty=qty, ltp=ltp,
                            total_pnl=11, captured_at=captured or at(session, 15, 45)))
            await s.commit()


@pytest.fixture
async def world(tmp_path, monkeypatch):
    w = World()
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/p.db")
    async with engine.begin() as c:
        for model in (PriceSnapshot, DailyBook, Watchlist, WatchlistItem, MoversSnapshot):
            await c.run_sync(model.__table__.create)
    w.factory = async_sessionmaker(engine, expire_on_commit=False)
    for module in (pc, store):
        monkeypatch.setattr(module, "async_session", w.factory)
    monkeypatch.setattr(cal, "market_day", w.market_day)
    monkeypatch.setattr(cal, "hours", w.market_hours)
    monkeypatch.setattr(ps, "calendar", cal)
    monkeypatch.setattr(pc, "clock", lambda: w.now)
    from backend.api.algo import market_lifecycle
    monkeypatch.setattr(market_lifecycle, "_settled_offset_minutes", lambda: 15)

    from backend.brokers import registry
    broker = SimpleNamespace(quote=w.quote)
    monkeypatch.setattr(registry, "get_market_data_broker", lambda: broker)
    monkeypatch.setattr(registry, "all_brokers",
                        lambda: [SimpleNamespace(account=a) for a in w.accounts])

    async def movers_row(session):
        return SimpleNamespace(payload_json="[]")
    w.real_movers_row = pc.movers_row_of
    monkeypatch.setattr(pc, "movers_row_of", movers_row)

    from backend.api.algo import daily_snapshot

    async def snapshot_daily_book(**kw):
        w.book_writes.append(kw)
        return {"errors": []}
    monkeypatch.setattr(daily_snapshot, "snapshot_daily_book", snapshot_daily_book)
    yield w
    await engine.dispose()
