"""
Sprint 18 (D5) — `GET /api/agents/events/recent`'s `mode` param widened
from the original live/sim/all vocabulary to the full
live/paper/shadow/sim/replay/halt/all set, filtered through the SAME
`agent_event_mode_filter_expr()` `routes/alerts.py:alert_history` uses
(so the two endpoints can never disagree on how a NULL `mode` column
resolves).

Mirrors `test_agents_recent_events_manual_filter.py`'s own `sqlite_env`
fixture pattern (a real in-process sqlite DB, module-level `AgentEvent`
monkeypatched to a local stand-in) — a MagicMock session would return
canned rows regardless of whether the SQL filter exists, proving
nothing.
"""
from __future__ import annotations

from datetime import datetime, timezone

import pytest
import pytest_asyncio
from litestar.exceptions import HTTPException


@pytest_asyncio.fixture
async def sqlite_env():
    from unittest.mock import patch
    from sqlalchemy import Boolean, Column, DateTime, ForeignKey, Integer, JSON, String, Text
    from sqlalchemy.orm import DeclarativeBase
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

    class _Base(DeclarativeBase):
        pass

    class _Agent(_Base):
        __tablename__ = "agents"
        id       = Column(Integer, primary_key=True, autoincrement=True)
        slug     = Column(String(64), unique=True, nullable=False)
        name     = Column(String(128), nullable=False)
        kind     = Column(String(16), nullable=False, default="cycle")
        status   = Column(String(16), nullable=False, default="inactive")
        conditions = Column(JSON, nullable=False, default=dict)
        events     = Column(JSON, nullable=False, default=list)
        actions    = Column(JSON, nullable=False, default=list)
        is_system  = Column(Boolean, nullable=False, default=False)

    class _AgentEvent(_Base):
        __tablename__ = "agent_events"
        id        = Column(Integer, primary_key=True, autoincrement=True)
        agent_id  = Column(Integer, ForeignKey("agents.id", ondelete="CASCADE"), nullable=False)
        event_type = Column(String(32), nullable=False)
        trigger_condition = Column(Text, nullable=True)
        detail    = Column(Text, nullable=True)
        sim_mode  = Column(Boolean, nullable=False, default=False)
        mode      = Column(String(8), nullable=True)
        timestamp = Column(DateTime, nullable=False,
                            default=lambda: datetime.now(timezone.utc))

    engine = create_async_engine("sqlite+aiosqlite:///:memory:", echo=False)
    async with engine.begin() as conn:
        await conn.run_sync(_Base.metadata.create_all)
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    import backend.api.routes.agents as _agents_route

    patches = [
        patch.object(_agents_route, "Agent", _Agent),
        patch.object(_agents_route, "AgentEvent", _AgentEvent),
        patch.object(_agents_route, "async_session", factory),
    ]
    for p in patches:
        p.start()

    try:
        yield factory, _Agent, _AgentEvent
    finally:
        for p in patches:
            p.stop()
        async with engine.begin() as conn:
            await conn.run_sync(_Base.metadata.drop_all)
        await engine.dispose()


def _handler_fn(handler):
    return handler.fn


async def _seed_agent_with_events(factory, _Agent, _AgentEvent, rows: list[dict]) -> int:
    """Seeds one genuine agent and one AgentEvent row per `rows` entry
    (each a dict of sim_mode/mode kwargs). Returns the agent id."""
    async with factory() as s:
        agent = _Agent(slug="loss-positions-total", name="Loss guard", kind="cycle",
                        status="active", conditions={}, events=[], actions=[])
        s.add(agent)
        await s.commit()
        await s.refresh(agent)
        agent_id = agent.id
        for row in rows:
            s.add(_AgentEvent(
                agent_id=agent_id, event_type="triggered",
                trigger_condition="pnl <= -50000", detail="{}", **row,
            ))
        await s.commit()
    return agent_id


class TestModeFilterWidenedVocabulary:
    @pytest.mark.asyncio
    async def test_mode_paper_returns_only_paper_rows(self, sqlite_env):
        factory, _Agent, _AgentEvent = sqlite_env
        await _seed_agent_with_events(factory, _Agent, _AgentEvent, [
            {"sim_mode": False, "mode": "paper"},
            {"sim_mode": False, "mode": "live"},
            {"sim_mode": True, "mode": "sim"},
        ])
        from backend.api.routes.agents import AgentController
        controller = AgentController.__new__(AgentController)
        out = await _handler_fn(AgentController.get_recent_events)(controller, n=100, mode="paper")
        assert len(out) == 1
        assert out[0].trigger_condition == "pnl <= -50000"

    @pytest.mark.asyncio
    async def test_mode_halt_returns_only_halt_rows(self, sqlite_env):
        factory, _Agent, _AgentEvent = sqlite_env
        await _seed_agent_with_events(factory, _Agent, _AgentEvent, [
            {"sim_mode": False, "mode": "halt"},
            {"sim_mode": False, "mode": "live"},
        ])
        from backend.api.routes.agents import AgentController
        controller = AgentController.__new__(AgentController)
        out = await _handler_fn(AgentController.get_recent_events)(controller, n=100, mode="halt")
        assert len(out) == 1

    @pytest.mark.asyncio
    async def test_mode_replay_excludes_a_pre_sprint18_null_mode_sim_false_row(self, sqlite_env):
        """The D5 bug this sprint closes: a pre-Sprint-18 row (NULL
        mode, sim_mode=False) must NOT match mode='replay' — it
        coalesces to 'live', never a guess."""
        factory, _Agent, _AgentEvent = sqlite_env
        await _seed_agent_with_events(factory, _Agent, _AgentEvent, [
            {"sim_mode": False, "mode": None},
            {"sim_mode": False, "mode": "replay"},
        ])
        from backend.api.routes.agents import AgentController
        controller = AgentController.__new__(AgentController)
        out = await _handler_fn(AgentController.get_recent_events)(controller, n=100, mode="replay")
        assert len(out) == 1

    @pytest.mark.asyncio
    async def test_mode_live_matches_a_pre_sprint18_null_mode_sim_false_row(self, sqlite_env):
        """The same NULL row DOES match mode='live' -- a pre-Sprint-18
        live fire must not disappear from the default view."""
        factory, _Agent, _AgentEvent = sqlite_env
        await _seed_agent_with_events(factory, _Agent, _AgentEvent, [
            {"sim_mode": False, "mode": None},
        ])
        from backend.api.routes.agents import AgentController
        controller = AgentController.__new__(AgentController)
        out = await _handler_fn(AgentController.get_recent_events)(controller, n=100, mode="live")
        assert len(out) == 1

    @pytest.mark.asyncio
    async def test_mode_sim_matches_a_pre_sprint18_null_mode_sim_true_row(self, sqlite_env):
        """A pre-Sprint-18 sim row (NULL mode, sim_mode=True) must still
        resolve to 'sim' via the coalesce fallback."""
        factory, _Agent, _AgentEvent = sqlite_env
        await _seed_agent_with_events(factory, _Agent, _AgentEvent, [
            {"sim_mode": True, "mode": None},
        ])
        from backend.api.routes.agents import AgentController
        controller = AgentController.__new__(AgentController)
        out = await _handler_fn(AgentController.get_recent_events)(controller, n=100, mode="sim")
        assert len(out) == 1

    @pytest.mark.asyncio
    async def test_mode_all_returns_every_row(self, sqlite_env):
        factory, _Agent, _AgentEvent = sqlite_env
        await _seed_agent_with_events(factory, _Agent, _AgentEvent, [
            {"sim_mode": False, "mode": "paper"},
            {"sim_mode": False, "mode": "halt"},
            {"sim_mode": True, "mode": "sim"},
            {"sim_mode": False, "mode": None},
        ])
        from backend.api.routes.agents import AgentController
        controller = AgentController.__new__(AgentController)
        out = await _handler_fn(AgentController.get_recent_events)(controller, n=100, mode="all")
        assert len(out) == 4

    @pytest.mark.asyncio
    async def test_invalid_mode_raises_422(self, sqlite_env):
        from backend.api.routes.agents import AgentController
        controller = AgentController.__new__(AgentController)
        with pytest.raises(HTTPException) as exc_info:
            await _handler_fn(AgentController.get_recent_events)(controller, n=100, mode="bogus")
        assert exc_info.value.status_code == 422
