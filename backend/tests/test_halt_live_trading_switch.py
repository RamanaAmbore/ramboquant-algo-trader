"""Sprint 4 (D1/D2) — the `execution.halt_live_trading` prod kill switch.

Covers:
  - `settings.get_bool_fresh()` — bypasses a stale `_CACHE` entry by
    reading the DB directly; falls back to the cached `get_bool()` value
    (never the bare `default`) on a DB error; missing row → `default`.
  - `actions._resolve_mode()` — halt wins over every OTHER prod flag
    combination (shadow/paper_trading_mode/force_paper/trade_mode) when
    `context["halt_live_trading"]` is true; is byte-identical to the
    pre-Sprint-4 chain when it's false/absent; sim/replay still win over
    halt; dev never consults it at all.
  - `actions._al_dispatch_by_mode()` / `execute()` — the halt branch logs
    exactly one `action_halted` AgentEvent and calls neither the live
    broker handler nor the paper writer.
  - `execution.py` — `set_mode("halt")` stops drivers before writing the
    flag; `set_mode("live")` clears it in addition to the two legacy
    flags; `set_mode("paper"/"shadow")` never touches it (halt survives
    every other mode pick until an explicit LIVE pick); `_get_current_mode`
    resolves "halt" ahead of shadow/paper but behind an active sim/replay
    driver.
  - `reset_to_live_mode()` — never writes `halt_live_trading` (D2); a
    plain admin/designated LOGIN must never clear a real kill switch.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import pytest_asyncio
from sqlalchemy import Column, DateTime, Integer, MetaData, String, Table, Text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

# No module-level `pytestmark = pytest.mark.asyncio` — this file mixes
# sync (`_resolve_mode`, `_get_current_mode`) and async test functions,
# and conftest's `asyncio_mode = auto` already runs every `async def`
# test without an explicit marker. Applying the marker file-wide warns
# on every sync test instead.


# ---------------------------------------------------------------------------
# Minimal in-memory SQLite `settings` table — mirrors the fixture pattern
# `test_entry_baseline_reconcile.py` already established for a direct,
# `_CACHE`-bypassing settings SELECT (same reason: Postgres-only JSONB on
# `schema` is swapped for SQLite-compatible `Text`/omitted, same table
# shape otherwise, real INSERT/SELECT round-trips).
# ---------------------------------------------------------------------------

def _build_settings_table(meta: MetaData) -> Table:
    return Table(
        "settings", meta,
        Column("id", Integer, primary_key=True, autoincrement=True),
        Column("category", String(32), nullable=False),
        Column("key", String(128), nullable=False, unique=True),
        Column("value_type", String(16), nullable=False),
        Column("value", Text, nullable=False, default=""),
        Column("default_value", Text, nullable=False, default=""),
        Column("description", Text, nullable=False, default=""),
        Column("units", String(16)),
        Column("updated_at", DateTime(timezone=True)),
    )


@pytest_asyncio.fixture
async def settings_session_factory():
    meta = MetaData()
    _build_settings_table(meta)
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(meta.create_all)
    session_factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    yield session_factory
    await engine.dispose()


async def _seed_setting(session_factory, key: str, value: str) -> None:
    """Insert a real `settings` row via a FRESH `Table` object naming the
    same table/columns the fixture created — plain SQLAlchemy Core
    `insert()` compiles from column metadata, not object identity, so a
    second `Table("settings", ...)` definition targets the exact same
    on-disk (in-memory) table the fixture's own `MetaData` built."""
    from sqlalchemy import insert
    table = _build_settings_table(MetaData())
    async with session_factory() as session:
        await session.execute(insert(table).values(
            category="execution", key=key, value_type="bool",
            value=value, default_value="false",
        ))
        await session.commit()


def _patch_async_session(session_factory):
    return patch("backend.api.database.async_session", new=session_factory)


# ---------------------------------------------------------------------------
# settings._seed_execution_flags() — the new halt row's own seed path
# ---------------------------------------------------------------------------

class TestSeedExecutionFlagsHaltRow:

    def test_inserts_halt_row_with_expected_shape_when_missing(self):
        from backend.shared.helpers.settings import _seed_execution_flags

        mock_session = MagicMock()
        existing_by_key = {}

        _seed_execution_flags(mock_session, existing_by_key)

        added = [call.args[0] for call in mock_session.add.call_args_list]
        halt_rows = [r for r in added if r.key == "execution.halt_live_trading"]
        assert len(halt_rows) == 1
        row = halt_rows[0]
        assert row.category == "execution"
        assert row.value_type == "bool"
        assert row.value == "false"
        assert row.default_value == "false"
        assert "kill switch" in row.description.lower()

    def test_skips_halt_row_when_already_present(self):
        """Seeding must never re-insert a row the operator may have
        already toggled — `existing_by_key` already having the key is
        the signal to skip."""
        from backend.shared.helpers.settings import _seed_execution_flags

        mock_session = MagicMock()
        existing_by_key = {"execution.halt_live_trading": MagicMock()}

        _seed_execution_flags(mock_session, existing_by_key)

        added_keys = [call.args[0].key for call in mock_session.add.call_args_list]
        assert "execution.halt_live_trading" not in added_keys

    def test_execution_prefix_is_prune_protected(self):
        """`execution.*` must stay in `_OWNED_OUTSIDE_SEEDS_PREFIXES` so
        this row survives `_prune_retired_keys` on every restart — it is
        seeded here, not via the `SEEDS` table, so it is never a member
        of `seed_keys` either."""
        from backend.shared.helpers.settings import _OWNED_OUTSIDE_SEEDS_PREFIXES

        assert any(
            "execution.halt_live_trading".startswith(p)
            for p in _OWNED_OUTSIDE_SEEDS_PREFIXES
        )


# ---------------------------------------------------------------------------
# get_bool_fresh()
# ---------------------------------------------------------------------------

class TestGetBoolFresh:

    async def test_bypasses_stale_cache_reads_real_db_value(self, settings_session_factory):
        """_CACHE says False; the real DB row says True — get_bool_fresh
        must return the DB's value, not the cache's."""
        from backend.shared.helpers.settings import get_bool_fresh

        await _seed_setting(settings_session_factory, "execution.halt_live_trading", "true")

        with _patch_async_session(settings_session_factory), \
             patch("backend.shared.helpers.settings._CACHE",
                   {"execution.halt_live_trading": "false"}):
            result = await get_bool_fresh("execution.halt_live_trading", False)

        assert result is True

    async def test_bypasses_stale_cache_reads_real_db_value_false(self, settings_session_factory):
        """Inverse direction — cache says True, DB says False."""
        from backend.shared.helpers.settings import get_bool_fresh

        await _seed_setting(settings_session_factory, "execution.halt_live_trading", "false")

        with _patch_async_session(settings_session_factory), \
             patch("backend.shared.helpers.settings._CACHE",
                   {"execution.halt_live_trading": "true"}):
            result = await get_bool_fresh("execution.halt_live_trading", False)

        assert result is False

    async def test_missing_row_returns_default(self, settings_session_factory):
        from backend.shared.helpers.settings import get_bool_fresh

        with _patch_async_session(settings_session_factory):
            result = await get_bool_fresh("execution.does_not_exist", True)

        assert result is True

    async def test_db_error_falls_back_to_cached_get_bool_not_bare_default(self):
        """A DB blip must fall back to the CACHED value (last known
        good), never the bare `default` — the safer answer for a kill
        switch is "keep treating it as halted", not "silently un-halt"."""
        from backend.shared.helpers.settings import get_bool_fresh

        broken_session_factory = MagicMock(side_effect=RuntimeError("connection refused"))

        with patch("backend.api.database.async_session", broken_session_factory), \
             patch("backend.shared.helpers.settings._CACHE",
                   {"execution.halt_live_trading": "true"}):
            result = await get_bool_fresh("execution.halt_live_trading", False)

        # Cache says halted (True); bare default is False. The function
        # must return True — proving it consulted the cache, not the
        # bare default, on a DB failure.
        assert result is True

    async def test_db_error_with_nothing_cached_falls_back_to_default(self):
        """No cached value either → get_bool's own default kicks in."""
        from backend.shared.helpers.settings import get_bool_fresh

        broken_session_factory = MagicMock(side_effect=RuntimeError("connection refused"))

        with patch("backend.api.database.async_session", broken_session_factory), \
             patch("backend.shared.helpers.settings._CACHE", {}):
            result = await get_bool_fresh("execution.halt_live_trading", False)

        assert result is False


# ---------------------------------------------------------------------------
# actions._resolve_mode() — halt precedence
# ---------------------------------------------------------------------------

class TestResolveModeHaltPrecedence:

    @pytest.mark.parametrize("shadow,paper_master,force_paper,trade_mode", [
        (False, False, False, "live"),
        (False, False, False, "paper"),
        (True,  False, False, "live"),
        (False, True,  False, "live"),
        (False, False, True,  "live"),
        (True,  True,  True,  "live"),
        (True,  True,  True,  "paper"),
    ])
    def test_halt_wins_over_every_other_prod_flag_combination(
        self, shadow, paper_master, force_paper, trade_mode,
    ):
        """When context['halt_live_trading'] is true, every other prod
        flag combination still resolves to 'halt' — the Sprint 4 (D1)
        precedence: halt is inserted at the TOP, ahead of shadow,
        paper_trading_mode and force_paper."""
        from backend.api.algo.actions import _resolve_mode

        agent = MagicMock()
        agent.trade_mode = trade_mode

        def _fake_get_bool(key, default=False):
            if key == "execution.shadow_mode":
                return shadow
            if key == "execution.paper_trading_mode":
                return paper_master
            return default

        with patch("backend.shared.helpers.utils.is_prod_branch", return_value=True), \
             patch("backend.shared.helpers.settings.get_bool", side_effect=_fake_get_bool):
            mode = _resolve_mode(
                "place_order", agent,
                {"halt_live_trading": True, "force_paper": force_paper},
            )

        assert mode == "halt"

    def test_halt_false_now_ignores_paper_trading_mode_entirely(self):
        """Sprint 6 (D1) superseded this test's original S4-era claim
        ("the pre-Sprint-4 chain is untouched: paper_trading_mode master
        switch still wins over trade_mode='live'") — that precedence is
        retired. With halt False/absent, `execution.paper_trading_mode`
        now has ZERO effect: the result tracks `agent.trade_mode` alone
        (and resolves 'live' here, never the old 'paper')."""
        from backend.api.algo.actions import _resolve_mode

        agent = MagicMock()
        agent.trade_mode = "live"

        with patch("backend.shared.helpers.utils.is_prod_branch", return_value=True), \
             patch("backend.shared.helpers.settings.get_bool") as mock_get_bool:
            mock_get_bool.return_value = True  # would force 'paper'/'halt' if still read
            mode = _resolve_mode("place_order", agent, {"halt_live_trading": False})

        assert mode == "live"
        mock_get_bool.assert_not_called()

    def test_halt_absent_from_context_behaves_like_false(self):
        """A context dict that never had the key set at all (e.g. a
        caller that didn't go through execute()) must not accidentally
        resolve to halt."""
        from backend.api.algo.actions import _resolve_mode

        agent = MagicMock()
        agent.trade_mode = "live"

        with patch("backend.shared.helpers.utils.is_prod_branch", return_value=True), \
             patch("backend.shared.helpers.settings.get_bool", return_value=False):
            mode = _resolve_mode("place_order", agent, {})

        assert mode == "live"

    def test_sim_wins_over_halt(self):
        """sim_mode is checked before the prod-branch check is even
        reached — it must win even when halt is also true."""
        from backend.api.algo.actions import _resolve_mode

        agent = MagicMock()
        agent.trade_mode = "live"

        mode = _resolve_mode(
            "place_order", agent,
            {"sim_mode": True, "halt_live_trading": True},
        )
        assert mode == "sim"

    def test_replay_wins_over_halt(self):
        from backend.api.algo.actions import _resolve_mode

        agent = MagicMock()
        agent.trade_mode = "live"

        mode = _resolve_mode(
            "place_order", agent,
            {"replay_mode": True, "halt_live_trading": True},
        )
        assert mode == "replay"

    def test_dev_branch_never_sees_halt(self):
        """Dev always returns 'paper' before the halt check is ever
        reached — a context carrying halt_live_trading=True (which
        execute() would never actually set on dev — see execute()'s own
        is_prod_branch() gate) still can't flip dev to halt."""
        from backend.api.algo.actions import _resolve_mode

        agent = MagicMock()
        agent.trade_mode = "live"

        with patch("backend.shared.helpers.utils.is_prod_branch", return_value=False):
            mode = _resolve_mode("place_order", agent, {"halt_live_trading": True})

        assert mode == "paper"

    def test_non_broker_action_is_noop_even_when_halted(self):
        """halt only ever applies to BROKER_ACTIONS — a non-broker
        action (log, send_summary, …) must still run as-is."""
        from backend.api.algo.actions import _resolve_mode

        agent = MagicMock()
        agent.trade_mode = "live"

        mode = _resolve_mode("log", agent, {"halt_live_trading": True})
        assert mode == "noop"


# ---------------------------------------------------------------------------
# _al_dispatch_by_mode() — the halt branch itself
# ---------------------------------------------------------------------------

class TestAlDispatchByModeHalt:

    async def test_halt_branch_logs_action_halted_and_calls_no_handler(self):
        from backend.api.algo.actions import _al_dispatch_by_mode

        agent = MagicMock()
        agent.slug = "test-agent"
        agent.id = 1
        agent.kind = "cycle"
        agent.trade_mode = "live"

        context = {"halt_live_trading": True}
        params = {"symbol": "NIFTY25JULFUT", "qty": 1}

        with patch("backend.api.algo.events.log_event", new=AsyncMock()) as mock_log_event, \
             patch("backend.api.algo.actions._dispatch_live_action", new=AsyncMock()) as mock_live, \
             patch("backend.api.algo.actions_paper._paper_trade", new=AsyncMock()) as mock_paper, \
             patch("backend.api.algo.actions_sim._sim_paper_trade", new=AsyncMock()) as mock_sim, \
             patch("backend.api.algo.actions_sim._replay_paper_trade", new=AsyncMock()) as mock_replay, \
             patch("backend.api.algo.actions_sim._shadow_trade", new=AsyncMock()) as mock_shadow:
            ok = await _al_dispatch_by_mode(agent, "halt", "place_order", params, context)

        assert ok is False
        mock_log_event.assert_awaited_once()
        call = mock_log_event.await_args
        assert call.args[0] is agent
        assert call.args[1] == "action_halted"
        assert "place_order" in call.args[2]
        assert call.kwargs.get("sim_mode") is False

        mock_live.assert_not_called()
        mock_paper.assert_not_called()
        mock_sim.assert_not_called()
        mock_replay.assert_not_called()
        mock_shadow.assert_not_called()

    async def test_halt_branch_detail_carries_flag_and_trade_mode(self):
        """The persisted AgentEvent.detail dict carries the real
        halt_live_trading flag value and the agent's trade_mode, so the
        Agents events tab shows WHY it halted, not just THAT it did."""
        from backend.api.algo.actions import _al_dispatch_by_mode

        agent = MagicMock()
        agent.slug = "test-agent"
        agent.id = 1
        agent.kind = "cycle"
        agent.trade_mode = "live"
        context = {"halt_live_trading": True}

        with patch("backend.api.algo.events.log_event", new=AsyncMock()) as mock_log_event:
            await _al_dispatch_by_mode(agent, "halt", "close_position", {"qty": 5}, context)

        detail = mock_log_event.await_args.args[3]
        assert detail["halt_live_trading"] is True
        assert detail["trade_mode"] == "live"
        assert detail["action_type"] == "close_position"
        assert detail["qty"] == 5


# ---------------------------------------------------------------------------
# execute() — full dispatch chokepoint, halt wins, no order row
# ---------------------------------------------------------------------------

class TestExecuteHaltIntegration:

    async def test_execute_reads_halt_fresh_once_and_dispatches_halt(self):
        """End-to-end: on prod, with the fresh-read flag True, execute()
        resolves 'halt' through the REAL _resolve_mode (not mocked) and
        dispatches to the halt branch — no AlgoOrder write, no live/paper
        handler call, exactly one action_halted event."""
        from backend.api.algo.actions import execute

        agent = MagicMock()
        agent.slug = "test-agent"
        agent.id = 1
        agent.kind = "cycle"
        agent.trade_mode = "live"
        agent.name = "Test Agent"

        actions = [{"type": "close_position", "params": {"symbol": "NIFTY25JULFUT"}}]
        context = {}

        fresh_mock = AsyncMock(return_value=True)

        with patch("backend.shared.helpers.utils.is_prod_branch", return_value=True), \
             patch("backend.shared.helpers.settings.get_bool_fresh", fresh_mock), \
             patch("backend.shared.helpers.settings.get_bool", return_value=False), \
             patch("backend.api.algo.actions._exchange_gate_passes", return_value=(True, "")), \
             patch("backend.api.algo.events.log_event", new=AsyncMock()) as mock_log_event, \
             patch("backend.api.algo.actions._dispatch_live_action", new=AsyncMock()) as mock_live, \
             patch("backend.api.algo.actions_paper._paper_trade", new=AsyncMock()) as mock_paper, \
             patch("backend.api.algo.actions._write_live_order", new=AsyncMock()) as mock_write, \
             patch("backend.api.algo.actions._log_action_success", new=AsyncMock()) as mock_success:
            await execute(agent, actions, context)

        fresh_mock.assert_awaited_once_with("execution.halt_live_trading", False)
        assert context["halt_live_trading"] is True

        mock_live.assert_not_called()
        mock_paper.assert_not_called()
        mock_write.assert_not_called()
        mock_success.assert_not_called()

        halted_calls = [c for c in mock_log_event.await_args_list if c.args[1] == "action_halted"]
        assert len(halted_calls) == 1

    async def test_execute_reads_halt_fresh_per_action_after_the_first(self):
        """audit-2/P1-2 — superseded this test's own original name/
        contract ("exactly ONE get_bool_fresh() read — not one per
        action"). That was the confirmed bug: a chain's first action
        (e.g. close_position, whose own live dispatch can run a real,
        slow broker round-trip) could read halt once, and a SECOND
        broker-hitting action in the SAME chain would dispatch against
        that same now-possibly-stale value, never re-checking even if
        an operator flipped the flag in between. Fixed: action 0 shares
        the pre-loop read (unchanged, still exactly one read for a
        single-action chain — see test_execute_reads_halt_fresh_once_
        and_dispatches_halt above), but every action AFTER the first
        gets its own independent fresh read. Proven here with a flip
        mid-chain: action A observes halt=True (dispatches halted),
        action B observes the FLIPPED halt=False (dispatches live) —
        two fresh reads for two actions, not one shared read."""
        from backend.api.algo.actions import execute

        agent = MagicMock()
        agent.slug = "test-agent"
        agent.id = 1
        agent.kind = "cycle"
        agent.trade_mode = "live"

        actions = [
            {"type": "close_position", "params": {"symbol": "A"}},
            {"type": "close_position", "params": {"symbol": "B"}},
        ]
        context = {}
        fresh_mock = AsyncMock(side_effect=[True, False])

        with patch("backend.shared.helpers.utils.is_prod_branch", return_value=True), \
             patch("backend.shared.helpers.settings.get_bool_fresh", fresh_mock), \
             patch("backend.shared.helpers.settings.get_bool", return_value=False), \
             patch("backend.api.algo.actions._exchange_gate_passes", return_value=(True, "")), \
             patch("backend.api.algo.events.log_event", new=AsyncMock()), \
             patch("backend.api.algo.actions._al_dispatch_by_mode",
                   new=AsyncMock(return_value=True)) as mock_dispatch:
            await execute(agent, actions, context)

        assert fresh_mock.await_count == 2, (
            f"expected exactly 2 fresh reads for 2 actions (1 per action), "
            f"got {fresh_mock.await_count}"
        )
        seen_modes = [c.args[1] for c in mock_dispatch.call_args_list]
        assert seen_modes == ["halt", "live"], (
            f"action A must observe the first read (halt=True -> 'halt'); "
            f"action B must observe the FLIPPED second read (halt=False "
            f"-> 'live') — got {seen_modes}"
        )
        # The final context value reflects the LAST action's own fresh
        # read, not the first — a deliberate side effect of re-reading
        # into the same scratch key every action uses to dispatch.
        assert context["halt_live_trading"] is False

    async def test_execute_single_action_chain_still_reads_halt_exactly_once(self):
        """Regression — a 1-action chain is completely unaffected by
        audit-2/P1-2: action 0 is the only action, so there is no
        "after the first" to re-read for. Exactly 1 fresh read, exactly
        like the pre-fix behaviour and like test_execute_reads_halt_
        fresh_once_and_dispatches_halt above (kept as a separate,
        narrower assertion focused purely on the read count)."""
        from backend.api.algo.actions import execute

        agent = MagicMock()
        agent.slug = "test-agent"
        agent.id = 1
        agent.kind = "cycle"
        agent.trade_mode = "live"

        actions = [{"type": "close_position", "params": {"symbol": "A"}}]
        context = {}
        fresh_mock = AsyncMock(return_value=False)

        with patch("backend.shared.helpers.utils.is_prod_branch", return_value=True), \
             patch("backend.shared.helpers.settings.get_bool_fresh", fresh_mock), \
             patch("backend.shared.helpers.settings.get_bool", return_value=False), \
             patch("backend.api.algo.actions._exchange_gate_passes", return_value=(True, "")), \
             patch("backend.api.algo.events.log_event", new=AsyncMock()), \
             patch("backend.api.algo.actions._al_dispatch_by_mode",
                   new=AsyncMock(return_value=True)):
            await execute(agent, actions, context)

        fresh_mock.assert_awaited_once()

    async def test_execute_on_dev_never_calls_get_bool_fresh(self):
        """Dev branch skips the read-through entirely — _resolve_mode
        returns 'paper' for dev before halt is ever consulted, so there
        is no reason to pay for a DB round-trip there."""
        from backend.api.algo.actions import execute

        agent = MagicMock()
        agent.slug = "test-agent"
        agent.id = 1
        agent.kind = "cycle"
        agent.trade_mode = "live"

        actions = [{"type": "close_position", "params": {"symbol": "A"}}]
        context = {}
        fresh_mock = AsyncMock(return_value=True)

        with patch("backend.shared.helpers.utils.is_prod_branch", return_value=False), \
             patch("backend.shared.helpers.settings.get_bool_fresh", fresh_mock), \
             patch("backend.api.algo.actions._exchange_gate_passes", return_value=(True, "")), \
             patch("backend.api.algo.actions_paper._paper_trade", new=AsyncMock()), \
             patch("backend.api.algo.actions._log_action_success", new=AsyncMock()):
            await execute(agent, actions, context)

        fresh_mock.assert_not_awaited()
        assert "halt_live_trading" not in context


# ---------------------------------------------------------------------------
# execution.py — set_mode('halt'), set_mode('live') halt-clear, non-touch
# ---------------------------------------------------------------------------

def _fake_request(sub="alice", role="designated"):
    """Iteration 3 — `set_mode('live'/'halt')` now 403s any caller whose
    resolved role isn't `designated` (see `_sm_require_live_lock_role()`
    in execution.py). Every pre-existing test in this class exercises
    live/halt side effects that are unrelated to that gate, so they must
    resolve to `designated` to keep exercising those side effects —
    mirrors `test_mode_session_ownership.py`'s own `_fake_request()`."""
    req = MagicMock()
    req.state.token_payload = {"sub": sub, "role": role}
    return req


class TestSetModeHalt:

    async def test_set_mode_halt_stops_drivers_before_writing_flag(self):
        from backend.api.routes.execution import ExecutionController, ExecutionModeRequest

        order_tracker = MagicMock()
        set_bool_mock = AsyncMock(side_effect=order_tracker.set_bool)
        stop_drivers_mock = AsyncMock(side_effect=order_tracker.stop_drivers)
        reload_cache_mock = AsyncMock()
        # Sprint 15 — `halt` now also releases any held paper/shadow
        # session; mocked so this test never makes a real DB call.
        release_mock = AsyncMock(return_value=False)

        controller = ExecutionController.__new__(ExecutionController)
        req = ExecutionModeRequest(mode="halt")
        set_mode_fn = ExecutionController.set_mode.fn

        with patch("backend.shared.helpers.utils.config", {"deploy_branch": "main"}), \
             patch("backend.shared.helpers.utils._RESOLVED_DEPLOY_BRANCH", "main"), \
             patch("backend.shared.helpers.settings.set_bool", set_bool_mock), \
             patch("backend.shared.helpers.settings.get_bool", return_value=True), \
             patch("backend.shared.helpers.settings.reload_cache", reload_cache_mock), \
             patch("backend.api.routes.execution._stop_drivers", stop_drivers_mock), \
             patch("backend.api.routes.execution.release_mode_session", release_mock), \
             patch("backend.api.routes.execution._get_current_mode", return_value="halt"):

            resp = await set_mode_fn(controller, req, _fake_request())

        release_mock.assert_awaited_once_with()

        assert resp.mode == "halt"
        assert resp.halt_live_trading is True

        written = {
            call.args[0]: call.args[1]
            for call in set_bool_mock.await_args_list
        }
        assert written["execution.halt_live_trading"] is True

        stop_drivers_mock.assert_called_once_with()
        call_names = [c[0] for c in order_tracker.mock_calls]
        assert call_names.index("stop_drivers") < call_names.index("set_bool")

    async def test_set_mode_live_also_clears_halt_flag(self):
        """Picking LIVE must clear halt_live_trading IN ADDITION TO the
        two legacy flags reset_to_live_mode() already clears."""
        from backend.api.routes.execution import ExecutionController, ExecutionModeRequest

        set_bool_mock = AsyncMock(return_value=None)
        reload_cache_mock = AsyncMock()
        stop_drivers_mock = AsyncMock()
        # Sprint 15 — `live` now also releases any held paper/shadow
        # session; mocked so this test never makes a real DB call.
        release_mock = AsyncMock(return_value=False)

        controller = ExecutionController.__new__(ExecutionController)
        req = ExecutionModeRequest(mode="live")
        set_mode_fn = ExecutionController.set_mode.fn

        with patch("backend.shared.helpers.utils.config", {"deploy_branch": "main"}), \
             patch("backend.shared.helpers.utils._RESOLVED_DEPLOY_BRANCH", "main"), \
             patch("backend.shared.helpers.settings.set_bool", set_bool_mock), \
             patch("backend.shared.helpers.settings.get_bool", return_value=False), \
             patch("backend.shared.helpers.settings.reload_cache", reload_cache_mock), \
             patch("backend.api.routes.execution._stop_drivers", stop_drivers_mock), \
             patch("backend.api.routes.execution.release_mode_session", release_mock), \
             patch("backend.api.routes.execution._get_current_mode", return_value="live"):

            resp = await set_mode_fn(controller, req, _fake_request())

        assert resp.mode == "live"
        assert resp.halt_live_trading is False
        release_mock.assert_awaited_once_with()

        written = {
            call.args[0]: call.args[1]
            for call in set_bool_mock.await_args_list
        }
        assert written["execution.paper_trading_mode"] is False
        assert written["execution.shadow_mode"] is False
        assert written["execution.halt_live_trading"] is False

    @pytest.mark.parametrize("target", ["paper", "shadow"])
    async def test_set_mode_paper_and_shadow_never_touch_halt(self, target):
        """Sprint 6 (D1) superseded this test's original scenario — an
        operator can no longer pick PAPER or SHADOW on prod AT ALL
        (`_PROD_MODES == ["live", "halt"]`); `set_mode`'s pre-existing
        `target not in allowed` check 403s BEFORE any settings write.
        The invariant this test protects ("halt is never cleared by a
        non-LIVE pick") now holds even more strongly: `set_bool` is
        never called at all for either target, so `execution.
        halt_live_trading` — or any other setting — cannot possibly be
        touched."""
        from litestar.exceptions import HTTPException
        from backend.api.routes.execution import ExecutionController, ExecutionModeRequest

        set_bool_mock = AsyncMock(return_value=None)
        reload_cache_mock = AsyncMock()
        stop_drivers_mock = AsyncMock()

        controller = ExecutionController.__new__(ExecutionController)
        req = ExecutionModeRequest(mode=target)
        set_mode_fn = ExecutionController.set_mode.fn

        with patch("backend.shared.helpers.utils.config", {"deploy_branch": "main"}), \
             patch("backend.shared.helpers.utils._RESOLVED_DEPLOY_BRANCH", "main"), \
             patch("backend.shared.helpers.settings.set_bool", set_bool_mock), \
             patch("backend.shared.helpers.settings.get_bool", return_value=True), \
             patch("backend.shared.helpers.settings.reload_cache", reload_cache_mock), \
             patch("backend.api.routes.execution._stop_drivers", stop_drivers_mock), \
             patch("backend.api.routes.execution._get_current_mode", return_value=target):

            with pytest.raises(HTTPException) as exc_info:
                await set_mode_fn(controller, req)

        assert exc_info.value.status_code == 403
        set_bool_mock.assert_not_awaited()
        stop_drivers_mock.assert_not_called()


# ---------------------------------------------------------------------------
# _get_current_mode() — halt resolution order
# ---------------------------------------------------------------------------

class TestGetCurrentModeHalt:

    def test_halt_true_resolves_to_halt_on_prod(self):
        from backend.api.routes.execution import _get_current_mode

        drv = MagicMock()
        drv.active = False
        with patch("backend.api.algo.replay.driver.get_replay_driver", return_value=drv), \
             patch("backend.api.algo.sim.driver.get_driver", return_value=drv), \
             patch("backend.shared.helpers.settings._CACHE",
                   {"execution.halt_live_trading": "true"}):
            mode = _get_current_mode(is_prod=True)

        assert mode == "halt"

    def test_halt_false_falls_through_to_live(self):
        from backend.api.routes.execution import _get_current_mode

        drv = MagicMock()
        drv.active = False
        with patch("backend.api.algo.replay.driver.get_replay_driver", return_value=drv), \
             patch("backend.api.algo.sim.driver.get_driver", return_value=drv), \
             patch("backend.shared.helpers.settings._CACHE", {
                   "execution.halt_live_trading": "false",
                   "execution.shadow_mode": "false",
                   "execution.paper_trading_mode": "false",
               }):
            mode = _get_current_mode(is_prod=True)

        assert mode == "live"

    def test_active_sim_driver_wins_over_halt(self):
        """A running sim driver is checked before the prod branch (and
        therefore before halt) is ever reached — same as the pre-Sprint-4
        sim/replay precedence."""
        from backend.api.routes.execution import _get_current_mode

        replay_drv = MagicMock()
        replay_drv.active = False
        sim_drv = MagicMock()
        sim_drv.active = True

        with patch("backend.api.algo.replay.driver.get_replay_driver", return_value=replay_drv), \
             patch("backend.api.algo.sim.driver.get_driver", return_value=sim_drv), \
             patch("backend.shared.helpers.settings._CACHE",
                   {"execution.halt_live_trading": "true"}):
            mode = _get_current_mode(is_prod=True)

        assert mode == "sim"

    def test_dev_never_resolves_halt(self):
        from backend.api.routes.execution import _get_current_mode

        drv = MagicMock()
        drv.active = False
        with patch("backend.api.algo.replay.driver.get_replay_driver", return_value=drv), \
             patch("backend.api.algo.sim.driver.get_driver", return_value=drv), \
             patch("backend.shared.helpers.settings._CACHE", {
                   "execution.halt_live_trading": "true",
                   "execution.dev_active": "true",
               }):
            mode = _get_current_mode(is_prod=False)

        assert mode == "paper"


# ---------------------------------------------------------------------------
# reset_to_live_mode() — D2: never writes halt_live_trading
# ---------------------------------------------------------------------------

class TestResetToLiveModeNeverTouchesHalt:

    async def test_reset_to_live_mode_does_not_write_halt_flag(self):
        from backend.api.routes.execution import reset_to_live_mode

        set_bool_mock = AsyncMock(return_value=None)
        reload_cache_mock = AsyncMock()
        stop_drivers_mock = AsyncMock()

        with patch("backend.shared.helpers.settings.set_bool", set_bool_mock), \
             patch("backend.shared.helpers.settings.reload_cache", reload_cache_mock), \
             patch("backend.api.routes.execution._stop_drivers", stop_drivers_mock):
            await reset_to_live_mode(reason="unit test")

        written_keys = {call.args[0] for call in set_bool_mock.await_args_list}
        assert written_keys == {"execution.paper_trading_mode", "execution.shadow_mode"}
        assert "execution.halt_live_trading" not in written_keys
