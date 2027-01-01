"""Agent run priority (#197, docs/features/agent-priority.md).

`agents.run_priority` (1 first, 9 last, default 5) orders agents within one
evaluation pass. Tests run the real queries, routes and seeders against an
in-memory sqlite copy of the real `agents` table.
"""

from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import msgspec
import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.ext.compiler import compiles

from backend.api.algo import agent_engine, event_agents
from backend.api.algo.agent_engine_dispatch_helpers import _compute_topic_suppression
from backend.api.database_migrations_agents import _migrate_agents_run_priority
from backend.api.models import Agent
from backend.api.routes import agents as routes_agents
from backend.api.routes.agents_info import _agent_to_info
from backend.api.routes.agents_schemas import AgentCreateRequest, AgentUpdateRequest


@compiles(JSONB, "sqlite")
def _jsonb_on_sqlite(element, compiler, **kw):
    return "JSON"


@pytest_asyncio.fixture
async def db():
    """Real `Agent` table on sqlite, wired into every `async_session` used."""
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Agent.__table__.create)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    with (
        patch("backend.api.database.async_session", factory),
        patch.object(agent_engine, "async_session", factory),
        patch.object(routes_agents, "async_session", factory),
        patch.dict(event_agents._cache, {"at": float("-inf"), "agents": []}),
    ):
        yield factory
    await engine.dispose()


async def _add(factory, slug: str, **kw) -> int:
    row = {"slug": slug, "name": slug, "conditions": {}, "events": [],
           "actions": [], "status": "active", "kind": "cycle"}
    row.update(kw)
    async with factory() as s:
        agent = Agent(**row)
        s.add(agent)
        await s.commit()
        return agent.id


async def _get(factory, slug: str) -> Agent:
    async with factory() as s:
        return (await s.execute(select(Agent).where(Agent.slug == slug))).scalar_one()


# ── column, migration, schemas ──────────────────────────────────────────────

@pytest.mark.asyncio
async def test_column_defaults_to_five_and_is_bounded(db):
    await _add(db, "plain")
    row = await _get(db, "plain")
    assert row.run_priority == 5
    assert _agent_to_info(row).run_priority == 5
    for bad in (0, 10):
        with pytest.raises(IntegrityError):
            await _add(db, f"bad-{bad}", run_priority=bad)


@pytest.mark.asyncio
async def test_migration_is_additive_with_default_and_check():
    conn = AsyncMock()
    await _migrate_agents_run_priority(conn)
    sql = " ".join(str(c.args[0]) for c in conn.execute.await_args_list)
    assert "lock_timeout" in sql
    assert "ADD COLUMN IF NOT EXISTS run_priority SMALLINT NOT NULL DEFAULT 5" in sql
    assert "CHECK (run_priority BETWEEN 1 AND 9)" in sql


def _create_body(**kw) -> bytes:
    body = {"slug": "a", "name": "a", "conditions": {}, "events": []}
    body.update(kw)
    return msgspec.json.encode(body)


def test_schema_default_and_accepted_range():
    assert msgspec.json.decode(_create_body(), type=AgentCreateRequest).run_priority == 5
    assert msgspec.json.decode(b"{}", type=AgentUpdateRequest).run_priority is None
    for ok in (1, 9):
        assert msgspec.json.decode(
            _create_body(run_priority=ok), type=AgentCreateRequest).run_priority == ok


@pytest.mark.parametrize("bad", [0, 10, "high", 1.5, True])
def test_schema_rejects_out_of_range(bad):
    with pytest.raises(msgspec.ValidationError):
        msgspec.json.decode(_create_body(run_priority=bad), type=AgentCreateRequest)
    with pytest.raises(msgspec.ValidationError):
        msgspec.json.decode(
            msgspec.json.encode({"run_priority": bad}), type=AgentUpdateRequest)


def test_http_layer_returns_400_for_out_of_range():
    from litestar import post
    from litestar.testing import create_test_client

    @post("/x")
    async def handler(data: AgentUpdateRequest) -> dict:
        return {"v": data.run_priority}

    with create_test_client([handler]) as client:
        assert client.post("/x", json={"run_priority": 10}).status_code == 400
        assert client.post("/x", json={"run_priority": 2}).json() == {"v": 2}


# ── API create / update / read ──────────────────────────────────────────────

def _route(name: str):
    return getattr(routes_agents.AgentController, name).fn


async def _update(slug: str, **kw):
    with patch.object(routes_agents, "_age_check_mutation_auth", new=AsyncMock()):
        await _route("update_agent")(
            MagicMock(), slug, AgentUpdateRequest(**kw), MagicMock())


@pytest.mark.asyncio
async def test_create_stores_and_read_returns_priority(db):
    request = MagicMock()
    with patch.object(routes_agents, "resolve_role_from_connection", return_value="designated"):
        await _route("create_agent")(
            MagicMock(),
            AgentCreateRequest(slug="new", name="new", conditions={}, events=[],
                               run_priority=2),
            request,
        )
    assert (await _get(db, "new")).run_priority == 2
    assert (await _route("get_agent")(MagicMock(), "new")).run_priority == 2


@pytest.mark.asyncio
async def test_update_without_field_keeps_value_and_with_field_sets_it(db):
    await _add(db, "keep", run_priority=2)
    await _update("keep", name="renamed")
    assert (await _get(db, "keep")).run_priority == 2
    await _update("keep", run_priority=5)
    assert (await _get(db, "keep")).run_priority == 5


@pytest.mark.asyncio
async def test_event_agent_priority_edit_takes_effect_through_cache(db):
    await _add(db, "ev-a", kind="event")
    await _add(db, "ev-b", kind="event")
    assert [a.slug for a in await event_agents.load_agents()] == ["ev-a", "ev-b"]
    with patch.object(routes_agents, "_age_validate_event_spec"):
        await _update("ev-b", run_priority=1)
    assert [a.slug for a in await event_agents.load_agents()] == ["ev-b", "ev-a"]


# ── load order ──────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_cycle_and_event_loaders_order_by_priority_then_id(db):
    for kind in ("cycle", "event"):
        await _add(db, f"{kind}-default-1", kind=kind)
        await _add(db, f"{kind}-last", kind=kind, run_priority=9)
        await _add(db, f"{kind}-first", kind=kind, run_priority=1)
        await _add(db, f"{kind}-default-2", kind=kind)
    order = ["first", "default-1", "default-2", "last"]

    live = await agent_engine._cycle_load_agents(None)
    assert [a.slug for a in live] == [f"cycle-{n}" for n in order]
    by_id = await agent_engine._cycle_load_agents([a.id for a in live])
    assert [a.slug for a in by_id] == [f"cycle-{n}" for n in order]
    events = await event_agents.load_agents()
    assert [a.slug for a in events] == [f"event-{n}" for n in order]


@pytest.mark.asyncio
async def test_run_cycle_evaluates_and_dispatches_priority_first(db):
    await _add(db, "older-default")
    await _add(db, "newer-first", run_priority=1)
    agent_engine._V2_LATCH.clear()
    evaluated: list[str] = []
    dispatched: list[str] = []

    async def _process(agent, **kw):
        evaluated.append(agent.slug)
        kw["pending_dispatches"].append({"agent": agent, "matches": []})

    async def _dispatch(entry, *a, **kw):
        dispatched.append(entry["agent"].slug)

    with (
        patch.object(agent_engine, "_cycle_process_agent", new=_process),
        patch.object(agent_engine, "_ae_dispatch_survivor_entry", new=_dispatch),
        patch.object(agent_engine, "_build_context", return_value={"nse_open": True}),
        patch.object(agent_engine, "_v2_cfg", return_value={}),
    ):
        await agent_engine.run_cycle(
            context={"now": datetime(2026, 7, 13, 10, 0, tzinfo=timezone.utc)})

    assert evaluated == ["newer-first", "older-default"]
    assert dispatched == ["newer-first", "older-default"]


# ── topic suppression ───────────────────────────────────────────────────────

def _pending(agent_id: int, priority: int) -> dict:
    agent = MagicMock(id=agent_id, slug=f"a{agent_id}", tier="high",
                      topic="t", actions=[], run_priority=priority)
    return {"agent": agent, "matches": [agent_id]}


@pytest.mark.parametrize("load_order", [[1, 2, 3], [3, 2, 1], [2, 3, 1]])
def test_suppression_survivor_and_merge_order_ignore_run_priority(load_order):
    pending = [_pending(i, p) for p, i in enumerate(load_order, start=1)]
    suppressed, merged = _compute_topic_suppression(pending)
    assert suppressed == {2: "a1", 3: "a1"}
    assert merged == {1: [2, 3]}
    # Dispatch order (the pending list itself) is left as loaded.
    assert [e["agent"].id for e in pending] == load_order


# ── seeding never overwrites a user's value ─────────────────────────────────

@pytest.mark.asyncio
async def test_builtin_resync_keeps_user_value(db):
    agent_def = next(a for a in agent_engine.BUILTIN_AGENTS if "order_class" not in a)
    row = agent_engine._ae_build_agent_row(agent_def)
    async with db() as s:
        s.add(row)
        await s.commit()
    assert (await _get(db, agent_def["slug"])).run_priority == 5
    async with db() as s:
        existing = (await s.execute(
            select(Agent).where(Agent.slug == agent_def["slug"]))).scalar_one()
        existing.run_priority = 2
        agent_engine._ae_sync_existing_builtin(existing, {**agent_def, "run_priority": 9})
        await s.commit()
    assert (await _get(db, agent_def["slug"])).run_priority == 2


@pytest.mark.asyncio
async def test_event_reseed_update_keeps_user_value_and_hash(db):
    with patch.object(event_agents, "SEEDED_AGENTS", [event_agents.ERROR_AGENT]):
        await event_agents.seed_event_agents()
        slug = event_agents.ERROR_AGENT["slug"]
        seeded = await _get(db, slug)
        assert seeded.run_priority == 5
        async with db() as s:
            row = await s.get(Agent, seeded.id)
            row.run_priority = 2
            await s.commit()
        # Age the row so the next seed run takes the rewrite branch.
        async with db() as s:
            row = await s.get(Agent, seeded.id)
            row.seed_version = event_agents.SEED_VERSION - 1
            await s.commit()
        # A priority edit is not a content edit: still a plain 'update'.
        assert event_agents.seed_action(await _get(db, slug)) == "update"
        await event_agents.seed_event_agents()
    after = await _get(db, slug)
    assert after.run_priority == 2
    assert after.seed_version == event_agents.SEED_VERSION
    assert after.seed_spec_hash == seeded.seed_spec_hash
