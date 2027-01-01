"""Wave 1 / W5 — any `trader` could edit/activate/deactivate/delete ANY
agent, including a built-in risk guard, with no ownership check at all;
`disable_any_agent` (designated/risk) was checked nowhere in the codebase.

Confirmed gap: `agents.py` `update_agent`/`activate_agent`/`deactivate_
agent`/`delete_agent` took a slug and never compared an owner. The cap
name `manage_own_agents` (designated, trader) implies ownership scoping
the code never enforced — a trader could rewrite a BUILTIN loss-guard's
own DO clause to `cancel_all_orders scope=total` with `trade_mode=live`,
a second, agent-mediated path around W4's exact fix. Separately,
`disable_any_agent` (designated, risk) had zero call sites anywhere.

Fix, two parts:
  1. `Agent.owner_user_id` (nullable FK to `users.id`, mirrors
     `Strategy.owner_user_id`'s exact shape). NO backfill — every
     pre-existing row (every builtin included) stays NULL. A `trader`
     is refused on a NULL-owner row, same as a row owned by a DIFFERENT
     trader (the safer of the two choices the plan called out — see
     `database.py:_migrate_agents_owner_user_id`'s own docstring).
     `_age_check_mutation_auth` (agents.py) is the single enforcement
     point: `designated` bypasses unconditionally; a built-in agent
     (`_age_is_builtin_agent`) refuses every `trader` regardless of
     ownership; otherwise a `trader` must own the row.
  2. `disable_any_agent` is wired for real on the deactivate path ONLY
     (`cap_guard_any`/`require_any_capability` in `rbac.py`, OR
     semantics across two caps) — `risk` can deactivate ANY agent,
     including a builtin or another trader's, but CANNOT
     update/activate/delete one it doesn't own.

MCP's `lab.py:_res_flip_agent_status_db`/`_res_apply_agent_update_db`
call the SAME `_age_check_mutation_auth` (function-local import, no
duplicated ownership logic) — proven here with real end-to-end tests
through that chain.

`/interpret`'s `agent config`/`agent ai create`/`agent ai refine` are
`update_agent`/`create_agent` under another name and get the identical
treatment (`_cmd_config`/`_cmd_ai_create`/`_cmd_ai_refine`).

Residuals, explicitly NOT fixed here (see the session's own final report
for the full list): a trader can still author/own an agent with
`cancel_all_orders scope=total` + `trade_mode=live` on THEIR OWN row —
ownership closes "edit someone else's/a builtin's agent", not "what a
trader may configure on an agent they genuinely own" (explicitly
confirmed in-scope-boundary by the plan's own text, tested below as a
still-succeeds regression). `agent fire` is left ungated (never persists
a row; force_paper=True makes it incapable of a live action on prod or
dev regardless of caller).
"""
from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from litestar.exceptions import HTTPException, PermissionDeniedException


def _fake_request(role: str | None, sub: str | None = "someone"):
    req = MagicMock()
    req.state.token_payload = {"role": role, "sub": sub} if role else None
    return req


def _handler_fn(handler):
    return handler.fn


class _FakeAgentRow:
    """Plain settable object standing in for the Agent ORM row — same
    shape convention as every other agents.py test file's own
    `_FakeAgentRow`."""
    def __init__(self, **kw):
        self.id = 1
        self.slug = "t-agent"
        self.name = "Test"
        self.long_name = None
        self.description = ""
        self.conditions = {}
        self.events = []
        self.actions = []
        self.scope = "total"
        self.schedule = "market_hours"
        self.cooldown_minutes = 30
        self.fire_at_time = None
        self.status = "inactive"
        self.last_triggered_at = None
        self.trigger_count = 0
        self.last_error = None
        self.is_system = False
        self.lifespan_type = "persistent"
        self.lifespan_max_fires = None
        self.lifespan_expires_at = None
        self.trade_mode = "paper"
        self.debounce_minutes = 0
        self.tags = []
        self.blackout_windows = []
        self.kind = "cycle"
        self.tier = "medium"
        self.topic = "general"
        self.cli_source = None
        self.group_name = None
        self.condition_first_true_at = None
        self.owner_user_id = None
        self.preamble = []
        self.preamble_fired_at = None
        self.preamble_alert_last_fired_at = None
        for k, v in kw.items():
            setattr(self, k, v)


def _owner_lookup_session(user_id):
    """A MagicMock async session whose `execute()` ALWAYS resolves to
    `user_id` — for tests that call `_age_check_mutation_auth` directly
    (no preceding agent-fetch call), where the only `session.execute`
    this function itself issues is the owner lookup."""
    session = MagicMock()
    result = MagicMock()
    result.scalar_one_or_none = MagicMock(return_value=user_id)
    session.execute = AsyncMock(return_value=result)
    return session


def _mock_session_factory(*, agent=None, user_id=None):
    """A MagicMock async_session() whose execute() dispatches on the
    statement's own target: a `select(Agent)...` style call returns
    `agent`; a `select(User.id)...` call returns `user_id` (the
    trader-ownership lookup `_age_resolve_actor_user_id` performs).
    Distinguishing by call ORDER (first call = agent fetch, any
    subsequent call = the owner lookup) matches every real call site in
    agents.py, which always fetches the agent row before resolving the
    actor."""
    session = MagicMock()
    session.commit = AsyncMock()
    session.refresh = AsyncMock()
    session.add = MagicMock()
    session.delete = AsyncMock()

    calls = {"n": 0}

    async def _execute(*a, **k):
        calls["n"] += 1
        result = MagicMock()
        if calls["n"] == 1:
            result.scalar_one_or_none = MagicMock(return_value=agent)
        else:
            result.scalar_one_or_none = MagicMock(return_value=user_id)
        return result

    session.execute = AsyncMock(side_effect=_execute)

    cm = MagicMock()
    cm.__aenter__ = AsyncMock(return_value=session)
    cm.__aexit__ = AsyncMock(return_value=False)
    return MagicMock(return_value=cm), session


# ═══════════════════════════════════════════════════════════════════════
# 1. Migration — `_migrate_agents_owner_user_id`
# ═══════════════════════════════════════════════════════════════════════

class _FakeTxConn:
    def __init__(self):
        self.executed: list[str] = []

    async def execute(self, stmt, *a, **k):
        self.executed.append(str(stmt))
        return MagicMock()


class TestMigrateAgentsOwnerUserId:
    def test_statement_shape(self):
        """Nullable FK to users.id, ON DELETE SET NULL, indexed,
        lock_timeout set, idempotent IF NOT EXISTS on both the column
        and the index."""
        import backend.api.database as dbmod
        conn = _FakeTxConn()
        asyncio.run(dbmod._migrate_agents_owner_user_id(conn))

        joined = "\n".join(conn.executed)
        assert "ADD COLUMN IF NOT EXISTS owner_user_id INTEGER" in joined
        assert "REFERENCES users(id) ON DELETE SET NULL" in joined
        assert "CREATE INDEX IF NOT EXISTS ix_agents_owner_user_id" in joined
        assert "ON agents (owner_user_id)" in joined
        assert any("lock_timeout" in s for s in conn.executed)
        assert not any("CONCURRENTLY" in s for s in conn.executed), (
            "CONCURRENTLY inside a transactional ADD COLUMN step would "
            "crash init_db()"
        )

    def test_running_twice_is_a_no_op_shape(self):
        """IF NOT EXISTS on both statements — calling it twice issues the
        identical idempotent SQL both times (no CREATE TABLE/DROP, no
        unconditional ALTER)."""
        import backend.api.database as dbmod
        conn = _FakeTxConn()
        asyncio.run(dbmod._migrate_agents_owner_user_id(conn))
        first = list(conn.executed)
        asyncio.run(dbmod._migrate_agents_owner_user_id(conn))
        second = conn.executed[len(first):]
        assert first == second

    def test_wired_into_init_db_before_the_must_run_last_migration(self):
        """Structural guard: the new migration call must appear inside
        init_db()'s transactional block, strictly BEFORE
        `_migrate_drop_order_templates_and_bracket_columns(conn)` (which
        that function's own comment says MUST run last)."""
        import inspect
        import backend.api.database as dbmod
        src = inspect.getsource(dbmod.migrate_schema)
        lines = src.splitlines()
        begin_idx = next(
            i for i, l in enumerate(lines)
            if "async with engine.begin() as conn:" in l
        )
        begin_indent = len(lines[begin_idx]) - len(lines[begin_idx].lstrip())

        owner_idx = next(
            i for i, l in enumerate(lines)
            if "_migrate_agents_owner_user_id(conn)" in l
        )
        owner_indent = len(lines[owner_idx]) - len(lines[owner_idx].lstrip())
        last_idx = next(
            i for i, l in enumerate(lines)
            if "_migrate_drop_order_templates_and_bracket_columns(conn)" in l
        )

        assert owner_idx > begin_idx and owner_indent > begin_indent, (
            "_migrate_agents_owner_user_id(conn) must run INSIDE the "
            "engine.begin() transactional block"
        )
        assert owner_idx < last_idx, (
            "_migrate_agents_owner_user_id(conn) must run BEFORE the "
            "migration that must run last"
        )

    def test_agent_model_has_owner_user_id_column_nullable_default_none(self):
        from backend.api.models import Agent
        col = Agent.__table__.columns["owner_user_id"]
        assert col.nullable is True
        agent = Agent()
        assert getattr(agent, "owner_user_id", None) is None


# ═══════════════════════════════════════════════════════════════════════
# 2. `cap_guard_any` / `require_any_capability` — OR-semantics guard
# ═══════════════════════════════════════════════════════════════════════

class TestCapGuardAny:
    def test_fails_fast_on_unknown_capability_at_decoration_time(self):
        from backend.api.rbac import cap_guard_any
        with pytest.raises(ValueError):
            cap_guard_any("manage_own_agents", "not_a_real_capability")

    @pytest.mark.asyncio
    async def test_trader_admitted_via_manage_own_agents(self):
        from backend.api.rbac import require_any_capability
        conn = MagicMock()
        conn.state.token_payload = {"role": "trader"}
        with patch("backend.api.auth_guard.jwt_guard", new=AsyncMock()), \
             patch("backend.api.auth_guard.auth_or_demo_guard", new=AsyncMock()):
            await require_any_capability(
                conn, ("manage_own_agents", "disable_any_agent"),
            )  # must not raise

    @pytest.mark.asyncio
    async def test_risk_admitted_via_disable_any_agent(self):
        from backend.api.rbac import require_any_capability
        conn = MagicMock()
        conn.state.token_payload = {"role": "risk"}
        with patch("backend.api.auth_guard.jwt_guard", new=AsyncMock()), \
             patch("backend.api.auth_guard.auth_or_demo_guard", new=AsyncMock()):
            await require_any_capability(
                conn, ("manage_own_agents", "disable_any_agent"),
            )  # must not raise

    @pytest.mark.asyncio
    async def test_partner_rejected_holds_neither_cap(self):
        from backend.api.rbac import require_any_capability
        conn = MagicMock()
        conn.state.token_payload = {"role": "partner"}
        with patch("backend.api.auth_guard.jwt_guard", new=AsyncMock()), \
             patch("backend.api.auth_guard.auth_or_demo_guard", new=AsyncMock()):
            with pytest.raises(PermissionDeniedException):
                await require_any_capability(
                    conn, ("manage_own_agents", "disable_any_agent"),
                )

    @pytest.mark.asyncio
    async def test_admin_rejected_holds_neither_cap(self):
        """Confirms the plan's own open sub-question is moot: `admin`
        holds neither `manage_own_agents` nor `disable_any_agent` in the
        cap matrix today, so it was already excluded from agent
        mutation before this fix, and stays excluded after it."""
        from backend.api.rbac import require_any_capability
        conn = MagicMock()
        conn.state.token_payload = {"role": "admin"}
        with patch("backend.api.auth_guard.jwt_guard", new=AsyncMock()), \
             patch("backend.api.auth_guard.auth_or_demo_guard", new=AsyncMock()):
            with pytest.raises(PermissionDeniedException):
                await require_any_capability(
                    conn, ("manage_own_agents", "disable_any_agent"),
                )

    @pytest.mark.asyncio
    async def test_unknown_capability_raises_value_error_at_call_time(self):
        from backend.api.rbac import require_any_capability
        conn = MagicMock()
        with pytest.raises(ValueError):
            await require_any_capability(conn, ("not_a_real_capability",))


# ═══════════════════════════════════════════════════════════════════════
# 3. `_age_check_mutation_auth` — every branch, in isolation
# ═══════════════════════════════════════════════════════════════════════

class TestAgeCheckMutationAuth:
    @pytest.mark.asyncio
    async def test_designated_bypasses_unconditionally(self):
        from backend.api.routes.agents import _age_check_mutation_auth
        agent = _FakeAgentRow(owner_user_id=None, is_system=True)
        session = MagicMock()
        req = _fake_request("designated")
        await _age_check_mutation_auth(session, req, agent)  # must not raise
        session.execute.assert_not_called()

    @pytest.mark.asyncio
    async def test_trader_owning_the_row_is_admitted(self):
        from backend.api.routes.agents import _age_check_mutation_auth
        agent = _FakeAgentRow(owner_user_id=42)
        s = _owner_lookup_session(42)
        await _age_check_mutation_auth(s, _fake_request("trader"), agent)

    @pytest.mark.asyncio
    async def test_trader_not_owning_the_row_is_refused(self):
        from backend.api.routes.agents import _age_check_mutation_auth
        agent = _FakeAgentRow(owner_user_id=99)
        s = _owner_lookup_session(42)
        with pytest.raises(HTTPException) as exc_info:
            await _age_check_mutation_auth(s, _fake_request("trader"), agent)
        assert exc_info.value.status_code == 403

    @pytest.mark.asyncio
    async def test_trader_on_unowned_null_row_is_refused(self):
        """The chosen backfill semantic: NULL owner is treated the SAME
        as "owned by someone else" — never "any trader may touch it"."""
        from backend.api.routes.agents import _age_check_mutation_auth
        agent = _FakeAgentRow(owner_user_id=None)
        s = _owner_lookup_session(42)
        with pytest.raises(HTTPException) as exc_info:
            await _age_check_mutation_auth(s, _fake_request("trader"), agent)
        assert exc_info.value.status_code == 403

    @pytest.mark.asyncio
    async def test_trader_on_builtin_is_refused_even_if_owner_matches(self):
        """Defense in depth: a builtin agent refuses a trader regardless
        of `owner_user_id` — it should never be non-NULL for a builtin
        in practice, but the check doesn't rely on that."""
        from backend.api.routes.agents import _age_check_mutation_auth
        agent = _FakeAgentRow(owner_user_id=42, is_system=True)
        s = _owner_lookup_session(42)
        with pytest.raises(HTTPException) as exc_info:
            await _age_check_mutation_auth(s, _fake_request("trader"), agent)
        assert exc_info.value.status_code == 403
        assert "built-in" in exc_info.value.detail.lower()

    @pytest.mark.asyncio
    async def test_seeded_event_agent_slug_is_also_treated_as_builtin(self):
        from backend.api.routes.agents import _age_check_mutation_auth
        from backend.api.algo.event_agents import SEEDED_AGENTS
        seeded_slug = SEEDED_AGENTS[0]["slug"]
        agent = _FakeAgentRow(
            owner_user_id=42, is_system=False, kind="event", slug=seeded_slug,
        )
        s = _owner_lookup_session(42)
        with pytest.raises(HTTPException) as exc_info:
            await _age_check_mutation_auth(s, _fake_request("trader"), agent)
        assert exc_info.value.status_code == 403

    @pytest.mark.asyncio
    async def test_risk_without_allow_disable_any_is_refused(self):
        """`risk` holds `disable_any_agent`, but NOT `manage_own_agents`
        — without the `allow_disable_any=True` flag (update/activate/
        delete never pass it), `risk` is refused like any other
        non-trader, non-designated role."""
        from backend.api.routes.agents import _age_check_mutation_auth
        agent = _FakeAgentRow(owner_user_id=99)
        session = MagicMock()
        with pytest.raises(HTTPException) as exc_info:
            await _age_check_mutation_auth(session, _fake_request("risk"), agent)
        assert exc_info.value.status_code == 403

    @pytest.mark.asyncio
    async def test_risk_with_allow_disable_any_bypasses_ownership_and_builtin(self):
        from backend.api.routes.agents import _age_check_mutation_auth
        agent = _FakeAgentRow(owner_user_id=99, is_system=True)
        session = MagicMock()
        await _age_check_mutation_auth(
            session, _fake_request("risk"), agent, allow_disable_any=True,
        )  # must not raise
        session.execute.assert_not_called()

    @pytest.mark.asyncio
    async def test_partner_is_refused_outright(self):
        """Defensive fallback branch: a role that is neither designated,
        nor trader, nor (for deactivate) risk never falls through to the
        ownership check — it is refused immediately."""
        from backend.api.routes.agents import _age_check_mutation_auth
        agent = _FakeAgentRow(owner_user_id=None)
        session = MagicMock()
        with pytest.raises(HTTPException) as exc_info:
            await _age_check_mutation_auth(session, _fake_request("partner"), agent)
        assert exc_info.value.status_code == 403
        session.execute.assert_not_called()

    @pytest.mark.asyncio
    async def test_unresolvable_actor_is_refused(self):
        """A trader-role JWT whose `sub` no longer resolves to a real
        `User` row (deleted user, stale token) must fail CLOSED, never
        be treated as "no owner to check against"."""
        from backend.api.routes.agents import _age_check_mutation_auth
        agent = _FakeAgentRow(owner_user_id=42)
        s = _owner_lookup_session(None)
        with pytest.raises(HTTPException) as exc_info:
            await _age_check_mutation_auth(s, _fake_request("trader"), agent)
        assert exc_info.value.status_code == 403


# ═══════════════════════════════════════════════════════════════════════
# 4. REST routes — update_agent / activate_agent / deactivate_agent /
#    delete_agent, end to end through the real handler
# ═══════════════════════════════════════════════════════════════════════

class TestUpdateAgentOwnership:
    @pytest.mark.asyncio
    async def test_trader_can_update_an_agent_they_own(self):
        from backend.api.routes.agents import AgentController, AgentUpdateRequest
        agent = _FakeAgentRow(owner_user_id=7, actions=[], events=[], conditions={})
        session_factory, session = _mock_session_factory(agent=agent, user_id=7)
        controller = AgentController.__new__(AgentController)
        data = AgentUpdateRequest(cooldown_minutes=45)

        with patch("backend.api.routes.agents.async_session", session_factory):
            result = await _handler_fn(AgentController.update_agent)(
                controller, "t-agent", data, _fake_request("trader"),
            )

        assert result == {"detail": "Agent 't-agent' updated"}
        assert agent.cooldown_minutes == 45

    @pytest.mark.asyncio
    async def test_trader_cannot_update_a_different_traders_agent(self):
        from backend.api.routes.agents import AgentController, AgentUpdateRequest
        agent = _FakeAgentRow(owner_user_id=7, cooldown_minutes=30)
        session_factory, session = _mock_session_factory(agent=agent, user_id=8)
        controller = AgentController.__new__(AgentController)
        data = AgentUpdateRequest(cooldown_minutes=45)

        with patch("backend.api.routes.agents.async_session", session_factory):
            with pytest.raises(HTTPException) as exc_info:
                await _handler_fn(AgentController.update_agent)(
                    controller, "t-agent", data, _fake_request("trader"),
                )

        assert exc_info.value.status_code == 403
        assert agent.cooldown_minutes == 30, "unauthorized update must never land"

    @pytest.mark.asyncio
    async def test_trader_cannot_update_an_unowned_legacy_agent(self):
        from backend.api.routes.agents import AgentController, AgentUpdateRequest
        agent = _FakeAgentRow(owner_user_id=None, cooldown_minutes=30)
        session_factory, session = _mock_session_factory(agent=agent, user_id=8)
        controller = AgentController.__new__(AgentController)
        data = AgentUpdateRequest(cooldown_minutes=45)

        with patch("backend.api.routes.agents.async_session", session_factory):
            with pytest.raises(HTTPException) as exc_info:
                await _handler_fn(AgentController.update_agent)(
                    controller, "t-agent", data, _fake_request("trader"),
                )

        assert exc_info.value.status_code == 403
        assert agent.cooldown_minutes == 30

    @pytest.mark.asyncio
    async def test_trader_owned_update_may_set_live_firm_wide_scope(self):
        """Explicitly in-scope boundary (confirmed against the plan's own
        text): ownership closes "edit someone else's/a builtin's agent",
        never "what a trader may configure on an agent they genuinely
        own". A trader-authored update setting trade_mode='live' and a
        firm-wide scope='total' action on an OWNED agent still succeeds
        — this is NOT re-litigated by this fix. (Flagged as a residual
        risk in the final report — Wave 2's own clamp-fan-out-to-
        assigned-accounts item is the real fix for this, not W5.)"""
        from backend.api.routes.agents import AgentController, AgentUpdateRequest
        agent = _FakeAgentRow(
            owner_user_id=7, trade_mode="paper", scope="per_account",
            actions=[], events=[], conditions={},
        )
        session_factory, session = _mock_session_factory(agent=agent, user_id=7)
        controller = AgentController.__new__(AgentController)
        data = AgentUpdateRequest(
            trade_mode="live", scope="total",
            actions=[{"type": "cancel_all_orders", "params": {}}],
        )

        with patch("backend.api.routes.agents.async_session", session_factory):
            result = await _handler_fn(AgentController.update_agent)(
                controller, "t-agent", data, _fake_request("trader"),
            )

        assert result == {"detail": "Agent 't-agent' updated"}
        assert agent.trade_mode == "live"
        assert agent.scope == "total"

    @pytest.mark.asyncio
    async def test_designated_can_update_any_agent_including_a_different_owner(self):
        from backend.api.routes.agents import AgentController, AgentUpdateRequest
        agent = _FakeAgentRow(owner_user_id=7, cooldown_minutes=30)
        session_factory, session = _mock_session_factory(agent=agent, user_id=999)
        controller = AgentController.__new__(AgentController)
        data = AgentUpdateRequest(cooldown_minutes=45)

        with patch("backend.api.routes.agents.async_session", session_factory):
            result = await _handler_fn(AgentController.update_agent)(
                controller, "t-agent", data, _fake_request("designated"),
            )

        assert result == {"detail": "Agent 't-agent' updated"}
        assert agent.cooldown_minutes == 45

    @pytest.mark.asyncio
    async def test_admin_is_refused_at_the_guard_before_the_handler_body(self):
        """`admin` holds neither `manage_own_agents` nor
        `disable_any_agent` — refused by `cap_guard`, never reaching the
        handler body at all. Exercised via `require_capability` directly
        (the same function `cap_guard("manage_own_agents")` chains
        through), matching this file's own imperative-guard convention."""
        from backend.api.rbac import require_capability
        with patch("backend.api.auth_guard.jwt_guard", new=AsyncMock()), \
             patch("backend.api.auth_guard.auth_or_demo_guard", new=AsyncMock()):
            with pytest.raises(PermissionDeniedException):
                await require_capability(_fake_request("admin"), "manage_own_agents")


class TestActivateAgentOwnership:
    @pytest.mark.asyncio
    async def test_trader_can_activate_an_agent_they_own(self):
        from backend.api.routes.agents import AgentController
        agent = _FakeAgentRow(owner_user_id=7, status="inactive")
        session_factory, session = _mock_session_factory(agent=agent, user_id=7)
        controller = AgentController.__new__(AgentController)

        with patch("backend.api.routes.agents.async_session", session_factory):
            result = await _handler_fn(AgentController.activate_agent)(
                controller, "t-agent", _fake_request("trader"),
            )

        assert result == {"detail": "Agent 't-agent' activated"}
        assert agent.status == "active"

    @pytest.mark.asyncio
    async def test_trader_cannot_activate_a_different_traders_agent(self):
        from backend.api.routes.agents import AgentController
        agent = _FakeAgentRow(owner_user_id=7, status="inactive")
        session_factory, session = _mock_session_factory(agent=agent, user_id=8)
        controller = AgentController.__new__(AgentController)

        with patch("backend.api.routes.agents.async_session", session_factory):
            with pytest.raises(HTTPException) as exc_info:
                await _handler_fn(AgentController.activate_agent)(
                    controller, "t-agent", _fake_request("trader"),
                )

        assert exc_info.value.status_code == 403
        assert agent.status == "inactive"

    @pytest.mark.asyncio
    async def test_trader_cannot_activate_an_unowned_builtin(self):
        from backend.api.routes.agents import AgentController
        agent = _FakeAgentRow(owner_user_id=None, is_system=True, status="inactive")
        session_factory, session = _mock_session_factory(agent=agent, user_id=8)
        controller = AgentController.__new__(AgentController)

        with patch("backend.api.routes.agents.async_session", session_factory):
            with pytest.raises(HTTPException) as exc_info:
                await _handler_fn(AgentController.activate_agent)(
                    controller, "t-agent", _fake_request("trader"),
                )

        assert exc_info.value.status_code == 403
        assert agent.status == "inactive"

    @pytest.mark.asyncio
    async def test_risk_cannot_activate_any_agent(self):
        """Part 2's scope is deactivate-ONLY — activate never passes
        `allow_disable_any`, so `risk` (which doesn't hold
        `manage_own_agents`) can never reach this handler at all."""
        from backend.api.rbac import require_capability
        with patch("backend.api.auth_guard.jwt_guard", new=AsyncMock()), \
             patch("backend.api.auth_guard.auth_or_demo_guard", new=AsyncMock()):
            with pytest.raises(PermissionDeniedException):
                await require_capability(_fake_request("risk"), "manage_own_agents")

    @pytest.mark.asyncio
    async def test_designated_can_activate_any_agent(self):
        from backend.api.routes.agents import AgentController
        agent = _FakeAgentRow(owner_user_id=7, status="inactive")
        session_factory, session = _mock_session_factory(agent=agent, user_id=999)
        controller = AgentController.__new__(AgentController)

        with patch("backend.api.routes.agents.async_session", session_factory):
            result = await _handler_fn(AgentController.activate_agent)(
                controller, "t-agent", _fake_request("designated"),
            )

        assert result == {"detail": "Agent 't-agent' activated"}
        assert agent.status == "active"


class TestDeactivateAgentOwnershipAndDisableAny:
    @pytest.mark.asyncio
    async def test_trader_can_deactivate_an_agent_they_own(self):
        from backend.api.routes.agents import AgentController
        agent = _FakeAgentRow(owner_user_id=7, status="active")
        session_factory, session = _mock_session_factory(agent=agent, user_id=7)
        controller = AgentController.__new__(AgentController)

        with patch("backend.api.routes.agents.async_session", session_factory):
            result = await _handler_fn(AgentController.deactivate_agent)(
                controller, "t-agent", _fake_request("trader"),
            )

        assert result == {"detail": "Agent 't-agent' deactivated"}
        assert agent.status == "inactive"

    @pytest.mark.asyncio
    async def test_trader_cannot_deactivate_a_different_traders_agent(self):
        from backend.api.routes.agents import AgentController
        agent = _FakeAgentRow(owner_user_id=7, status="active")
        session_factory, session = _mock_session_factory(agent=agent, user_id=8)
        controller = AgentController.__new__(AgentController)

        with patch("backend.api.routes.agents.async_session", session_factory):
            with pytest.raises(HTTPException) as exc_info:
                await _handler_fn(AgentController.deactivate_agent)(
                    controller, "t-agent", _fake_request("trader"),
                )

        assert exc_info.value.status_code == 403
        assert agent.status == "active"

    @pytest.mark.asyncio
    async def test_risk_can_deactivate_a_different_traders_agent(self):
        """Part 2's core new capability: `risk` can kill ANY agent,
        including one owned by a DIFFERENT trader."""
        from backend.api.routes.agents import AgentController
        agent = _FakeAgentRow(owner_user_id=7, status="active")
        session_factory, session = _mock_session_factory(agent=agent, user_id=None)
        controller = AgentController.__new__(AgentController)

        with patch("backend.api.routes.agents.async_session", session_factory):
            result = await _handler_fn(AgentController.deactivate_agent)(
                controller, "t-agent", _fake_request("risk"),
            )

        assert result == {"detail": "Agent 't-agent' deactivated"}
        assert agent.status == "inactive"

    @pytest.mark.asyncio
    async def test_risk_can_deactivate_a_builtin_agent(self):
        """Part 2's second new capability: `risk` can kill a BUILTIN
        agent (e.g. a runaway loss guard) — the one case a plain trader
        is unconditionally refused on."""
        from backend.api.routes.agents import AgentController
        agent = _FakeAgentRow(owner_user_id=None, is_system=True, status="active")
        session_factory, session = _mock_session_factory(agent=agent, user_id=None)
        controller = AgentController.__new__(AgentController)

        with patch("backend.api.routes.agents.async_session", session_factory):
            result = await _handler_fn(AgentController.deactivate_agent)(
                controller, "t-agent", _fake_request("risk"),
            )

        assert result == {"detail": "Agent 't-agent' deactivated"}
        assert agent.status == "inactive"

    @pytest.mark.asyncio
    async def test_designated_can_deactivate_any_agent(self):
        from backend.api.routes.agents import AgentController
        agent = _FakeAgentRow(owner_user_id=7, status="active")
        session_factory, session = _mock_session_factory(agent=agent, user_id=999)
        controller = AgentController.__new__(AgentController)

        with patch("backend.api.routes.agents.async_session", session_factory):
            result = await _handler_fn(AgentController.deactivate_agent)(
                controller, "t-agent", _fake_request("designated"),
            )

        assert result == {"detail": "Agent 't-agent' deactivated"}
        assert agent.status == "inactive"

    @pytest.mark.asyncio
    async def test_partner_cannot_reach_the_deactivate_route_at_all(self):
        from backend.api.rbac import require_any_capability
        with patch("backend.api.auth_guard.jwt_guard", new=AsyncMock()), \
             patch("backend.api.auth_guard.auth_or_demo_guard", new=AsyncMock()):
            with pytest.raises(PermissionDeniedException):
                await require_any_capability(
                    _fake_request("partner"),
                    ("manage_own_agents", "disable_any_agent"),
                )

    def test_deactivate_route_guard_is_cap_guard_any_not_cap_guard(self):
        """Structural guard: the REST route's own `guards=[...]` must be
        `cap_guard_any(...)`, not a plain `cap_guard("manage_own_agents")`
        — the latter would 403 `risk` before this handler ever ran."""
        from backend.api.routes.agents import AgentController
        guard_names = {
            g.__name__ for g in AgentController.deactivate_agent.guards
        }
        assert any("cap_guard_any" in n for n in guard_names)


class TestDeleteAgentOwnership:
    @pytest.mark.asyncio
    async def test_trader_can_delete_an_agent_they_own(self):
        from backend.api.routes.agents import AgentController
        agent = _FakeAgentRow(owner_user_id=7, kind="cycle", is_system=False)
        session_factory, session = _mock_session_factory(agent=agent, user_id=7)
        controller = AgentController.__new__(AgentController)

        with patch("backend.api.routes.agents.async_session", session_factory):
            result = await _handler_fn(AgentController.delete_agent)(
                controller, "t-agent", _fake_request("trader"),
            )

        assert result == {"detail": "Agent 't-agent' deleted"}
        session.delete.assert_called_once()

    @pytest.mark.asyncio
    async def test_trader_cannot_delete_a_different_traders_agent(self):
        from backend.api.routes.agents import AgentController
        agent = _FakeAgentRow(owner_user_id=7, kind="cycle", is_system=False)
        session_factory, session = _mock_session_factory(agent=agent, user_id=8)
        controller = AgentController.__new__(AgentController)

        with patch("backend.api.routes.agents.async_session", session_factory):
            with pytest.raises(HTTPException) as exc_info:
                await _handler_fn(AgentController.delete_agent)(
                    controller, "t-agent", _fake_request("trader"),
                )

        assert exc_info.value.status_code == 403
        session.delete.assert_not_called()

    @pytest.mark.asyncio
    async def test_trader_cannot_delete_an_unowned_legacy_agent(self):
        from backend.api.routes.agents import AgentController
        agent = _FakeAgentRow(owner_user_id=None, kind="cycle", is_system=False)
        session_factory, session = _mock_session_factory(agent=agent, user_id=8)
        controller = AgentController.__new__(AgentController)

        with patch("backend.api.routes.agents.async_session", session_factory):
            with pytest.raises(HTTPException) as exc_info:
                await _handler_fn(AgentController.delete_agent)(
                    controller, "t-agent", _fake_request("trader"),
                )

        assert exc_info.value.status_code == 403
        session.delete.assert_not_called()

    @pytest.mark.asyncio
    async def test_risk_cannot_delete_an_agent_it_doesnt_own(self):
        """Confirms Part 2's scope is deactivate-only: `risk`'s
        `disable_any_agent` never reaches `delete_agent` (which never
        passes `allow_disable_any=True`)."""
        from backend.api.routes.agents import AgentController
        agent = _FakeAgentRow(owner_user_id=7, kind="cycle", is_system=False)
        session_factory, session = _mock_session_factory(agent=agent, user_id=None)
        controller = AgentController.__new__(AgentController)

        with patch("backend.api.routes.agents.async_session", session_factory):
            with pytest.raises(HTTPException) as exc_info:
                await _handler_fn(AgentController.delete_agent)(
                    controller, "t-agent", _fake_request("risk"),
                )

        assert exc_info.value.status_code == 403
        session.delete.assert_not_called()

    @pytest.mark.asyncio
    async def test_designated_can_delete_any_non_builtin_agent(self):
        from backend.api.routes.agents import AgentController
        agent = _FakeAgentRow(owner_user_id=7, kind="cycle", is_system=False)
        session_factory, session = _mock_session_factory(agent=agent, user_id=999)
        controller = AgentController.__new__(AgentController)

        with patch("backend.api.routes.agents.async_session", session_factory):
            result = await _handler_fn(AgentController.delete_agent)(
                controller, "t-agent", _fake_request("designated"),
            )

        assert result == {"detail": "Agent 't-agent' deleted"}

    @pytest.mark.asyncio
    async def test_nobody_not_even_designated_can_delete_a_builtin(self):
        """Pre-existing, STRONGER, orthogonal rule — unchanged by this
        fix: the unconditional builtin-delete block runs for EVERY
        caller, including `designated` (who bypasses the NEW ownership
        gate but still hits this older one)."""
        from backend.api.routes.agents import AgentController
        agent = _FakeAgentRow(owner_user_id=None, kind="cycle", is_system=True)
        session_factory, session = _mock_session_factory(agent=agent, user_id=999)
        controller = AgentController.__new__(AgentController)

        with patch("backend.api.routes.agents.async_session", session_factory):
            with pytest.raises(HTTPException) as exc_info:
                await _handler_fn(AgentController.delete_agent)(
                    controller, "t-agent", _fake_request("designated"),
                )

        assert exc_info.value.status_code == 403
        assert exc_info.value.detail == "Cannot delete system agent"
        session.delete.assert_not_called()


# ═══════════════════════════════════════════════════════════════════════
# 5. create_agent / `agent ai create` — owner stamping
# ═══════════════════════════════════════════════════════════════════════

def _create_agent_session(*, owner_lookup_returns=None, needs_owner_lookup: bool):
    """Dedicated session mock for `create_agent` — its OWN call order
    differs from update/activate/deactivate/delete: for a `trader`
    caller, the owner lookup runs FIRST (before the slug-exists check);
    for `designated`, there's no owner lookup at all and the
    slug-exists check is the only (and first) call. `needs_owner_lookup`
    picks which shape to build."""
    session = MagicMock()
    session.commit = AsyncMock()
    session.add = MagicMock()
    calls = {"n": 0}

    async def _execute(*a, **k):
        calls["n"] += 1
        result = MagicMock()
        if needs_owner_lookup and calls["n"] == 1:
            result.scalar_one_or_none = MagicMock(return_value=owner_lookup_returns)
        else:
            # The slug-exists check — always "no existing row" for these tests.
            result.scalar_one_or_none = MagicMock(return_value=None)
        return result

    session.execute = AsyncMock(side_effect=_execute)
    cm = MagicMock()
    cm.__aenter__ = AsyncMock(return_value=session)
    cm.__aexit__ = AsyncMock(return_value=False)
    return MagicMock(return_value=cm), session


class TestCreateAgentOwnerStamping:
    @pytest.mark.asyncio
    async def test_trader_created_agent_is_owned_by_the_creator(self):
        from backend.api.routes.agents import AgentController, AgentCreateRequest
        session_factory, session = _create_agent_session(
            owner_lookup_returns=7, needs_owner_lookup=True,
        )
        controller = AgentController.__new__(AgentController)
        data = AgentCreateRequest(
            slug="trader-made", name="Trader made", conditions={}, events=[],
        )

        with patch("backend.api.routes.agents.async_session", session_factory):
            await _handler_fn(AgentController.create_agent)(
                controller, data, _fake_request("trader"),
            )

        added = session.add.call_args[0][0]
        assert added.owner_user_id == 7

    @pytest.mark.asyncio
    async def test_designated_created_agent_is_unowned(self):
        from backend.api.routes.agents import AgentController, AgentCreateRequest
        session_factory, session = _create_agent_session(needs_owner_lookup=False)
        controller = AgentController.__new__(AgentController)
        data = AgentCreateRequest(
            slug="designated-made", name="Designated made", conditions={}, events=[],
        )

        with patch("backend.api.routes.agents.async_session", session_factory):
            await _handler_fn(AgentController.create_agent)(
                controller, data, _fake_request("designated"),
            )

        added = session.add.call_args[0][0]
        assert added.owner_user_id is None

    def test_agent_info_surfaces_owner_user_id_read_only(self):
        from backend.api.routes.agents import _agent_to_info
        agent = _FakeAgentRow(owner_user_id=42)
        info = _agent_to_info(agent)
        assert info.owner_user_id == 42


# ═══════════════════════════════════════════════════════════════════════
# 6. MCP inheritance — lab.py calls the SAME `_age_check_mutation_auth`
# ═══════════════════════════════════════════════════════════════════════

class TestMcpInheritsOwnershipCheck:
    @pytest.mark.asyncio
    async def test_res_flip_agent_status_db_calls_age_check_mutation_auth(self):
        """Structural guard against re-duplicating the ownership logic a
        second time inside lab.py — must call through the SAME function
        agents.py's REST routes use."""
        from backend.api.routes import lab as lab_mod
        agent = _FakeAgentRow(owner_user_id=7, status="active")
        session_factory, session = _mock_session_factory(agent=agent, user_id=None)

        with patch("backend.api.routes.lab.async_session", session_factory), \
             patch("backend.api.routes.agents._age_check_mutation_auth",
                   new=AsyncMock()) as mocked_check:
            await lab_mod._res_flip_agent_status_db(
                "t-agent", "inactive", _fake_request("risk"),
            )

        mocked_check.assert_awaited_once()
        # positional args: (session, request, agent); kwarg allow_disable_any
        assert mocked_check.call_args.kwargs.get("allow_disable_any") is True

    @pytest.mark.asyncio
    async def test_res_apply_agent_update_db_calls_age_check_mutation_auth(self):
        from backend.api.routes import lab as lab_mod
        agent = _FakeAgentRow(owner_user_id=7, cooldown_minutes=30)
        session_factory, session = _mock_session_factory(agent=agent, user_id=None)

        with patch("backend.api.routes.lab.async_session", session_factory), \
             patch("backend.api.routes.agents._age_check_mutation_auth",
                   new=AsyncMock()) as mocked_check:
            await lab_mod._res_apply_agent_update_db(
                "t-agent", {"cooldown_minutes": 45}, _fake_request("trader"),
            )

        mocked_check.assert_awaited_once()
        assert "allow_disable_any" not in mocked_check.call_args.kwargs or \
            mocked_check.call_args.kwargs.get("allow_disable_any") is False

    @pytest.mark.asyncio
    async def test_mcp_update_agent_end_to_end_real_chain_refuses_non_owner(self):
        """End-to-end through the REAL call chain (no mocking of the
        ownership check itself): `McpController.update_agent` (the
        `/update-agent` MCP tool) -> `_res_apply_agent_update_db` -> the
        real `_age_check_mutation_auth`, with a confirm-token gate that
        passes and an audit row written on the resulting error."""
        from backend.api.routes import lab as lab_mod
        from backend.api.routes.lab import McpController, AgentUpdateRequest

        agent = _FakeAgentRow(owner_user_id=7, cooldown_minutes=30)
        session_factory, session = _mock_session_factory(agent=agent, user_id=8)
        controller = McpController.__new__(McpController)
        fake_request = _fake_request("trader", sub="trader-eight")

        data = AgentUpdateRequest(
            agent_slug="t-agent",
            proposed_changes={"cooldown_minutes": 45},
            confirm_token="tok",
        )
        audit_calls: list[tuple] = []

        async def _fake_audit(*a, **k):
            audit_calls.append((a, k))

        with patch("backend.api.routes.lab.async_session", session_factory), \
             patch.object(lab_mod, "_consume_token", return_value=None), \
             patch.object(lab_mod, "_res_mcp_audit", new=AsyncMock(
                 side_effect=_fake_audit)), \
             patch.object(lab_mod, "_user_id", return_value=8), \
             patch.object(lab_mod, "_purpose_hash_update_agent", return_value="ph"):
            with pytest.raises(HTTPException) as exc_info:
                await McpController.update_agent.fn(
                    controller, data, fake_request,
                )

        assert exc_info.value.status_code == 403
        assert agent.cooldown_minutes == 30, "unauthorized MCP update must never land"
        # The denial itself must be audited — `_res_mcp_audit`'s own
        # positional shape is (tool, user_id, args_redacted,
        # result_status, result_summary, request_id); index 3 is status.
        assert audit_calls, "the denied MCP update must still write an audit row"
        assert audit_calls[-1][0][3] == "error"

    @pytest.mark.asyncio
    async def test_mcp_deactivate_agent_end_to_end_real_chain_allows_risk(self):
        """End-to-end: `risk` deactivating a DIFFERENT trader's agent via
        the real `/deactivate-agent` MCP tool chain succeeds — the SAME
        new capability the REST route gets, reached through MCP with no
        MCP-specific carve-out."""
        from backend.api.routes import lab as lab_mod
        from backend.api.routes.lab import McpController, AgentStatusRequest

        agent = _FakeAgentRow(owner_user_id=7, status="active")
        session_factory, session = _mock_session_factory(agent=agent, user_id=None)
        controller = McpController.__new__(McpController)
        fake_request = _fake_request("risk", sub="risk-officer")

        data = AgentStatusRequest(agent_slug="t-agent", confirm_token="tok")

        with patch("backend.api.routes.lab.async_session", session_factory), \
             patch.object(lab_mod, "_consume_token", return_value=None), \
             patch.object(lab_mod, "_res_mcp_audit", new=AsyncMock()), \
             patch.object(lab_mod, "_user_id", return_value=99), \
             patch.object(lab_mod, "_purpose_hash_agent_status", return_value="ph"), \
             patch.object(lab_mod, "_res_agent_status_telegram_ping"):
            result = await McpController._agent_status_change(
                controller, data, fake_request, action="deactivate",
            )

        assert result.status == "inactive"
        assert agent.status == "inactive"


# ═══════════════════════════════════════════════════════════════════════
# 7. /interpret — agent config / agent ai refine / agent ai create /
#    deactivate's require_any_capability wiring
# ═══════════════════════════════════════════════════════════════════════

class TestInterpretOwnershipWiring:
    @pytest.mark.asyncio
    async def test_cmd_config_refuses_a_non_owned_agent(self):
        from backend.api.routes.agents import AgentController
        agent = _FakeAgentRow(owner_user_id=7, conditions={})
        session_factory, session = _mock_session_factory(agent=agent, user_id=8)
        controller = AgentController.__new__(AgentController)

        with patch("backend.api.routes.agents.async_session", session_factory):
            with pytest.raises(HTTPException) as exc_info:
                await controller._cmd_config(
                    ["t-agent", "threshold=5"], _fake_request("trader"),
                )
        assert exc_info.value.status_code == 403

    @pytest.mark.asyncio
    async def test_cmd_config_allows_the_owning_trader(self):
        from backend.api.routes.agents import AgentController
        agent = _FakeAgentRow(owner_user_id=7, conditions={"metric": "pnl", "op": "<", "value": -1})
        session_factory, session = _mock_session_factory(agent=agent, user_id=7)
        controller = AgentController.__new__(AgentController)

        with patch("backend.api.routes.agents.async_session", session_factory):
            resp = await controller._cmd_config(
                ["t-agent", "threshold=5"], _fake_request("trader"),
            )
        assert "config updated" in resp.output

    @pytest.mark.asyncio
    async def test_dispatch_deactivate_passes_allow_disable_any(self):
        """`_age_dispatch_slug_cmd`'s own `deactivate` branch must thread
        `allow_disable_any=True` into `_age_set_status` — unlike
        `activate`."""
        from backend.api.routes.agents import AgentController
        controller = AgentController.__new__(AgentController)
        with patch.object(controller, "_age_set_status",
                          new=AsyncMock(return_value={"detail": "ok"})) as mocked:
            await controller._age_dispatch_slug_cmd(
                "deactivate", ["agent", "deactivate", "x"], _fake_request("risk"),
            )
        assert mocked.call_args.kwargs.get("allow_disable_any") is True

    @pytest.mark.asyncio
    async def test_dispatch_activate_does_not_pass_allow_disable_any(self):
        from backend.api.routes.agents import AgentController
        controller = AgentController.__new__(AgentController)
        with patch.object(controller, "_age_set_status",
                          new=AsyncMock(return_value={"detail": "ok"})) as mocked:
            await controller._age_dispatch_slug_cmd(
                "activate", ["agent", "activate", "x"], _fake_request("trader"),
            )
        assert not mocked.call_args.kwargs.get("allow_disable_any")

    @pytest.mark.asyncio
    async def test_interpret_deactivate_uses_require_any_capability(self):
        from backend.api.routes.agents import AgentController, InterpretRequest
        controller = AgentController.__new__(AgentController)
        data = InterpretRequest(command="agent deactivate foo")
        fake_request = MagicMock()

        with patch("backend.api.routes.agents.require_any_capability",
                   new=AsyncMock()) as _rac, \
             patch("backend.api.routes.agents.require_capability",
                   new=AsyncMock()) as _rc, \
             patch.object(controller, "_age_interpret_dispatch",
                         new=AsyncMock(return_value=None)):
            await _handler_fn(AgentController.interpret)(controller, data, fake_request)

        _rac.assert_awaited_once_with(
            fake_request, ("manage_own_agents", "disable_any_agent"),
        )
        _rc.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_interpret_activate_still_uses_plain_require_capability(self):
        """Regression: only `deactivate` gets the OR-semantics check —
        every other mutating action keeps the original single-cap
        check."""
        from backend.api.routes.agents import AgentController, InterpretRequest
        controller = AgentController.__new__(AgentController)
        data = InterpretRequest(command="agent activate foo")
        fake_request = MagicMock()

        with patch("backend.api.routes.agents.require_any_capability",
                   new=AsyncMock()) as _rac, \
             patch("backend.api.routes.agents.require_capability",
                   new=AsyncMock()) as _rc, \
             patch.object(controller, "_age_interpret_dispatch",
                         new=AsyncMock(return_value=None)):
            await _handler_fn(AgentController.interpret)(controller, data, fake_request)

        _rc.assert_awaited_once_with(fake_request, "manage_own_agents")
        _rac.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_cmd_ai_create_stamps_owner_for_a_trader(self):
        from backend.api.routes.agents import AgentController
        from backend.api.algo.agent_ai import AgentDraft
        controller = AgentController.__new__(AgentController)
        session_factory, session = _create_agent_session(
            owner_lookup_returns=7, needs_owner_lookup=True,
        )
        fake_draft = AgentDraft(
            draft={
                "name": "AI Agent", "conditions": {}, "events": [], "actions": [],
            },
            errors=[], warnings=[], why_summary="test",
        )
        with patch("backend.api.routes.agents.async_session", session_factory), \
             patch("backend.api.algo.agent_ai.draft_agent_from_prompt",
                   return_value=fake_draft):
            await controller._cmd_ai_create("make me an agent", _fake_request("trader"))

        added = session.add.call_args[0][0]
        assert added.owner_user_id == 7

    @pytest.mark.asyncio
    async def test_cmd_ai_refine_refuses_a_non_owned_agent_before_calling_llm(self):
        from backend.api.routes.agents import AgentController
        agent = _FakeAgentRow(owner_user_id=7, kind="cycle")
        session_factory, session = _mock_session_factory(agent=agent, user_id=8)
        controller = AgentController.__new__(AgentController)

        llm_called = {"n": 0}

        def _count_llm(*a, **k):
            llm_called["n"] += 1
            raise AssertionError("LLM must never be called for an unauthorized refine")

        with patch("backend.api.routes.agents.async_session", session_factory), \
             patch("backend.api.algo.agent_ai.draft_agent_from_prompt",
                   side_effect=_count_llm):
            with pytest.raises(HTTPException) as exc_info:
                await controller._cmd_ai_refine(
                    "t-agent", "lower the cooldown", _fake_request("trader"),
                )

        assert exc_info.value.status_code == 403
        assert llm_called["n"] == 0


# ═══════════════════════════════════════════════════════════════════════
# 8. `promote_thread` / `_build_agent` (lab.py) — a SECOND trader-
#    reachable agent-creation path, missed in the first pass and found
#    via a full write-site sweep (`grep "Agent(" backend/api/`).
#    `save_agent_draft` (the MCP tool) is a thin wrapper that POSTs to
#    this exact route, so fixing it here covers both.
# ═══════════════════════════════════════════════════════════════════════

class _FakeThreadRow:
    def __init__(self, **kw):
        from datetime import datetime, timezone
        self.id = 5
        self.symbol = "RELIANCE"
        self.title = "t"
        self.confidence = "bull"
        self.thesis_text = None
        self.draft_agent_id = None
        self.created_at = datetime(2026, 1, 1, tzinfo=timezone.utc)
        self.updated_at = datetime(2026, 1, 1, tzinfo=timezone.utc)
        for k, v in kw.items():
            setattr(self, k, v)


def _promote_thread_session(*, thread, owner_lookup_returns=None, needs_owner_lookup: bool):
    """Call order inside `promote_thread`: (1) thread fetch, (2)
    `_unique_slug`'s slug-exists check (always "free" here), (3) — for
    a `trader` caller only — the owner lookup."""
    session = MagicMock()
    session.commit = AsyncMock()
    session.flush = AsyncMock()
    session.refresh = AsyncMock()
    session.add = MagicMock()
    calls = {"n": 0}

    async def _execute(*a, **k):
        calls["n"] += 1
        result = MagicMock()
        if calls["n"] == 1:
            result.scalar_one_or_none = MagicMock(return_value=thread)
        elif needs_owner_lookup and calls["n"] == 3:
            result.scalar_one_or_none = MagicMock(return_value=owner_lookup_returns)
        else:
            result.scalar_one_or_none = MagicMock(return_value=None)
        return result

    session.execute = AsyncMock(side_effect=_execute)
    cm = MagicMock()
    cm.__aenter__ = AsyncMock(return_value=session)
    cm.__aexit__ = AsyncMock(return_value=False)
    return MagicMock(return_value=cm), session


class TestPromoteThreadOwnerStamping:
    @pytest.mark.asyncio
    async def test_trader_promoted_draft_is_owned_by_the_creator(self):
        from backend.api.routes.lab import ResearchController, PromoteRequest
        thread = _FakeThreadRow()
        session_factory, session = _promote_thread_session(
            thread=thread, owner_lookup_returns=7, needs_owner_lookup=True,
        )
        controller = ResearchController.__new__(ResearchController)
        data = PromoteRequest(name="idea", conditions={"metric": "pnl", "op": "<", "value": -1})

        with patch("backend.api.routes.lab.async_session", session_factory), \
             patch("backend.api.routes.lab._check_promote_grammar"):
            await ResearchController.promote_thread.fn(
                controller, 5, data, _fake_request("trader"),
            )

        added = session.add.call_args[0][0]
        assert added.owner_user_id == 7

    @pytest.mark.asyncio
    async def test_designated_promoted_draft_is_unowned(self):
        from backend.api.routes.lab import ResearchController, PromoteRequest
        thread = _FakeThreadRow()
        session_factory, session = _promote_thread_session(
            thread=thread, needs_owner_lookup=False,
        )
        controller = ResearchController.__new__(ResearchController)
        data = PromoteRequest(name="idea", conditions={"metric": "pnl", "op": "<", "value": -1})

        with patch("backend.api.routes.lab.async_session", session_factory), \
             patch("backend.api.routes.lab._check_promote_grammar"):
            await ResearchController.promote_thread.fn(
                controller, 5, data, _fake_request("designated"),
            )

        added = session.add.call_args[0][0]
        assert added.owner_user_id is None

    def test_build_agent_defaults_owner_user_id_to_none(self):
        """Regression guard: every pre-existing call site that doesn't
        pass `owner_user_id` keeps building an unowned row — purely
        additive default."""
        from backend.api.routes.lab import _build_agent, PromoteRequest
        data = PromoteRequest(name="x", conditions={"metric": "pnl", "op": "<", "value": -1})
        agent = _build_agent(data, "slug-x", 1, "RELIANCE", "persistent", None, None)
        assert agent.owner_user_id is None
