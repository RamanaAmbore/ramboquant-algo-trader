"""#147: every market cycle task declares the setting keys it reads (`uses=`), and a saved
change of one gives that task, and no other, the treatment of a server restart, decided by
its `catchup`. Real engine; saves go through `settings.apply_saved` / `reload_cache`."""
import asyncio
from collections import defaultdict
from contextlib import asynccontextmanager
from datetime import time as dtime
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.api.algo import market_cycle as mc
from backend.api.algo.market_cycle_types import (
    ALWAYS, IN_WINDOW, NEVER_REPEAT, Ctx, NotApplicableNow)
from backend.shared.helpers import genai_api, settings, settings_live
from backend.shared.helpers.settings_country import storage_key
from backend.shared.helpers.settings_registry import PROCESSES
from backend.tests.market_cycle_helpers import (
    DAY, catchup, cycle_with, declare_task, drain, make_engine, row, tick, when)
from backend.tests.market_cycle_live_world import Outside, World
from backend.tests.test_settings_live import _row, table  # noqa: F401 (fixture)

pytestmark = pytest.mark.asyncio

KEY, OTHER = "genai.backup_model", "polling.slow_ms"


@pytest.fixture(autouse=True)
def cache():
    with patch.dict(settings._CACHE):
        yield


async def save(key, value):
    await settings.apply_saved(key, value)


class Job:
    """A body that fails while `fail` is set, and counts its runs."""

    def __init__(self, cycle, key, *, fail=True, park=False, **kw):
        self.runs, self.fail, self.boots = 0, fail, []
        self.gate = asyncio.Event() if park else None
        declare_task(cycle, key, **kw)(self.run)

    async def run(self, ctx):
        self.runs += 1
        self.boots.append(ctx.boot)
        if self.gate:
            await self.gate.wait()
        if self.fail:
            raise RuntimeError("no")


def one_try(base=ALWAYS, attempts=1):
    return catchup(base, attempts, interval_s=600)


async def test_only_the_dependent_failed_always_task_gets_a_new_attempt():
    c = cycle_with()
    a = Job(c, "a", of=one_try(), uses=(KEY,))
    b = Job(c, "b", of=one_try(), uses=(OTHER,))
    d = Job(c, "d", of=one_try(), uses=(KEY,), fail=False)
    s = Job(c, "s", of=one_try(NEVER_REPEAT), uses=(KEY,), fail=False)
    f = Job(c, "f", of=one_try(NEVER_REPEAT), uses=(KEY,))
    w = Job(c, "w", of=one_try(IN_WINDOW), uses=(KEY,))
    eng = make_engine(c)
    await tick(eng, when(6), boot=True, passes=2)
    assert [j.runs for j in (a, b, d, s, f, w)] == [1] * 6
    a.fail = False
    await save(KEY, "m2")
    await tick(eng, when(6, 1), passes=3)
    assert [j.runs for j in (a, b, d, s, f, w)] == [2, 1, 1, 1, 1, 1]
    assert a.boots == [True, True] and row(eng, "a").status == "done"
    assert row(eng, "b").status == row(eng, "f").status == row(eng, "w").status == "failed"


async def test_every_later_save_counts_again_and_rapid_saves_coalesce():
    c = cycle_with()
    a = Job(c, "a", of=one_try(), uses=(KEY, OTHER))
    eng = make_engine(c)
    await tick(eng, when(6), boot=True)
    await tick(eng, when(6, 1), boot=True)            # the start grant of this process is used
    await eng.reconcile(when(6, 2))
    assert a.runs == 1
    await save(KEY, "m1")
    await save(OTHER, "5")
    await save(KEY, "m2")
    await tick(eng, when(6, 3), passes=3)
    assert a.runs == 2
    await save(KEY, "m3")
    await tick(eng, when(6, 4), passes=3)
    assert a.runs == 3


async def test_an_unchanged_value_grants_nothing():
    c = cycle_with()
    a = Job(c, "a", of=one_try(), uses=(KEY,))
    settings._CACHE[KEY] = "same"
    eng = make_engine(c)
    await tick(eng, when(6), boot=True)
    await save(KEY, "same")
    await tick(eng, when(6, 1), passes=2)
    assert a.runs == 1


async def test_a_running_task_is_not_cut_and_gets_the_change_when_it_ends():
    c = cycle_with()
    a = Job(c, "a", of=one_try(), uses=(KEY,), park=True)
    eng = make_engine(c)
    eng.clock.now = when(6)
    await eng.self_heal(when(6))
    await asyncio.sleep(0)
    task = eng.handles[(DAY, "a")]
    await save(KEY, "m2")
    for minute in (1, 2):
        await eng.reconcile(when(6, minute))
    assert a.runs == 1 and not task.done() and task.cancelling() == 0
    assert row(eng, "a").status == "running"
    a.gate.set()
    await drain(eng)
    assert row(eng, "a").status == "failed"
    await tick(eng, when(6, 3), passes=3)
    assert a.runs == 2                                  # exactly one, after it ended


async def test_a_running_task_that_succeeds_is_not_run_again():
    c = cycle_with()
    a = Job(c, "a", of=one_try(), uses=(KEY,), park=True, fail=False)
    eng = make_engine(c)
    await eng.self_heal(when(6))
    await asyncio.sleep(0)
    await save(KEY, "m2")
    a.gate.set()
    await drain(eng)
    await tick(eng, when(6, 1), passes=3)
    assert a.runs == 1 and row(eng, "a").status == "done"


@pytest.mark.parametrize("now,runs", [(when(7), 2), (when(9), 1)])
async def test_in_window_is_tried_again_only_inside_its_window(now, runs):
    """A not-applicable row is re-tried by a restart, so by a settings change too."""
    c = cycle_with(lambda: dtime(8, 0))
    calls = []

    async def body(ctx):
        calls.append(ctx.now)
        return NotApplicableNow("off")

    declare_task(c, "w", of=catchup(IN_WINDOW, 3, interval_s=6 * 3600), uses=(KEY,))(body)
    eng = make_engine(c)
    await tick(eng, when(6), boot=True)
    await save(KEY, "m2")
    await tick(eng, now)
    assert len(calls) == runs


async def test_another_countrys_value_leaves_in_alone():
    scoped = "market.claude_primary_enabled"
    c = cycle_with()
    a = Job(c, "a", of=one_try(), uses=(scoped,))
    eng = make_engine(c)
    await tick(eng, when(6), boot=True)
    before = row(eng, "a")
    await save(storage_key(scoped, "US"), "true")
    await tick(eng, when(6, 1), passes=2)
    assert a.runs == 1 and row(eng, "a") == before
    await save(storage_key(scoped, "IN"), "true")
    await tick(eng, when(6, 2), passes=2)
    assert a.runs == 2


async def test_a_change_found_by_the_periodic_reload_behaves_the_same(table):
    """The real `reload_cache` over a row changed behind the cache's back (psql, script)."""
    table[KEY] = _row(KEY, "m1", "string")
    await settings.reload_cache()
    c = cycle_with()
    a = Job(c, "a", of=one_try(), uses=(KEY,))
    eng = make_engine(c)
    await tick(eng, when(6), boot=True)
    await settings.reload_cache()                       # nothing changed
    await tick(eng, when(6, 1), passes=2)
    assert a.runs == 1
    table[KEY] = _row(KEY, "from-psql", "string")
    await settings.reload_cache()
    await tick(eng, when(6, 2), passes=2)
    assert a.runs == 2


async def test_a_failed_pass_keeps_the_change():
    c = cycle_with()
    a = Job(c, "a", of=one_try(), uses=(KEY,))
    eng = make_engine(c)
    await tick(eng, when(6), boot=True)
    await save(KEY, "m2")
    with patch.object(eng.store, "load", side_effect=RuntimeError("db")):
        await eng.reconcile(when(6, 1))
    await tick(eng, when(6, 2), passes=2)
    assert a.runs == 2


async def test_the_heartbeat_wakes_on_a_used_key_and_reconciles():
    c = cycle_with()
    a = Job(c, "a", of=one_try(), uses=("market.claude_wait_until_ist",))
    eng = make_engine(c)
    await tick(eng, when(6), boot=True)
    with patch.object(mc, "clock", lambda: when(6, 1)):
        beat = asyncio.create_task(eng.heartbeat(3600))
        await asyncio.sleep(0)
        await save("market.claude_wait_until_ist", "07:11")
        for _ in range(200):
            if a.runs == 2:
                break
            await asyncio.sleep(0.01)
        await drain(eng)
        beat.cancel()
    assert a.runs == 2


# -- real bodies: a failed content day, then a saved AI setting -----------------
@pytest.mark.parametrize("saved_at,key,fetched", [
    ((12, 0), "genai.fallback_model", 1),     # outside 05:30-08:00: the block is ignored
    ((6, 30), "genai.fallback_model", 0),     # inside it: honoured, as after a restart
    ((12, 0), "polling.slow_ms", 0),          # a key no task uses
])
async def test_fixing_the_ai_setting_after_a_quota_block(tmp_path, saved_at, key, fetched):
    ai = {"up": False}
    async with World(tmp_path / "db", Outside(ai=lambda: ai["up"], quota=True)) as w:
        await w.tick(when(5, 30), boot=True)
        await w.tick(when(6))                            # the status report (05:35) is out
        if saved_at >= (8, 0):
            for t in (when(8, 1), when(9)):
                await w.tick(t)
        before, sends = dict(w.outside.fetches), dict(w.outside.sends)
        assert before["market"] == 1
        ai["up"] = True
        await settings.apply_saved(key, "new-value")
        await w.tick(when(*saved_at))
        assert w.outside.fetches["market"] - before["market"] == fetched, w.status()
        assert w.outside.fetches["news"] == before["news"]
        assert dict(w.outside.sends) == sends            # no alert and no report repeated
        if fetched:
            content = await w.content()
            assert (content["market"], content["outlook"]) == ("ai", "AI outlook"), content
            assert w.status()["content_market"] == w.status()["content_outlook"] == "done"


# -- the declarations --------------------------------------------------------
def declared() -> dict:
    return {k: set(t.uses) for k, t in mc.engine().cycle.tasks.items()}


async def test_every_declared_key_is_seeded_and_wakes_the_engine():
    used = set().union(*declared().values())
    assert used <= {s[1] for s in settings.SEEDS}
    assert used == set(PROCESSES["bg-market-cycle"][1])


@asynccontextmanager
async def recorded(reads: dict):
    """Every setting read, under the name of the market cycle task that made it."""
    real = settings._lookup_raw
    seeded = {s[1] for s in settings.SEEDS}

    def spy(key):
        task = asyncio.current_task() if _in_loop() else None
        name = task.get_name() if task else ""
        if name.startswith("market-cycle-") and key in seeded:
            reads[name[len("market-cycle-"):]].add(key)
        return real(key)

    with patch.object(settings, "_lookup_raw", spy):
        yield


def _in_loop() -> bool:
    try:
        asyncio.get_running_loop()
        return True
    except RuntimeError:
        return False


# delivery switches of the alert / report the body logs: a change of one must not re-run it
_DELIVERY = {"notifications.telegram_enabled", "notifications.email_enabled",
             "notifications.agent_alerts_enabled"}


async def test_no_task_reads_a_setting_it_does_not_declare(tmp_path):
    """Real bodies over SQLite (good day, AI failing, quota block), then every task's
    done probe and gate, which run in the reconcile pass and not under a task's name."""
    reads: dict = defaultdict(set)
    days = [Outside(), Outside(ai=lambda: False), Outside(ai=lambda: False, quota=True)]
    for n, outside in enumerate(days):
        async with World(tmp_path / f"db{n}", outside) as w, recorded(reads):
            settings._CACHE["market.claude_primary_enabled"] = "true"
            await w.tick(when(5, 30), boot=True)
            settings._CACHE["market.claude_primary_enabled"] = "true"
            for t in (when(6), when(6, 45), when(7, 30), when(8, 1), when(8, 35)):
                await w.tick(t)
            for key, t in w.eng.cycle.tasks.items():
                asyncio.current_task().set_name(f"market-cycle-{key}")
                if t.done:
                    await t.done(DAY)
                if t.gate:
                    await t.gate(Ctx(DAY, when(7)))
            asyncio.current_task().set_name("test")
    # calendar_refresh and content_news have their reading parts replaced by World: below
    assert {"content_market", "content_outlook", "market_status_report"} <= set(reads), reads
    for task, keys in reads.items():
        assert keys - declared()[task] - _DELIVERY == set(), task


@pytest.mark.parametrize("call,task", [("get_market_update", "content_market"),
                                       ("get_market_outlook", "content_outlook")])
async def test_the_ai_calls_read_only_declared_settings(call, task):
    """World replaces these two network entry points, so read them here: primary model,
    fallback model and backup provider, all failing."""
    seen: set = set()
    real, seeded = settings._lookup_raw, {s[1] for s in settings.SEEDS}

    def spy(key):
        seen.add(key)
        return real(key)

    class Exhausted(Exception):
        code = 429

        def __str__(self):
            return "429 RESOURCE_EXHAUSTED"

    settings._CACHE.update({"genai.backup_provider_enabled": "true",
                            "genai.backup_base_url": "https://backup.test/v1",
                            "genai.backup_model": "m", "notifications.genai_enabled": "true"})
    with patch.object(settings, "_lookup_raw", spy), \
            patch.object(genai_api.genai, "Client", MagicMock()), \
            patch.object(genai_api, "_generate_content", side_effect=Exhausted()), \
            patch.object(genai_api, "_get_portfolio_details", return_value=("", [])), \
            patch.object(genai_api, "_backup_http_client", side_effect=RuntimeError("net")), \
            patch.dict(genai_api.secrets, {"genai_backup_api_key": "k", "gemini_api_key": "g"}):
        getattr(genai_api, call)(**({} if task == "content_market" else {"market_content": "r"}),
                                 backup_context="verified data")
    read = seen & seeded
    assert {"genai.fallback_model", "genai.thinking_budget", "genai.backup_model"} <= read, read
    assert read - declared()[task] == set()


async def test_the_calendar_and_news_reads_are_declared():
    """World replaces these parts: the market-status prime, the token refresh and the
    news capability gate."""
    from backend.api.background_tasks import market_status
    from backend.api.routes import news
    from backend.brokers import connections
    from backend.shared.helpers.date_time_utils import timestamp_indian
    real, seeded = settings._lookup_raw, {s[1] for s in settings.SEEDS}
    seen: set = set()

    def spy(key):
        seen.add(key)
        return real(key)

    with patch.object(settings, "_lookup_raw", spy), \
            patch("backend.brokers.broker_apis.fetch_holidays", lambda e: set()), \
            patch("backend.brokers.broker_apis.fetch_special_sessions_async",
                  AsyncMock(return_value=[])):
        await market_status._resolve_segment_status_today(
            {"holiday_exchange": "NSE"}, timestamp_indian())
        connections._retry_count()
        assert seen & seeded and seen & seeded <= declared()["calendar_refresh"], seen
        seen.clear()
        news.is_enabled("market_feed")
    assert seen & seeded and seen & seeded <= declared()["content_news"], seen
