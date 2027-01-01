"""#197 stage 3: every entry point declares a priority level, and the declared
level is the one the code runs at."""
import ast
import asyncio
import re
from pathlib import Path
from types import SimpleNamespace

import pytest
from litestar import Controller, Litestar, get
from litestar.testing import TestClient

from backend.api import background, priority_levels as pl
from backend.api.algo import actions, market_cycle
from backend.api.algo.market_cycle_stages import CYCLES
from backend.api.app import _log_visitor, app
from backend.brokers.priority import at_level, current_level, declared_level

BACKEND = Path(__file__).resolve().parents[1]


def _handlers():
    for route in app.routes:
        yield from (getattr(route, "route_handlers", None) or [route.route_handler])


def test_every_route_owner_is_declared():
    names = {pl.handler_name(h) for h in _handlers()}
    assert "" not in names
    missing = sorted({n.split(".")[0] for n in names} - set(pl.ROUTE_LEVELS))
    assert not missing, f"declare these in priority_levels.ROUTE_LEVELS: {missing}"


def test_every_order_side_write_handler_is_listed():
    owners = ("OrdersController", "HeldOrdersController", "GttController",
              "McpController", "ExecutionController")
    writes = {pl.handler_name(h) for h in _handlers()
              if pl.handler_name(h).split(".")[0] in owners
              and set(getattr(h, "http_methods", ())) - {"GET", "HEAD", "OPTIONS"}}
    assert "OrdersController.cancel_order" in writes
    missing = sorted(writes - set(pl.HANDLER_LEVELS))
    assert not missing, f"declare these in priority_levels.HANDLER_LEVELS: {missing}"
    assert pl.HANDLER_LEVELS["ExecutionController.set_mode"] == 1


def test_no_unnamed_task_in_the_background_modules():
    # these run inside a declared task and keep its level
    inherits = {"_stuck_open_retry_chase"}
    files = [BACKEND / "api/background.py", *(BACKEND / "api/background_tasks").glob("*.py")]
    unnamed = []
    for f in files:
        for node in ast.walk(ast.parse(f.read_text())):
            if not (isinstance(node, ast.Call) and getattr(
                    node.func, "attr", getattr(node.func, "id", "")) in ("create_task", "spawn_retained")):
                continue
            inner = node.args[0] if node.args else None
            target = getattr(getattr(inner, "func", None), "id",
                             getattr(getattr(inner, "func", None), "attr", ""))
            if not any(k.arg == "name" for k in node.keywords) and target not in inherits:
                unnamed.append(f"{f.name}:{node.lineno} {target}")
    assert not unnamed, f"name the task and declare it in TASK_LEVELS: {unnamed}"


def test_dev_tasks_and_agent_actions_never_go_ahead_of_screens(monkeypatch):
    monkeypatch.setattr(pl, "_is_prod", lambda: False)
    assert pl.task_level("bg-expiry-watch") == 3 and pl.task_level("bg-news-keepwarm") == 4
    seen = []

    @pl.at_action_level
    async def run(agent, acts, ctx):
        seen.append(current_level())

    asyncio.run(run(None, [], {}))
    assert seen == [3]


def test_no_stale_handler_override():
    names = {pl.handler_name(h) for h in _handlers()}
    assert not sorted(set(pl.HANDLER_LEVELS) - names)


def test_cancel_and_kill_routes_are_level_one_and_order_polling_is_not_raised():
    levels = {pl.handler_name(h): pl.route_level(h) for h in _handlers()}
    for name in ("OrdersController.cancel_order", "OrdersController.cancel_all_orders",
                 "OrdersController.kill_chase", "HeldOrdersController.cancel"):
        assert levels[name] == 1, name
    assert levels["OrdersController.ticket_order"] == 2
    assert levels["OrdersController.list_orders"] == 3


def _task_names() -> set[str]:
    names: set[str] = set()
    files = [BACKEND / "api/background.py", *(BACKEND / "api/background_tasks").glob("*.py")]
    for f in files:
        # docstring examples use name="foo"/"bar"; real tasks are "bg-..."
        names |= set(re.findall(r'name=f?"(bg-[a-z-]+)', f.read_text()))
    return {n.rstrip("-") for n in names}


def test_every_background_task_is_declared():
    names = _task_names()
    assert "bg-performance" in names and "bg-expiry-watch" in names
    missing = sorted(names - set(pl.TASK_LEVELS))
    assert not missing, f"declare these in priority_levels.TASK_LEVELS: {missing}"


def test_every_market_cycle_activity_is_declared():
    keys = {k for code in CYCLES for k in market_cycle.engine(code).cycle.tasks}
    assert not sorted(keys - set(pl.ACTIVITY_LEVELS))
    assert not sorted(set(pl.ACTIVITY_LEVELS) - keys)


def test_undeclared_defaults(monkeypatch):
    monkeypatch.setattr(pl, "_is_prod", lambda: True)
    assert pl.task_level("bg-something-new") == 4
    assert pl.activity_level("new_activity") == 4
    assert pl.route_level(None) == 3
    assert pl.task_level("bg-market-cycle-US") == 3


def test_request_runs_at_its_route_level_and_does_not_keep_it():
    class OrdersController(Controller):
        path = "/o"

        @get("/kill")
        async def kill_chase(self) -> int:
            return current_level()

        @get("/list")
        async def list_orders(self) -> int:
            return current_level()

    # the real table is keyed on the qualified name without the test's prefix
    OrdersController.kill_chase.fn.__qualname__ = "OrdersController.kill_chase"
    OrdersController.list_orders.fn.__qualname__ = "OrdersController.list_orders"
    probe = Litestar(route_handlers=[OrdersController], before_request=_log_visitor)
    with TestClient(app=probe) as client:
        assert client.get("/o/kill").json() == 1
        assert client.get("/o/list").json() == 3


def test_supervised_task_runs_at_its_declared_level(monkeypatch):
    monkeypatch.setattr(pl, "_is_prod", lambda: True)
    seen = {}

    async def go():
        for name in ("bg-expiry-watch", "bg-order-poll", "bg-new-thing"):
            async def body(name=name):
                seen[name] = current_level()
                raise asyncio.CancelledError

            with pytest.raises(asyncio.CancelledError):
                await background._supervised(body, name=name)

    asyncio.run(go())
    assert seen == {"bg-expiry-watch": 1, "bg-order-poll": 2, "bg-new-thing": 4}


@pytest.mark.parametrize("context,outer,expected", [
    ({}, None, 1), ({}, 3, 1),
    ({"sim_mode": True}, None, 3), ({"replay_mode": True}, 4, 3),
])
def test_agent_actions_run_at_level_one_unless_simulated(monkeypatch, context, outer, expected):
    monkeypatch.setattr(pl, "_is_prod", lambda: True)
    seen = []

    @pl.at_action_level
    async def run(agent, acts, ctx):
        seen.append(current_level())

    async def go():
        if outer is None:
            await run(SimpleNamespace(), [], context)
            assert declared_level() is None
        else:
            with at_level(outer):
                await run(SimpleNamespace(), [], context)

    asyncio.run(go())
    assert seen == [expected]
    assert actions.execute.__wrapped__.__name__ == "execute"


def test_recovered_chase_is_created_at_level_one(monkeypatch):
    monkeypatch.setattr(pl, "_is_prod", lambda: True)
    src = (BACKEND / "api/background_tasks/order_tasks.py").read_text()
    assert re.search(r"with safety_priority\(\):[^\n]*\n\s+task = asyncio\.create_task\(\n\s+chase_order\(", src)
    assert pl.task_level("bg-chase-recovery-7") == 1
