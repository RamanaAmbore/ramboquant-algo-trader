"""#201: saving a statement without `#group` sends `group: null`, which clears
the tag; a payload that omits the field leaves it alone."""
from unittest.mock import patch

import msgspec
import pytest

from backend.api.routes.agents import AgentController, AgentUpdateRequest
from backend.tests.test_rbac_wave1_w5_agent_ownership import (
    _FakeAgentRow, _fake_request, _handler_fn, _mock_session_factory,
)


async def _save(body: bytes):
    agent = _FakeAgentRow(owner_user_id=7, actions=[], events=[], conditions={})
    agent.group_name = "hedges"
    factory, _ = _mock_session_factory(agent=agent, user_id=7)
    data = msgspec.json.decode(body, type=AgentUpdateRequest)
    with patch("backend.api.routes.agents.async_session", factory):
        await _handler_fn(AgentController.update_agent)(
            AgentController.__new__(AgentController), "t-agent", data, _fake_request("trader"))
    return agent.group_name


@pytest.mark.asyncio
@pytest.mark.parametrize("body,expected", [
    (b'{"cooldown_minutes": 45}', "hedges"),
    (b'{"group": null}', None),
    (b'{"group": "income"}', "income"),
])
async def test_group_absent_null_and_value(body, expected):
    assert await _save(body) == expected


@pytest.mark.asyncio
async def test_null_run_priority_beside_null_group_keeps_the_stored_priority():
    """#197 with #201: null clears the group but never the NOT NULL priority."""
    agent = _FakeAgentRow(owner_user_id=7, actions=[], events=[], conditions={})
    agent.group_name, agent.run_priority = "hedges", 2
    factory, _ = _mock_session_factory(agent=agent, user_id=7)
    data = msgspec.json.decode(b'{"group": null, "run_priority": null}', type=AgentUpdateRequest)
    with patch("backend.api.routes.agents.async_session", factory):
        await _handler_fn(AgentController.update_agent)(
            AgentController.__new__(AgentController), "t-agent", data, _fake_request("trader"))
    assert (agent.group_name, agent.run_priority) == (None, 2)
