"""#197 stage 4: urgent records are delivered first, off the default pool."""
import asyncio
import threading
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import AsyncMock, patch

from backend.api.algo import event_agents
from backend.api.helpers import alert_delivery

INFO = {"level": "INFO", "extra": {}, "message": "a"}
CRIT = {"level": "CRITICAL", "extra": {}, "message": "b"}
ACT = {"level": "WARNING", "extra": {"action_required": True}, "message": "c"}


def test_urgent_records_lead_and_order_is_kept():
    assert alert_delivery.urgent_first([INFO, CRIT, ACT]) == [[CRIT, ACT], [INFO]]
    assert alert_delivery.urgent_first([INFO]) == [[INFO]]
    assert alert_delivery.urgent_first([]) == []


def test_send_does_not_wait_for_the_default_pool():
    release = threading.Event()

    async def go():
        loop = asyncio.get_running_loop()
        loop.set_default_executor(ThreadPoolExecutor(max_workers=1))
        parked = loop.run_in_executor(None, release.wait, 5)
        name = await asyncio.wait_for(alert_delivery.send_off_loop(
            lambda: threading.current_thread().name), 1)
        release.set()
        await parked
        return name

    try:
        assert asyncio.run(go()).startswith("ramboq-alert")
    finally:
        release.set()


async def test_dispatch_rows_dispatches_the_urgent_batch_first():
    seen = []

    async def dispatch(records, agents):
        seen.append([r["message"] for r in records])

    with patch.object(event_agents, "load_agents", AsyncMock(return_value=["agent"])), \
            patch.object(event_agents, "dispatch", dispatch), \
            patch.object(event_agents, "_run_unrouted_catch_all"):
        await event_agents.dispatch_rows([dict(INFO), dict(CRIT)])
    assert seen == [["b"], ["a"]]


async def test_a_loss_breach_record_of_a_critical_agent_is_sent_first():
    """The shape `events._emit_breach_record` logs: INFO level, agent tier."""
    breach = {"level": "INFO", "message": "loss", "extra": {
        "tags": ["agent"], "alert_event": "breach", "agent_slug": "loss-x",
        "tier": "critical", "channels": []}}
    seen = []

    async def dispatch(records, agents):
        seen.append([r["message"] for r in records])

    with patch.object(event_agents, "load_agents", AsyncMock(return_value=["agent"])), \
            patch.object(event_agents, "dispatch", dispatch), \
            patch.object(event_agents, "_run_unrouted_catch_all"):
        await event_agents.dispatch_rows([dict(INFO), breach])
    assert seen == [["loss"], ["a"]]
