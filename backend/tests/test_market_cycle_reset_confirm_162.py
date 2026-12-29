"""#162: resetting a send, never-repeat or five-tries (Kite console login) run needs an
explicit confirmation. In-memory store, no broker or database."""
from contextlib import contextmanager
from unittest.mock import MagicMock, patch

import pytest
from litestar.testing import create_test_client

from backend.api import auth_guard
from backend.api.algo import market_cycle as mc
from backend.api.algo import market_cycle_types as types
from backend.api.routes import market_cycle as route
from backend.tests.market_cycle_helpers import DAY, MemoryStore, cycle_with, declare_task


@contextmanager
def _client(catchup, status):
    cycle = cycle_with()

    async def body(ctx):
        raise AssertionError("reset never runs a task")

    declare_task(cycle, "a", of=catchup)(body)
    eng = mc.Engine(cycle, MemoryStore(), spacing_s=0)
    from backend.api.algo.market_cycle_store import Row
    eng.store.rows[(DAY, "a")] = Row(DAY, "a", "s", status=status, attempts=1)
    with patch.object(route, "_engine", return_value=eng), \
         patch.object(route, "write_audit_event", MagicMock()), \
         patch.object(route.MarketCycleController, "guards", []), \
         patch.object(auth_guard, "admin_guard", lambda *a: None):
        with create_test_client([route.MarketCycleController]) as c:
            yield c, eng


def _url(task="a", query=""):
    return f"/api/admin/market-cycle/{DAY.isoformat()}/{task}/reset{query}"


@pytest.mark.parametrize("catchup", [types.SEND, types.NEVER_REPEAT, types.FIVE_TRIES])
@pytest.mark.parametrize("status", ["done", "failed", "missed"])
def test_risky_reset_is_refused_without_confirmation(catchup, status):
    with _client(catchup, status) as (c, eng):
        res = c.post(_url())
        assert res.status_code == 409 and "confirm=true" in res.text
        assert eng.store.rows[(DAY, "a")].status == status
        assert c.post(_url(query="?confirm=false")).status_code == 409


@pytest.mark.parametrize("catchup", [types.SEND, types.NEVER_REPEAT, types.FIVE_TRIES])
def test_risky_reset_runs_with_confirmation(catchup):
    with _client(catchup, "failed") as (c, eng):
        assert c.post(_url(query="?confirm=true")).status_code == 201
        assert eng.store.rows[(DAY, "a")].status == "pending"


@pytest.mark.parametrize("catchup", [types.ALWAYS, types.ONCE, types.POLL])
def test_repeatable_task_needs_no_confirmation(catchup):
    with _client(catchup, "failed") as (c, eng):
        assert c.post(_url()).status_code == 201
        assert eng.store.rows[(DAY, "a")].status == "pending"


def test_confirmation_does_not_reset_a_running_row():
    with _client(types.SEND, "running") as (c, eng):
        assert c.post(_url(query="?confirm=true")).status_code == 409
        assert eng.store.rows[(DAY, "a")].status == "running"


def test_the_real_tasks_that_send_or_log_in_are_covered():
    real = mc.engine("IN").cycle.tasks
    for key in ("close_summary", "market_status_report", "pnl_kite"):
        assert real[key].catchup in route._CONFIRM_RESET, key
