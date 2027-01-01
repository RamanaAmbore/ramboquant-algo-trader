"""#197 stage 3: chase and cancel broker calls run at level 1; screen quotes
never borrow an order caller's level."""
import asyncio
import inspect
from unittest.mock import MagicMock

from backend.api.algo import actions_live, chase
from backend.api.helpers import quote_gateway
from backend.api.routes import orders_gtt, orders_helpers
from backend.brokers.priority import at_level, current_level, order_priority
from backend.shared.helpers import wait_stats


def test_chase_broker_call_is_level_one():
    assert asyncio.run(chase._run(current_level)) == 1


def test_gtt_cancel_is_level_one():
    assert "as_safety(broker.cancel_gtt)" in inspect.getsource(orders_gtt)


def test_live_cancel_wrappers_are_level_one():
    src = inspect.getsource(actions_live)
    assert src.count("run_safety(broker.cancel_order") == 2
    assert "run_order(broker.cancel_order" not in src


def test_screen_quote_does_not_carry_an_order_callers_level():
    seen = []
    broker = MagicMock()
    broker.quote.side_effect = lambda keys: seen.append(current_level()) or {}

    async def go():
        with order_priority():
            await quote_gateway.gateway_quote(broker, ["NFO:LVL197"], 0.0, "quote-batch")

    asyncio.run(go())
    assert seen == [3]


def test_a_background_started_screen_quote_runs_at_screen_level():
    seen = []
    broker = MagicMock()
    broker.quote.side_effect = lambda keys: seen.append(current_level()) or {}

    async def go():
        with at_level(4):
            await quote_gateway.gateway_quote(broker, ["NFO:BG197"], 0.0, "quote-batch")

    asyncio.run(go())
    assert seen == [3]


def test_account_fan_outs_carry_the_callers_level():
    for mod in (orders_helpers, orders_gtt):
        src = inspect.getsource(mod)
        assert 'resource="account-fan-out"' in src and "ThreadPoolExecutor(max_workers=min" not in src
    pool = wait_stats.TimedExecutor(max_workers=1, resource="account-fan-out")
    with at_level(1):
        assert pool.submit(current_level).result() == 1
    pool.shutdown()
