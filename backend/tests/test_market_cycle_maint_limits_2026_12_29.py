"""#136 / #143: every maintenance task has a time limit, so hung ones cannot hold the
run slots, and a cut leaves no orphan subprocess and no second email."""
import asyncio
import dataclasses
import threading
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.api.algo import market_cycle as mc
from backend.api.background_tasks import data_refresh, perf_snapshot, post_market
from backend.tests.market_cycle_helpers import make_engine, row, tick, when
from backend.tests.test_market_cycle_maint_2026_12_28 import NEXT, TASKS, maint_cycle


def test_every_maintenance_task_declares_a_limit():
    tasks = maint_cycle().tasks
    assert set(tasks) == set(TASKS)
    assert all(t.limit_s and t.limit_s >= 900 for t in tasks.values()), tasks
    # over the inner limits of the perf snapshot (120 s static + at most 1800 s runtime)
    assert tasks["perf_snapshot"].limit_s > 120 + 1800


@pytest.mark.asyncio
async def test_hung_tasks_give_their_slots_back():
    ran = []

    async def hang(ctx):
        await asyncio.Event().wait()

    async def ok(ctx):
        ran.append(ctx.cycle_date)

    cycle = maint_cycle()
    keys = list(cycle.tasks)[:mc.MAX_CONCURRENT + 1]
    cycle.tasks = {k: dataclasses.replace(cycle.tasks[k], limit_s=0.05, gate=None, at=None,
                                          run=ok if k == keys[-1] else hang, done=None)
                   for k in keys}
    eng = make_engine(cycle)
    await tick(eng, when(3, day=NEXT))             # the hung ones fill every slot, then are cut
    assert not ran
    assert row(eng, keys[0]).last_error.startswith("timeout")
    await tick(eng, when(3, 1, day=NEXT))
    assert ran, eng.store.rows


@pytest.mark.asyncio
@pytest.mark.parametrize("runtime", [False, True])
async def test_a_cut_perf_snapshot_kills_its_subprocess(runtime, tmp_path):
    started, killed = asyncio.Event(), []

    class Proc:
        returncode = None

        def __init__(self, hang):
            self.hang = hang

        async def communicate(self):
            if self.hang:
                started.set()
                await asyncio.Event().wait()
            self.returncode = 0
            return b"", b""

        def kill(self):
            killed.append(True)

        async def wait(self):
            return 0

    procs = iter([Proc(False), Proc(True)] if runtime else [Proc(True)])

    async def spawn(*a, **k):
        return next(procs)

    session = MagicMock()
    session.__aenter__ = AsyncMock(return_value=session)
    session.__aexit__ = AsyncMock(return_value=False)
    session.execute = AsyncMock(return_value=MagicMock(scalar_one=lambda: 1))
    with patch("asyncio.create_subprocess_exec", spawn), \
         patch("backend.api.database.async_session", lambda: session), \
         patch.object(perf_snapshot, "_parse_perf_snapshot_rows", lambda s: [MagicMock()]), \
         patch.object(perf_snapshot, "_runtime_credentials", lambda s: ("u", "p")), \
         patch("backend.shared.helpers.settings.get_bool", lambda *a: True), \
         patch("json.loads", lambda s: {}), \
         patch("pathlib.Path.glob", lambda self, pat: [MagicMock(
             stat=lambda: MagicMock(st_mtime=1), read_text=lambda **k: "{}")]
             if runtime else []):
        task = asyncio.create_task(perf_snapshot._perf_snapshot_once())
        await asyncio.wait_for(started.wait(), 2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert killed == [True]


@pytest.mark.asyncio
async def test_a_cut_statement_pass_records_the_send_so_it_is_not_repeated():
    sent, recorded, release = [], set(), asyncio.Event()
    user = MagicMock(id=7)

    async def send(u, year, month):
        sent.append(u.id)
        await release.wait()
        recorded.add(u.id)                         # the monthly_statements row

    def session():
        results = iter([[user], list(recorded)])
        s = MagicMock()
        s.__aenter__ = AsyncMock(return_value=s)
        s.__aexit__ = AsyncMock(return_value=False)
        s.execute = AsyncMock(side_effect=lambda *a: MagicMock(
            scalars=MagicMock(return_value=MagicMock(all=MagicMock(return_value=next(results))))))
        return s

    with patch.object(post_market, "_send_one_monthly_statement", send), \
         patch.object(post_market, "timestamp_indian", lambda: when(3, day=NEXT)), \
         patch("backend.api.database.async_session", session), \
         patch("backend.shared.helpers.utils.is_enabled", lambda cap: True), \
         patch("backend.shared.helpers.settings.get_bool", lambda *a: True):
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(post_market._run_monthly_statement_once({}), 0.05)
        release.set()                              # the cut send still finishes
        await asyncio.sleep(0.01)
        await post_market._run_monthly_statement_once({})
    assert sent == [7] and recorded == {7}


@pytest.mark.asyncio
async def test_the_hedge_regression_call_runs_on_its_own_thread():
    names = []
    proxy = MagicMock(id=1, proxy_symbol="P", target_root="T", regression_at=None)

    def compute(*a):
        names.append(threading.current_thread().name)
        raise RuntimeError("broker")

    session = MagicMock()
    session.__aenter__ = AsyncMock(return_value=session)
    session.__aexit__ = AsyncMock(return_value=False)
    session.commit = AsyncMock()
    session.get = AsyncMock(return_value=MagicMock())
    session.execute = AsyncMock(return_value=MagicMock(
        scalars=lambda: MagicMock(all=lambda: [proxy])))
    with patch("backend.api.database.async_session", lambda: session), \
         patch("backend.api.routes.hedge_proxies._compute_regression", compute), \
         patch("backend.brokers.registry.get_market_data_broker", MagicMock()), \
         patch.object(data_refresh.asyncio, "sleep", AsyncMock()):
        await data_refresh._hedge_proxy_regression_once()
    assert names and names[0].startswith("ramboq-content")


def test_the_mail_connection_has_a_socket_timeout():
    from email.mime.multipart import MIMEMultipart

    from backend.shared.helpers import mail_utils
    cls = MagicMock()
    with patch.object(mail_utils, "_IPv4SMTP", cls), \
         patch.object(mail_utils, "is_enabled", lambda cap: True):
        mail_utils._smtp_send("h", 25, "u", "p", ["a@b.c"], MIMEMultipart())
    assert cls.call_args.kwargs["timeout"] == 60
