"""#197 stage 3: chase and cancel broker calls run at level 1; screen quotes
never borrow an order caller's level."""
import asyncio
import inspect
from unittest.mock import MagicMock

from backend.api.algo import actions_live, chase
from backend.api.helpers import quote_gateway
from backend.api.routes import orders_gtt
from backend.brokers.priority import current_level, order_priority


def test_chase_broker_call_is_level_one():
    assert asyncio.run(chase._run(current_level)) == 1


def test_gtt_cancel_is_level_one():
    assert "as_safety(broker.cancel_gtt)" in inspect.getsource(orders_gtt)


def test_live_cancel_wrappers_are_level_one():
    src = inspect.getsource(actions_live)
    assert "as_order(lambda: broker.cancel_order" not in src
    assert "as_safety(lambda: broker.cancel_order" in src


def test_screen_quote_does_not_carry_an_order_callers_level():
    seen = []
    broker = MagicMock()
    broker.quote.side_effect = lambda keys: seen.append(current_level()) or {}

    async def go():
        with order_priority():
            await quote_gateway.gateway_quote(broker, ["NFO:LVL197"], 0.0, "quote-batch")

    asyncio.run(go())
    assert seen == [3]
