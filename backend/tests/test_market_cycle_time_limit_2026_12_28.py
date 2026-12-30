"""#143: a content task has a time limit and a running-too-long alert. Real engine; the
content bodies run over a real (SQLite) database with only the network replaced."""
import asyncio
import dataclasses
import logging
import threading
from unittest.mock import patch

import pytest

from backend.api.algo import market_cycle as cyc
from backend.api.algo.market_cycle_types import ALWAYS
from backend.api.background_tasks import _common
from backend.tests.market_cycle_helpers import (
    Capture, catchup, cycle_with, declare_task, make_engine, row, tick, when)
from backend.tests.market_cycle_live_world import Outside, World

CONTENT = ("content_market", "content_news", "content_outlook", "content_digest")


def overruns(cap):
    return [r for r in cap.records
            if getattr(r, "alert_event", None) == "market_cycle_task_overrun"]


def engine_with(run, **kw):
    c = cycle_with()
    declare_task(c, "slow", of=catchup(ALWAYS, 3, interval_s=60), **kw)(run)
    return make_engine(c)


async def hang(ctx):
    await asyncio.Event().wait()


@pytest.mark.asyncio
async def test_a_cut_attempt_retries_by_catchup_and_alerts_once():
    eng = engine_with(hang, limit_s=0.05)
    with Capture() as cap:
        await tick(eng, when(6))
        r = row(eng, "slow")
        assert (r.status, r.wait_reason, r.attempts) == ("waiting", "retry", 1)
        assert r.last_error == "timeout after 0.05s"
        [alert] = overruns(cap)
        assert alert.levelno == logging.CRITICAL and "running too long" in alert.title
        await tick(eng, when(6, 2))                  # hangs again: no second warning
        assert row(eng, "slow").attempts == 2 and len(overruns(cap)) == 1


@pytest.mark.asyncio
async def test_a_bodys_own_timeout_is_not_running_too_long():
    async def run(ctx):
        raise TimeoutError("socket")

    eng = engine_with(run, limit_s=30)
    with Capture() as cap:
        await tick(eng, when(6))
    assert row(eng, "slow").status == "waiting" and not overruns(cap)


@pytest.mark.asyncio
async def test_a_task_without_a_limit_is_unchanged():
    eng = engine_with(hang)
    eng.cycle.tasks["slow"] = dataclasses.replace(
        eng.cycle.tasks["slow"], catchup=catchup(ALWAYS, 3, timeout_s=0.05))
    with Capture() as cap:
        await tick(eng, when(6))
    assert row(eng, "slow").last_error == "timeout after 0.05s" and not overruns(cap)


def test_the_content_maintenance_and_reset_stage_tasks_declare_a_limit():
    tasks = cyc.engine().cycle.tasks
    maint = {k for k, t in tasks.items() if t.stage == "0200-all-maint"}
    reset = {k for k, t in tasks.items() if t.stage == "0800-all-open"} - {
        "instruments", "chain_instruments"}
    session = {"ticker_connect", "sparkline_warm_nonmcx", "sparkline_warm_mcx",
               "sparkline_warm_night"}
    capture = {k for k in tasks if k.startswith("price_")} | {"calendar_refresh"}   # #160
    close = {"nonmcx_unsub", "mcx_ticker_stop", "broker_daily", "visitor_log"}         # #139
    close |= {"nonmcx_snapshot", "mcx_snapshot", "nav_interim", "movers_snapshot",   # #135
              "snapshot_health_nse", "snapshot_health_mcx", "snapshot_health_cds", "strategy_snapshot", "nav_final",
              "close_summary", "devolve_backfill"}
    assert {k for k, t in tasks.items() if t.limit_s} == set(CONTENT) | maint | reset | session | capture | close
    assert {tasks[k].limit_s for k in CONTENT} == {900}


def test_a_non_positive_limit_is_refused():
    c = cycle_with()
    declare_task(c, "t", limit_s=0)(hang)
    with pytest.raises(ValueError, match="time limit"):
        c.finalize()


@pytest.mark.asyncio
async def test_hung_ai_calls_never_block_a_later_one():
    release = threading.Event()
    try:
        for _ in range(8):
            with pytest.raises(asyncio.TimeoutError):
                await asyncio.wait_for(_common._run_content(release.wait, 30), 0.05)
        assert await asyncio.wait_for(_common._run_content(lambda: 1), 1) == 1
    finally:
        release.set()


class Hung(Outside):
    """The market AI call never returns until the test lets it."""

    def __init__(self):
        super().__init__()
        self.release = threading.Event()

    def fetch_market(self, backup_context=None):
        self.release.wait(30)
        return super().fetch_market(backup_context)


@pytest.mark.asyncio
async def test_hung_market_call_is_cut_and_the_digest_keeps_its_time(tmp_path):
    out = Hung()
    tasks = cyc.engine().cycle.tasks
    # only the hung task gets a short limit; the others keep the real one
    short = {"content_market": dataclasses.replace(tasks["content_market"], limit_s=0.3)}
    try:
        with patch.dict(tasks, short):
            async with World(tmp_path / "db", out) as w:
                raised = []                 # (task, event) of every engine alert
                patch_alert = patch.object(cyc.mlog, "alert", lambda row, **k: raised.append(
                    (row.task, k.get("event"))))
                patch_alert.start()
                w.patches.append(patch_alert)
                overrun = [("content_market", "market_cycle_task_overrun")]
                await w.tick(when(5, 30), boot=True)
                first = w.rows[(when(6).date(), "content_market")]
                assert first.status == "waiting" and first.last_error.startswith("timeout")
                assert raised == overrun, raised
                # the shared broker pool is free while the cut call still hangs
                assert await asyncio.wait_for(_common._run(lambda: 1), 1) == 1
                for h, m in ((6, 0), (6, 30), (7, 0), (7, 30)):
                    await w.tick(when(h, m))
                assert (await w.content())["market"] is None      # no early digest
                for h, m in ((8, 0), (8, 31), (9, 2), (12, 0)):
                    await w.tick(when(h, m))
                assert w.status()["content_market"] == "failed", w.rows
                assert (await w.content())["market"] == "digest"
                assert w.outside.sends["daily_content_giveup"] == 1
                assert raised == overrun, raised
                out.release.set()                                  # late result
                await asyncio.sleep(0.3)
                assert (await w.content())["market"] == "digest"
    finally:
        out.release.set()
