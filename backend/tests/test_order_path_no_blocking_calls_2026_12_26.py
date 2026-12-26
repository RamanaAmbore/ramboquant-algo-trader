"""#56: broker place/modify/cancel calls in the async order path run off the
event loop (asyncio.to_thread); behaviour (args, errors) is unchanged."""
import ast
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

pytestmark = pytest.mark.asyncio
ROOT = Path(__file__).resolve().parents[1] / "api" / "routes"
BLOCKING = {"place_order", "modify_order", "cancel_order"}


def _direct_blocking_calls(path: Path) -> list:
    """Direct `broker.<blocking>(...)` calls lexically inside an async def."""
    tree = ast.parse(path.read_text())
    hits = []
    for fn in ast.walk(tree):
        if isinstance(fn, ast.AsyncFunctionDef):
            for n in ast.walk(fn):
                if (isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
                        and n.func.attr in BLOCKING
                        and isinstance(n.func.value, ast.Name) and n.func.value.id == "broker"):
                    hits.append((fn.name, n.lineno))
    return hits


@pytest.mark.parametrize("name", ["orders.py", "orders_place.py"])
async def test_no_direct_blocking_broker_call_in_async_order_functions(name):
    assert _direct_blocking_calls(ROOT / name) == []


async def test_cancel_route_runs_broker_cancel_off_the_loop_thread():
    from backend.api.routes.orders import OrdersController
    seen = {}
    broker = MagicMock()
    broker.cancel_order = MagicMock(side_effect=lambda *a, **k: seen.setdefault("t", threading.get_ident()))
    req = SimpleNamespace(state=SimpleNamespace(is_demo=False))
    sess = AsyncMock()
    sess.__aenter__ = AsyncMock(return_value=sess); sess.__aexit__ = AsyncMock(return_value=False)
    res = MagicMock(); res.scalar_one_or_none = MagicMock(return_value=None)
    sess.execute = AsyncMock(return_value=res)
    with patch("backend.api.routes.orders.is_admin_request", return_value=True), \
         patch("backend.api.routes.orders._broker_for", return_value=broker), \
         patch("backend.api.routes.orders.invalidate"), \
         patch("backend.api.database.async_session", return_value=sess):
        await OrdersController.cancel_order.fn(
            OrdersController(owner=None), order_id="NB0001", request=req,
            account="ZG0790", variety="regular")
    assert seen["t"] != threading.get_ident()
    broker.cancel_order.assert_called_once_with("NB0001", variety="regular")
