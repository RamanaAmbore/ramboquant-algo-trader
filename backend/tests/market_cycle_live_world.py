"""The `0530-all-start` bodies over a real (SQLite file) database: only network fetches, the
DB engine and the sends are replaced. A `World` is one durable state (the DB file and
the run table); `boot()` starts a new process over it. `arm()` kills or parks the body
at its n-th commit boundary (before / after each session commit inside a task)."""
import asyncio
import copy
import copy
import logging
import shutil
import sys
from collections import Counter
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch

from sqlalchemy import event, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.pool import NullPool

from backend.api.algo.market_cycle_types import OPEN
from backend.api import cache, database, models
from backend.api.algo import market_cycle as cyc
from backend.api.algo import market_cycle_calendar as cal
from backend.api.background_tasks import holiday_calendar as hc
from backend.api.background_tasks import market_backup_alert, market_content, session_cycle  # noqa: F401
# imported before any patching, so no module binds the test clock at first import
from backend.api.algo import actions_live  # noqa: F401
from backend.api.persistence import ohlcv_store  # noqa: F401
from backend.api.routes import instruments  # noqa: F401
from backend.api.models_market_history import MarketOutlookHistory, MarketReportHistory
from backend.api.routes import market, news, watchlist, ws  # noqa: F401
from backend.shared.helpers import alert_utils, date_time_utils, genai_api, settings
from backend.tests.market_cycle_helpers import (
    DAY, Clock, MemoryStore, make_engine, sync_patchers, when)

CLOCK = Clock(when(5))
TABLES = [m.__table__ for m in (models.Setting, models.Agent, models.MarketReport,
                                models.MarketOutlook, models.NewsHeadline,
                                MarketReportHistory, MarketOutlookHistory,
                                models.AlgoOrder)]      # the 08:00 draft sweep reads it


@compiles(JSONB, "sqlite")
def _jsonb(type_, compiler, **kw):
    return "JSON"


def _stamp(mapper, conn, row):
    row.generated_at = CLOCK.now.astimezone(timezone.utc)


def _aware(row, *_):
    """SQLite drops the zone; every stored stamp is UTC."""
    for name in ("generated_at", "published_at"):
        v = row.__dict__.get(name)
        if v is not None and v.tzinfo is None:
            row.__dict__[name] = v.replace(tzinfo=timezone.utc)


_HOOKS = [(m, e, f) for m in (models.MarketReport, models.MarketOutlook)
          for e, f in (("before_insert", _stamp), ("before_update", _stamp))]
_HOOKS += [(m, e, _aware) for m in (models.MarketReport, models.MarketOutlook, models.NewsHeadline)
           for e in ("load", "refresh")]


class Killed(BaseException):
    """The process died: nothing in the body may catch or record it."""


class Outside:
    """The network and the recipients. Survives every restart."""

    def __init__(self, *, ai=lambda: True, quota=False):
        self.ai, self.quota = ai, quota
        self.fetches, self.sends = Counter(), Counter()

    def fetch_market(self, backup_context=None):
        from backend.api.schemas import MarketResponse
        self.fetches["market"] += 1
        if not self.ai():
            genai_api._LAST_FAILURE["kind"] = "quota_exhausted" if self.quota else "other"
            return None
        return MarketResponse(content="AI report", cycle_date=str(CLOCK.now.date()),
                              refreshed_at="now", generated_by="ai")

    def fetch_outlook(self, *a, **k):
        self.fetches["outlook"] += 1
        if not self.ai():
            genai_api._LAST_FAILURE["kind"] = "quota_exhausted" if self.quota else "other"
            return None
        return "AI outlook"

    def fetch_rss(self):
        self.fetches["news"] += 1
        at = datetime.now(timezone.utc) - timedelta(hours=1)
        return [(at, {"link": "https://x.test/a", "title": "Index closes higher on bank earnings",
                      "source": "x", "published_at": at, "timestamp_display": "t"})]


class _Sends(logging.Handler):
    def __init__(self, outside):
        super().__init__(logging.INFO)
        self.outside = outside

    def emit(self, record):
        name = getattr(record, "alert_event", None)
        if name:
            self.outside.sends[name] += 1


class World:
    def __init__(self, path, outside=None):
        self.path, self.outside = path, outside or Outside()
        self.rows, self.alerted, self.eng = {}, Counter(), None
        self.mode, self.kill_at, self.boundary = None, None, 0

    async def __aenter__(self):
        engine = create_async_engine(f"sqlite+aiosqlite:///{self.path}", poolclass=NullPool)
        if not self.path.exists():
            async with engine.begin() as c:
                for t in TABLES:
                    await c.run_sync(t.create)
        world = self
        event.listen(engine.sync_engine, "connect",
                     lambda c, _: c.cursor().execute("PRAGMA synchronous=OFF"))

        class Session(AsyncSession):
            async def __aenter__(self):
                world._alive()
                return await super().__aenter__()

            async def commit(self):
                await world._edge()
                await super().commit()
                await world._edge()

        self.factory = async_sessionmaker(engine, class_=Session, expire_on_commit=False)
        self._start_patches()
        self.patches += [patch.dict(settings._CACHE), patch.dict(cache._store),
                         patch.dict(genai_api._LAST_FAILURE),
                         patch.dict(market_content._GIVEUP_SENT)]
        for p in self.patches[-4:]:
            p.start()
        for m, e, f in _HOOKS:
            event.listen(m, e, f)
        return self

    async def __aexit__(self, *a):
        if self.eng:
            await self.eng.cancel_all()
        for m, e, f in _HOOKS:
            event.remove(m, e, f)
        for p in reversed(self.patches):
            p.stop()
        for log, h, level in self.logs:
            log.removeHandler(h)
            log.setLevel(level)

    def _start_patches(self):
        o, ba = self.outside, "backend.brokers.broker_apis."
        P = patch.object
        ps = [P(database, "async_session", self.factory), P(news, "async_session", self.factory)]
        ps += [P(m, "timestamp_indian", CLOCK) for n, m in list(sys.modules.items())
               if n.startswith("backend.") and hasattr(m, "timestamp_indian")]
        ps += [
            # network
            P(market, "fetch_fresh", o.fetch_market),
            P(genai_api, "get_market_outlook", o.fetch_outlook),
            P(news, "_fetch_rss", o.fetch_rss),
            patch(ba + "_fetch_holidays_from_nse", lambda e: {DAY + timedelta(days=30)}),
            patch(ba + "fetch_holidays", lambda e: set()),
            patch(ba + "fetch_special_sessions_async", AsyncMock(return_value=[])),
            patch(ba + "_fetch_mcx_evening_closed_dates", MagicMock(return_value=set())),
            P(hc.exchange_clock, "load_today_open_time", AsyncMock()),
            P(hc, "_resolve_market_status_today", AsyncMock()),
            P(hc, "conn_service_enabled", return_value=True),
            # PostgreSQL-only SQL and other stores
            patch(ba + "_upsert_market_holidays_coro", AsyncMock(return_value=1)),
            patch(ba + "_mirror_to_holidays_store", MagicMock()),
            patch(ba + "_read_market_holidays_async", AsyncMock(return_value=set())),
            patch(ba + "_upsert_mcx_evening_closed_sessions_coro", AsyncMock(return_value=0)),
            patch(ba + "_sync_mcx_dst_close_time_coro", AsyncMock()),
            patch(ba + "warm_special_sessions_cache", AsyncMock()),
            patch("backend.api.helpers.mcx_full_holidays.refresh", AsyncMock()),
            patch("backend.api.helpers.mcx_schedule_assert.check_mcx_schedule_row", MagicMock()),
            patch("backend.api.helpers.special_session_reminder.check_special_session_coverage",
                  AsyncMock()),
            patch("backend.api.persistence.ohlcv_store.get_or_fetch_daily", AsyncMock(
                return_value=[{"close": 100.0, "date": "d1"}, {"close": 101.0, "date": "d2"}])),
            P(watchlist, "_load_latest_movers_snapshot", AsyncMock(return_value=None)),
            # sends, environment
            P(ws, "broadcast", MagicMock()),
            P(news, "is_enabled", return_value=True),
            *sync_patchers(),               # the P&L chain
            P(cyc, "_is_prod", return_value=True),
            patch("backend.shared.helpers.utils.is_engine_idle", return_value=False),
            P(cal, "refresh_schedule", AsyncMock()),
            P(cal, "market_day", AsyncMock(return_value=OPEN)),     # 0800-all-open runs
            # one body at a time: SQLite has a single writer, PostgreSQL does not
            P(cyc, "MAX_CONCURRENT", 1),
            P(cyc.mlog, "log_transition"),
            P(cyc.mlog, "alert", lambda row, **k: self.alerted.update([row.task])),
        ]
        self.patches = ps
        for p in ps:
            p.start()
        sends, self.logs = _Sends(o), []
        for log in (market_content.logger, alert_utils._DISPATCH_LOGGER):
            log = getattr(log, "logger", log)
            self.logs.append((log, sends, log.level))
            log.addHandler(sends)
            log.setLevel(logging.INFO)

    # -- process lifecycle ------------------------------------------------------
    async def boot(self):
        """A new process: empty memory, caches loaded from the DB."""
        self.mode, self.kill_at, self.boundary = None, None, 0
        settings._CACHE.clear()
        cache._store.clear()
        genai_api._LAST_FAILURE["kind"] = None
        market_content._GIVEUP_SENT.clear()
        async with self.factory() as s:
            for r in (await s.execute(select(models.Setting))).scalars():
                settings._CACHE[r.key] = r.value
        store = MemoryStore(CLOCK)
        store.rows = self.rows
        cycle = copy.copy(cyc.engine().cycle)     # the close-price (#141) and maintenance
        cycle.tasks = {k: t for k, t in cycle.tasks.items()     # (#136) and session (#134)
                       if not k.startswith("price_") and t.stage != "0200-all-maint"
                       and not t.slotless}                      # tasks have their own
        self.eng = make_engine(cycle, clock=CLOCK, store=store)
        return self.eng

    async def tick(self, now, *, boot=False, passes=12, arm=None):
        """Reconcile at `now` until nothing more starts, or until the armed kill."""
        CLOCK.now = now
        if boot:
            await self.boot()
            if arm:
                self.arm(*arm)
            await self.eng.self_heal(now)
            await self._drain()
        for _ in range(passes):
            if (self.mode and self.parked.is_set()) or not await self.eng.reconcile(now):
                return
            await self._drain()

    async def _drain(self):
        while live := [self.eng.handles[k] for k in self.eng._live()]:
            stop = asyncio.ensure_future(self.parked.wait()) if self.mode else None
            done, _ = await asyncio.wait(live + ([stop] if stop else []),
                                         return_when=asyncio.FIRST_COMPLETED)
            if stop:
                stop.cancel()
                if stop in done:
                    return
            for t in done:
                if t is not stop and not t.cancelled() and isinstance(t.exception(), Killed):
                    return

    # -- kill -------------------------------------------------------------------
    def arm(self, mode, at_boundary):
        self.mode, self.kill_at, self.boundary = mode, at_boundary, 0
        self.parked, self.dead, self.hit = asyncio.Event(), False, None

    def _alive(self):
        task = asyncio.current_task()
        if self.mode == "hard" and self.dead and task.get_name().startswith("market-cycle-"):
            raise Killed()

    async def _edge(self):
        task = asyncio.current_task()
        if not task.get_name().startswith("market-cycle-"):
            return
        self._alive()
        self.boundary += 1
        if self.mode and self.boundary == self.kill_at:
            self.hit = task.get_name()[len("market-cycle-"):]
            if self.mode == "hard":
                self.dead = True
                self.parked.set()
                raise Killed()
            self.parked.set()
            await asyncio.Event().wait()

    async def kill(self):
        """Graceful: the real shutdown cancel. Hard: nothing more is written and the
        row stays `running`."""
        if self.mode == "hard" and self.parked.is_set():
            async def gone(*a, **k):
                raise Killed()
            self.eng.store.update = gone
            self.dead = True
        self.mode = None
        await self.eng.cancel_all()

    # -- state ------------------------------------------------------------------
    def snapshot(self, path):
        """A frozen copy of the durable state, to restart from later."""
        shutil.copy(self.path, path)
        outside = copy.copy(self.outside)
        outside.fetches, outside.sends = Counter(outside.fetches), Counter(outside.sends)
        other = World(path, outside)
        other.rows = {k: copy.copy(r) for k, r in self.rows.items()}
        other.alerted = Counter(self.alerted)
        return other

    async def content(self):
        """What the public pages would serve."""
        async with self.factory() as s:
            m = await s.get(models.MarketReport, 1)
            o = await s.get(models.MarketOutlook, 1)
            n = (await s.execute(select(models.NewsHeadline))).scalars().all()
            marks = {r.key: r.value for r in (await s.execute(select(models.Setting))).scalars()}
        return {"market": m and m.generated_by, "outlook": o and o.content, "news": len(n),
                "calendar": marks.get(hc._MARKER_KEY) == DAY.isoformat()}

    async def marked(self, name):
        async with self.factory() as s:
            return (await s.execute(select(models.Setting.value).where(
                models.Setting.key == f"task_markers.{name}"))).scalar_one_or_none()

    def status(self):
        return {k: r.status for (d, k), r in self.rows.items() if d == DAY}
