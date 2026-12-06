"""
GET /api/admin/pnl/by-agent — `mode` query-param contract tests.

Sprint 19 fix: `_VALID_MODES = {"live", "paper", "all"}` rejected
`mode="sim"` with a 422, even though the filter logic one block below
(`if mode in ("live", "paper", "sim"): stmt = stmt.where(AlgoOrder.mode
== mode)`) was already written anticipating "sim" being a legal value.
A caller could never reach that branch because validation rejected the
request first. "replay" and "shadow" had the identical problem — legal
`AlgoOrder.mode` values (see `models.py:AlgoOrder.mode`,
`backend/api/routes/orders.py:2377` for "draft", and the various
`mode="sim"/"replay"/"shadow"` writers in `actions_sim.py`,
`orders_basket.py`) that `_VALID_MODES` didn't accept at all.

Fix: `_VALID_MODES` widened to {"live", "paper", "sim", "replay",
"shadow", "all"}; the filter-logic literal tuple was replaced with a
single `if mode != "all":` branch (validation already guarantees
membership in `_VALID_MODES` by that point, so a second, independently
maintained literal tuple can no longer drift out of sync with the
first — which is exactly how "sim" was dropped originally).

Five assertion dimensions per the operator's testing rubric:
  1. SSOT — one `_VALID_MODES` set is the sole gate; the filter no
     longer carries a second, independently-maintained literal tuple
     that could silently diverge from it again.
  2. Perf — the route's own fixed two-query shape (algo_orders, then
     agents) is unaffected by this fix; no fan-out was added.
  3. Stale — "bogus" is still rejected; the widening didn't loosen
     validation to accept anything.
  4. Reuse — same SQLite-fixture pattern as
     `test_orders_algo_recent_mode_filter.py` / same admin-auth stub
     pattern as `test_email_partners.py`.
  5. UX — accepting a mode but not filtering by it would be a silent
     "looks fixed but isn't" regression; every newly-accepted mode is
     asserted to ACTUALLY filter, not just to return 200.

NOTE — intentionally NOT covered here (out of this sprint's scope,
flagged in the sprint report instead of silently assumed away):
  - `mode="draft"` is deliberately excluded from `_VALID_MODES` (drafts
    never fill / never reach a broker, so they have no place in a PnL
    aggregate) — but a draft row IS still counted in `order_count`
    under the default `mode="all"` since "all" applies no filter at
    all. Pre-existing behaviour, unrelated to this fix, not changed.
"""
from __future__ import annotations

import pytest
import pytest_asyncio
from unittest.mock import patch

pytestmark = pytest.mark.asyncio


async def _fake_jwt_guard(connection, _handler):
    """Stand-in jwt_guard installing a designated-tier token_payload so
    admin_guard's role check admits the request (pattern mirrors
    test_email_partners.py's `_fake_jwt_guard`)."""
    connection.state.token_payload = {"sub": "test-admin", "role": "designated"}


def _admin_auth_patches():
    return patch("backend.api.auth_guard.jwt_guard", new=_fake_jwt_guard)


# ── In-process SQLite DB (mirrors test_orders_algo_recent_mode_filter.py) ──

@pytest_asyncio.fixture
async def sqlite_session_factory():
    """Async SQLAlchemy session factory backed by an in-process SQLite DB.

    Declares only the columns `pnl.py`'s route actually touches on
    AlgoOrder (via `_accumulate_order`) and Agent (id/slug/name),
    avoiding Postgres-only types the real models carry elsewhere.
    """
    from sqlalchemy import Column, Integer, String, Numeric, DateTime
    from sqlalchemy.orm import DeclarativeBase
    from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker, AsyncSession
    from datetime import datetime, timezone

    class _Base(DeclarativeBase):
        pass

    class _AlgoOrder(_Base):
        __tablename__ = "algo_orders"
        id               = Column(Integer, primary_key=True, autoincrement=True)
        account          = Column(String(32), nullable=False)
        symbol           = Column(String(64), nullable=False)
        exchange         = Column(String(8), nullable=False, default="NFO")
        transaction_type = Column(String(4), nullable=False)
        quantity         = Column(Integer, nullable=False)
        initial_price    = Column(Numeric(16, 4), nullable=True)
        fill_price       = Column(Numeric(16, 4), nullable=True)
        slippage         = Column(Numeric(16, 4), nullable=True)
        status           = Column(String(16), nullable=False, default="OPEN")
        engine           = Column(String(16), nullable=False, default="manual")
        mode             = Column(String(8), nullable=False, default="live")
        agent_id         = Column(Integer, nullable=True)
        created_at       = Column(DateTime, nullable=False,
                                   default=lambda: datetime.now(timezone.utc))

    class _Agent(_Base):
        __tablename__ = "agents"
        id   = Column(Integer, primary_key=True, autoincrement=True)
        slug = Column(String(64), nullable=False)
        name = Column(String(128), nullable=False)

    engine = create_async_engine("sqlite+aiosqlite:///:memory:", echo=False)
    async with engine.begin() as conn:
        await conn.run_sync(_Base.metadata.create_all)

    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    # pnl.py binds `async_session`, `AlgoOrder` and `Agent` at module
    # import time — patch the names on backend.api.routes.pnl itself,
    # NOT backend.api.database / backend.api.models (those are a
    # different module's local bindings and won't reach this route).
    import backend.api.routes.pnl as _pnl_mod
    orig_session = _pnl_mod.async_session
    orig_algo_order = _pnl_mod.AlgoOrder
    orig_agent = _pnl_mod.Agent
    _pnl_mod.async_session = factory
    _pnl_mod.AlgoOrder = _AlgoOrder
    _pnl_mod.Agent = _Agent

    yield factory, _AlgoOrder, _Agent

    _pnl_mod.async_session = orig_session
    _pnl_mod.AlgoOrder = orig_algo_order
    _pnl_mod.Agent = orig_agent

    async with engine.begin() as conn:
        await conn.run_sync(_Base.metadata.drop_all)
    await engine.dispose()


_ALL_MODES = ("live", "paper", "sim", "replay", "shadow")


@pytest_asyncio.fixture
async def seeded_one_row_per_mode(sqlite_session_factory):
    """One AlgoOrder row per mode in _ALL_MODES, each bound to its own
    agent (slug `a-<mode>`), so `mode=X` filtering to exactly one group
    of agent_slug `a-X` and order_count==1 proves real exclusion — not
    just "200 OK with everything still mixed in"."""
    factory, AlgoOrderModel, AgentModel = sqlite_session_factory

    async with factory() as s:
        agent_ids: dict[str, int] = {}
        for i, m in enumerate(_ALL_MODES, start=1):
            agent = AgentModel(slug=f"a-{m}", name=f"Agent {m}")
            s.add(agent)
            await s.flush()
            agent_ids[m] = agent.id
            s.add(AlgoOrderModel(
                account="ZG0790", symbol="NIFTY25APRFUT", exchange="NFO",
                transaction_type="BUY", quantity=50, status="OPEN",
                engine=m, mode=m, agent_id=agent.id,
            ))
        await s.commit()
        return agent_ids


@pytest.mark.parametrize("mode", _ALL_MODES)
async def test_pnl_by_agent_mode_accepted_and_filters(
    async_client, sqlite_session_factory, seeded_one_row_per_mode, mode,
):
    """Every real AlgoOrder.mode value is (a) ACCEPTED by validation —
    no more 422 — and (b) ACTUALLY filters to only that mode's row.
    This is the exact bug this sprint fixes for sim/replay/shadow, and
    a live/paper regression guard for the two modes that already
    worked."""
    with _admin_auth_patches():
        resp = await async_client.get(
            f"/api/admin/pnl/by-agent?period=all&mode={mode}",
            headers={"Authorization": "Bearer test"},
        )

    assert resp.status_code == 200, resp.text
    rows = resp.json()
    assert len(rows) == 1, f"mode={mode} returned {len(rows)} groups, expected exactly 1: {rows}"
    assert rows[0]["agent_slug"] == f"a-{mode}"
    assert rows[0]["order_count"] == 1


async def test_pnl_by_agent_mode_all_returns_every_mode(
    async_client, sqlite_session_factory, seeded_one_row_per_mode,
):
    """Regression: the default mode="all" path is untouched — still no
    filter, still returns every seeded mode's group."""
    with _admin_auth_patches():
        resp = await async_client.get(
            "/api/admin/pnl/by-agent?period=all&mode=all",
            headers={"Authorization": "Bearer test"},
        )

    assert resp.status_code == 200, resp.text
    rows = resp.json()
    slugs = {r["agent_slug"] for r in rows}
    assert slugs == {f"a-{m}" for m in _ALL_MODES}


async def test_pnl_by_agent_mode_bogus_still_422(
    async_client, sqlite_session_factory,
):
    """Regression: validation still rejects a genuinely invalid mode
    value — the widening only added real AlgoOrder.mode values, it did
    not loosen the gate to accept anything."""
    with _admin_auth_patches():
        resp = await async_client.get(
            "/api/admin/pnl/by-agent?period=all&mode=bogus",
            headers={"Authorization": "Bearer test"},
        )

    assert resp.status_code == 422, resp.text


async def test_pnl_by_agent_mode_draft_still_422(
    async_client, sqlite_session_factory,
):
    """Pin the deliberate decision: "draft" is a real AlgoOrder.mode
    value but is NOT a valid `mode` filter for this PnL route (drafts
    never fill / never reach a broker, so they have nothing to
    aggregate PnL from) — must stay a 422, not silently start
    filtering."""
    with _admin_auth_patches():
        resp = await async_client.get(
            "/api/admin/pnl/by-agent?period=all&mode=draft",
            headers={"Authorization": "Bearer test"},
        )

    assert resp.status_code == 422, resp.text
