"""#197 stage 3: the conn service's background tasks declare their level."""
import inspect

from backend.brokers.service import app


def test_conn_tasks_are_created_inside_a_declared_level():
    src = inspect.getsource(app)
    head, tail = src.split("with at_level(SCREEN):\n", 1)
    assert "create_task(" not in head.split("_loop = _asyncio")[-1]
    block, rest = tail.split("with at_level(BACKGROUND):\n", 1)
    assert "_ticker_watchdog()" in block and "_task_daily_ticker_cycle()" in block
    assert "_health_heartbeat()" in rest.split("\n")[0]
