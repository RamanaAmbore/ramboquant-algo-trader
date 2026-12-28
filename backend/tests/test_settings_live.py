"""#147: a saved setting takes effect in the running system. Saves go through the real
PATCH handler (`SettingsController.update`) against a fake settings table."""
import asyncio
import json
import logging
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest

from backend.api import cache
from backend.api.routes import settings as route
from backend.shared.helpers import ramboq_logger as rl
from backend.shared.helpers import settings, settings_live


def _row(key, value, value_type="int"):
    return SimpleNamespace(id=1, category=key.split(".")[0], key=key, value_type=value_type,
                           value=value, default_value=value, description="", schema=None,
                           units=None, updated_at=None)


class _Result:
    def __init__(self, rows):
        self.rows = rows

    def scalar_one_or_none(self):
        return self.rows[0] if self.rows else None

    def scalars(self):
        return SimpleNamespace(all=lambda: list(self.rows))


@pytest.fixture
def table(monkeypatch):
    """`table[key] = row` is the fake DB; the cache starts empty and is restored after."""
    rows: dict = {}

    class _Session:
        async def execute(self, stmt):
            wanted = stmt.compile().params
            hit = [rows[v] for v in wanted.values() if v in rows]
            return _Result(hit if wanted else list(rows.values()))

        async def commit(self):
            pass

        async def refresh(self, row):
            pass

    @asynccontextmanager
    async def session():
        yield _Session()

    monkeypatch.setattr(route, "async_session", session)
    monkeypatch.setattr("backend.api.database.async_session", session)
    before, overrides = dict(settings._CACHE), dict(settings._OVERRIDES)
    settings._CACHE.clear()
    settings._OVERRIDES.clear()
    yield rows
    settings._CACHE.clear()
    settings._CACHE.update(before)
    settings._OVERRIDES.clear()
    settings._OVERRIDES.update(overrides)


async def _patch(key, value):
    handler = route.SettingsController.update.fn
    return await handler(None, key=key, data=route.SettingPatch(value=value))


@pytest.mark.asyncio
async def test_next_read_sees_the_save(table):
    table["perf.window_minutes"] = _row("perf.window_minutes", "15")
    await settings.reload_cache()
    await _patch("perf.window_minutes", "40")
    assert settings.get_int("perf.window_minutes") == 40   # no yield to a background task


async def _settle():
    for _ in range(30):
        await asyncio.sleep(0)


@pytest.mark.asyncio
async def test_changed_key_restarts_exactly_its_service(table, monkeypatch):
    """Old code read the watchdog interval once and never again."""
    from backend.api import background
    from backend.api.background_tasks import order_tasks
    key = "orders.open_order_watchdog_seconds"
    table[key] = _row(key, "3600")
    table["polling.trade_fill_poll_seconds"] = _row("polling.trade_fill_poll_seconds", "300")
    await settings.reload_cache()
    starts, waits = {"watchdog": 0, "other": 0}, []
    real_wait = settings_live.wait_or_change

    async def spy(seconds, *prefixes, **kw):
        waits.append(seconds)
        return await real_wait(seconds, *prefixes, **kw)

    monkeypatch.setattr(settings_live, "wait_or_change", spy)

    async def watchdog():
        starts["watchdog"] += 1
        await order_tasks._task_open_order_watchdog()

    async def other():
        starts["other"] += 1
        seen = settings_live.started("bg-trade-fill-poll")
        await settings_live.idle("bg-trade-fill-poll", 300, seen)

    tasks = [asyncio.create_task(background._supervised(f, name=n))
             for n, f in (("w", watchdog), ("o", other))]
    await _settle()
    await _patch(key, "120")
    await _patch(key, "180")                               # rapid saves coalesce
    await _settle()
    for t in tasks:
        t.cancel()
    assert starts == {"watchdog": 2, "other": 1}
    assert waits[0] == 3600 and waits[-1] == 180


@pytest.mark.asyncio
async def test_save_during_a_pass_restarts_at_the_next_safe_point(table):
    key = "polling.trade_fill_poll_seconds"
    table[key] = _row(key, "20")
    await settings.reload_cache()
    seen = settings_live.started("bg-trade-fill-poll")
    await _patch(key, "60")                                # service is busy, not idle
    with pytest.raises(settings_live.ServiceRestart):
        await settings_live.idle("bg-trade-fill-poll", 3600, seen)


@pytest.mark.asyncio
async def test_wake_does_not_finish_a_longer_interval(table):
    key = "orders.open_order_watchdog_seconds"
    table[key] = _row(key, "600")
    await settings.reload_cache()
    task = asyncio.create_task(settings_live.sleep_interval(
        lambda: settings.get_int(key), key))
    await asyncio.sleep(0)
    await _patch(key, "900")
    await asyncio.sleep(0.01)
    assert not task.done()
    task.cancel()


@pytest.mark.asyncio
async def test_saved_log_level_applies_on_save_and_on_first_load(table):
    handler = rl.console_handler
    before = handler.level
    key = "logging.console_log_level"
    try:
        table[key] = _row(key, "ERROR", "enum")
        table[key].schema = {"enum": ["ERROR", "WARNING"]}
        await settings.reload_cache()                       # boot
        assert handler.level == logging.ERROR
        await _patch(key, "WARNING")
        assert handler.level == logging.WARNING
    finally:
        handler.setLevel(before)


@pytest.mark.asyncio
async def test_save_drops_every_cached_close_plan_and_tells_pages(table, monkeypatch):
    sent = []
    monkeypatch.setattr("backend.api.routes.ws.broadcast", sent.append)
    table["expiry.itm_buffer_pct"] = _row("expiry.itm_buffer_pct", "0.5", "float")
    cache.put("expiry_close_plan", 1, 300)
    cache.put("expiry_close_plan:NIFTY:2026-12-31", 1, 300)
    cache.put("positions", 1, 300)
    await _patch("expiry.itm_buffer_pct", "1.5")
    assert cache.peek("expiry_close_plan") is None
    assert cache.peek("expiry_close_plan:NIFTY:2026-12-31") is None
    assert cache.peek("positions") == 1
    assert json.loads(sent[-1]) == {"event": "settings_changed", "keys": ["expiry.itm_buffer_pct"]}
    cache.invalidate("positions")


@pytest.mark.asyncio
async def test_external_change_is_picked_up_by_the_periodic_reload(table):
    table["perf.window_minutes"] = _row("perf.window_minutes", "15")
    await settings.reload_cache()
    table["perf.window_minutes"].value = "55"               # written by another process
    task = asyncio.create_task(settings_live.reload_forever(every=0.01))
    await asyncio.sleep(0.05)
    task.cancel()
    assert settings.get_int("perf.window_minutes") == 55


@pytest.mark.asyncio
async def test_slow_reload_cannot_undo_a_save(table, monkeypatch):
    table["perf.window_minutes"] = _row("perf.window_minutes", "15")
    await settings.reload_cache()
    gate, stale = asyncio.Event(), [_row("perf.window_minutes", "15")]

    class _Slow:
        async def execute(self, stmt):
            await gate.wait()
            return _Result(stale)

    @asynccontextmanager
    async def slow():
        yield _Slow()

    monkeypatch.setattr("backend.api.database.async_session", slow)
    reload_task = asyncio.create_task(settings.reload_cache())
    await asyncio.sleep(0)
    save = asyncio.create_task(settings.apply_saved("perf.window_minutes", "40"))
    await asyncio.sleep(0)
    gate.set()
    await asyncio.gather(reload_task, save)
    assert settings.get_int("perf.window_minutes") == 40


@pytest.mark.asyncio
async def test_sim_override_survives_reload_and_reverts_to_newest_value(table):
    from backend.api.algo.sim.sim_moves import SimMovesMixin as _M  # noqa: F401
    table["perf.window_minutes"] = _row("perf.window_minutes", "15")
    await settings.reload_cache()
    settings.set_override("perf.window_minutes", "1")
    await _patch("perf.window_minutes", "40")
    await settings.reload_cache()
    assert settings.get_int("perf.window_minutes") == 1
    settings.clear_override("perf.window_minutes")
    assert settings.get_int("perf.window_minutes") == 40


@pytest.mark.asyncio
async def test_bookkeeping_writes_wake_nothing(table):
    task = asyncio.create_task(settings_live.wait_or_change(30, ""))
    await asyncio.sleep(0)
    await settings.apply_saved("task_markers.x", "1")
    await asyncio.sleep(0.01)
    assert not task.done()
    task.cancel()


@pytest.mark.asyncio
async def test_market_cycle_gate_reopens_on_a_saved_deadline(table, monkeypatch):
    """The heartbeat reconciles at once after a save, and the gate reads the new time."""
    from backend.api.algo import market_cycle
    from backend.api.background_tasks import claude_market
    for key, value in (("market.claude_primary_enabled", "true"),
                       ("market.claude_wait_until_ist", "07:00")):
        table[key] = _row(key, value, "bool" if value == "true" else "string")
    await settings.reload_cache()

    async def no_row():
        return False

    monkeypatch.setattr(claude_market, "_claude_row_today", no_row)
    from datetime import datetime
    now = datetime(2026, 12, 29, 6, 30)
    seen = []

    async def reconcile(self):
        seen.append(await claude_market.claude_gate_active(False, now))

    monkeypatch.setattr(market_cycle.Engine, "reconcile", reconcile)
    engine = market_cycle.Engine.__new__(market_cycle.Engine)
    task = asyncio.create_task(engine.heartbeat(3600))
    await asyncio.sleep(0)
    for value in ("06:00", "07:30"):                        # earlier (past), then later
        await _patch("market.claude_wait_until_ist", value)
        for _ in range(20):
            await asyncio.sleep(0)
    task.cancel()
    assert seen == [False, True]


@pytest.mark.asyncio
async def test_extra_trading_day_drops_the_days_segment_status(table, monkeypatch):
    from backend.api.background_tasks import market_status
    key = "market.extra_trading_days"
    table[key] = _row(key, "", "string")
    await settings.reload_cache()
    monkeypatch.setattr(market_status, "_MARKET_STATUS_CACHE_DATE", "today")
    await _patch(key, "2026-11-08")
    assert market_status._MARKET_STATUS_CACHE_DATE is None   # resolved again on next use


@pytest.mark.asyncio
@pytest.mark.parametrize("new_time,runs", [("18:00", 1), ("23:59", 0)])
async def test_visitor_report_moved_earlier_runs_today_once_later_waits(
        table, monkeypatch, new_time, runs):
    from datetime import datetime
    from zoneinfo import ZoneInfo
    from backend.api.background_tasks import ops_tasks, visitor_weekly
    from backend.scripts import visitor_report
    key = "visitors.report_time_ist"
    table[key] = _row(key, "23:58", "string")
    await settings.reload_cache()
    ran, real_sleep = [], asyncio.sleep

    async def fake_sleep(s):
        await real_sleep(0 if s == 60 else 3600)

    async def fake_daily(day=None):
        ran.append(day)
        return "x"

    async def no_due(now, clock):
        return None

    now = datetime(2026, 12, 29, 20, 0, tzinfo=ZoneInfo("Asia/Kolkata"))
    monkeypatch.setattr(ops_tasks, "timestamp_indian", lambda: now)
    monkeypatch.setattr(visitor_report, "arun_daily", fake_daily)
    monkeypatch.setattr(visitor_weekly, "startup_due_day", no_due)
    monkeypatch.setattr("backend.shared.helpers.utils.is_enabled", lambda cap: True)
    monkeypatch.setattr(asyncio, "sleep", fake_sleep)

    async def settle():
        for _ in range(30):
            await real_sleep(0)

    task = asyncio.create_task(ops_tasks._task_visitor_log_daily())
    await settle()
    assert len(ran) == 1                                    # the start-up refresh
    await _patch(key, new_time)
    await settle()
    await _patch(key, "18:30" if runs else "23:57")         # a second save never repeats it
    await settle()
    task.cancel()
    assert len(ran) == 1 + runs
