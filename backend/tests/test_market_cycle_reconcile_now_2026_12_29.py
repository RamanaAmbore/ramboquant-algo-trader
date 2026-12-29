"""Operator "reconcile now" (#137): one ordinary pass, never a second one, never a boot
pass, never a finished or interrupted run again, admin only."""
import asyncio
from contextlib import contextmanager
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from litestar.testing import create_test_client

from backend.api import auth_guard
from backend.api.algo import market_cycle as mc
from backend.api.algo import market_cycle_calendar as cal
from backend.api.algo import market_cycle_types as types
from backend.api.routes import market_cycle as route
from backend.tests.market_cycle_helpers import (
    DAY, Clock, MemoryStore, cycle_with, declare_task, drain, tick, when)

URL = "/api/admin/market-cycle/reconcile"


@contextmanager
def _world(catchup=types.ALWAYS):
    """One task in an open window at 06:00, on an open day."""
    ran: list = []
    cycle = cycle_with()

    async def body(ctx):
        ran.append(ctx)

    declare_task(cycle, "a", of=catchup)(body)
    eng = mc.Engine(cycle, MemoryStore(), spacing_s=0)
    eng.clock = Clock()
    with patch.object(cal, "market_day", AsyncMock(return_value="open")), \
         patch.object(cal, "refresh_schedule", AsyncMock()), \
         patch.object(mc, "clock", eng.clock):
        yield eng, ran


def _ready(eng):
    eng._healed, eng._boot_pending = True, False


async def _pass_now(eng):
    assert eng.request_pass() is None
    await eng._manual
    await drain(eng)


async def test_a_requested_pass_runs_what_is_due():
    with _world() as (eng, ran):
        _ready(eng)
        await _pass_now(eng)
        assert len(ran) == 1 and ran[0].boot is False
        assert eng.store.rows[(DAY, "a")].status == "done"


@pytest.mark.parametrize("catchup", [types.ALWAYS, types.NEVER_REPEAT, types.SEND, types.ONCE,
                                     types.FIVE_TRIES])
@pytest.mark.parametrize("status", ["done", "failed", "missed"])
async def test_finished_rows_are_left_alone(catchup, status):
    """A boot pass would grant a failed ALWAYS row one more attempt; this one must not."""
    with _world(catchup) as (eng, ran):
        _ready(eng)
        await eng.store.ensure(DAY, [("a", "b1")])
        row = eng.store.rows[(DAY, "a")]
        row.status, row.attempts, row.last_started_at = status, 1, when(5, 40)
        row.alerted_at = when(5, 41)
        before = dict(row.__dict__)
        await _pass_now(eng)
        assert ran == [] and eng.store.rows[(DAY, "a")].__dict__ == before


async def test_a_running_never_repeat_row_is_not_reaped_or_restarted():
    with _world(types.NEVER_REPEAT) as (eng, ran):
        _ready(eng)
        await eng.store.ensure(DAY, [("a", "b1")])
        eng.store.rows[(DAY, "a")].status = "running"
        await _pass_now(eng)
        assert ran == [] and eng.store.rows[(DAY, "a")].status == "running"


async def test_no_second_pass_while_one_is_running():
    with _world() as (eng, ran):
        _ready(eng)
        gate, loads = asyncio.Event(), []
        real = eng.store.load

        async def slow(dates):
            loads.append(1)
            await gate.wait()
            return await real(dates)

        with patch.object(eng.store, "load", slow):
            heartbeat = asyncio.create_task(eng.reconcile(when(6)))
            while not loads:
                await asyncio.sleep(0)
            assert eng.request_pass() == "busy"
            assert eng._manual is None
            gate.set()
            await heartbeat
            await drain(eng)
        assert len(ran) == 1


async def test_two_requests_in_a_row_make_one_pass():
    with _world() as (eng, ran):
        _ready(eng)
        with patch.object(eng, "reconcile", AsyncMock(return_value=[])) as once:
            assert eng.request_pass() is None
            assert eng.request_pass() == "busy"
            await eng._manual
        once.assert_awaited_once_with()


@pytest.mark.parametrize("healed,pending", [(False, False), (True, True)])
async def test_refused_before_the_start_pass_has_succeeded(healed, pending):
    with _world() as (eng, ran):
        eng._healed, eng._boot_pending = healed, pending
        assert eng.request_pass() == "starting"
        assert eng._manual is None and eng._boot_pending is pending and ran == []


async def test_accepted_after_self_heal():
    with _world() as (eng, ran):
        await tick(eng, when(6), boot=True)
        assert eng.request_pass() is None
        await eng._manual
        assert len(ran) == 1


async def test_shutdown_cancels_a_requested_pass():
    with _world() as (eng, ran):
        _ready(eng)
        async def hang(dates):
            await asyncio.sleep(60)

        with patch.object(eng.store, "load", hang):
            assert eng.request_pass() is None
            await asyncio.sleep(0)
            await eng.cancel_all()
        assert eng._manual.cancelled() and ran == []


def _post(role, eng, *, url=URL):
    async def jwt(connection, handler):
        connection.state.token_payload = {"sub": "u", "role": role, "user_id": 3}

    audit = MagicMock()
    with patch.object(auth_guard, "jwt_guard", jwt), \
         patch.object(mc, "engine", return_value=eng), \
         patch.object(route, "write_audit_event", audit), \
         create_test_client([route.MarketCycleController]) as client:
        return client.post(url), audit


@pytest.mark.parametrize("role", ["partner", "risk", "trader"])
def test_non_admin_is_rejected(role):
    eng = MagicMock()
    res, audit = _post(role, eng)
    assert res.status_code == 403
    eng.request_pass.assert_not_called()
    audit.assert_not_called()


@pytest.mark.parametrize("role", ["admin", "designated"])
def test_admin_starts_a_pass_and_it_is_audited(role):
    eng = MagicMock()
    eng.request_pass.return_value = None
    res, audit = _post(role, eng)
    assert res.status_code == 202 and res.json() == {"started": True, "reason": None}
    assert audit.call_args.kwargs["action"] == "reconcile"


def test_a_refusal_is_reported_and_not_audited():
    eng = MagicMock()
    eng.request_pass.return_value = "busy"
    res, audit = _post("admin", eng)
    assert res.json() == {"started": False, "reason": "busy"}
    audit.assert_not_called()
