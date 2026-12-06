"""Sprint 6 (D1, OD-1, OD-6) — prod is strictly live-only.

Covers:
  - `actions._resolve_mode()` prod branch — the full `trade_mode × halt
    × force_paper` truth table: exactly ONE of the eight combinations
    resolves to "live"; every other combination resolves to "halt".
    Confirms prod genuinely IGNORES `execution.paper_trading_mode` /
    `execution.shadow_mode` entirely (arbitrary values have zero
    effect on the resolution).
  - `orders_place._ticket_reject_non_live_on_prod()` — OD-1 ticket 403.
  - `orders_basket._bk_resolve_effective_mode()` — OD-1 basket 403
    (focused re-check; full branch coverage lives in
    `test_basket_mode_sim_replay_safety_2026_11_05.py`).
  - `paper.run_prod_live_only_migration()` / `_prod_live_only_cancel_
    stale_open_orders()` — OD-6: cancels stray non-live OPEN orders via
    a real in-memory-SQLite round trip; forces `halt_live_trading=True`
    when a legacy flag is still set at cutover; the one-shot
    `task_markers.prod_live_only_migration_done` marker; idempotent
    across two runs; no-op on dev.
  - Dev byte-identical regression — `_resolve_mode`, `_get_current_mode`
    and `_bk_resolve_effective_mode`'s own `is_prod=False` branches are
    completely unaffected by this sprint, over a representative grid.

  Amended Sprint 8 — this "dev byte-identical" claim is now scoped to
  `execution.shadow_mode=False`. Sprint 8 deliberately moves SHADOW
  from prod-only to dev-only (prod has no non-live destination left at
  all as of Sprint 6/7), so `_resolve_mode()` and `_get_current_mode()`
  now intentionally resolve 'shadow' on dev when that flag is on — see
  `test_get_current_mode_dev_grid`'s updated assertion below, and
  `test_execution_mode.py` / `test_actions_coverage.py` for the
  dedicated Sprint 8 shadow-on-dev tests. `_bk_resolve_effective_mode`
  itself is untouched by Sprint 8 (only its CALLER's `shadow_on`
  computation changed, in `orders_basket.py`), so this grid's own
  byte-identical claim for that one function still holds in full.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import pytest_asyncio
from litestar.exceptions import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from backend.api.models import AlgoOrder, Base

# No module-level `pytestmark = pytest.mark.asyncio` — this file mixes
# sync (`_resolve_mode`, `_bk_resolve_effective_mode`,
# `_get_current_mode`) and async (`_prod_live_only_cancel_stale_open_
# orders`, `run_prod_live_only_migration`) test functions; conftest's
# `asyncio_mode = auto` already runs every `async def` test with no
# explicit marker needed (same precedent as
# `test_halt_live_trading_switch.py`).


# ---------------------------------------------------------------------------
# 1. _resolve_mode() prod truth table
# ---------------------------------------------------------------------------

class TestResolveModeProdTruthTable:
    """Eight combinations of `agent.trade_mode` (paper/live) ×
    `context['halt_live_trading']` (True/False) × `context['force_paper']`
    (True/False). Exactly ONE resolves to 'live' — every other
    combination resolves to 'halt'. `execution.get_bool` is patched to
    return True unconditionally throughout — if the prod branch still
    read `paper_trading_mode`/`shadow_mode` anywhere, that mock would
    force every row to a non-'live' outcome regardless of the real
    inputs below, so a wrong implementation would still (coincidentally)
    pass the 'halt' rows but fail the one 'live' row."""

    @pytest.mark.parametrize("trade_mode,halt,force_paper,expected", [
        ("paper", False, False, "halt"),
        ("paper", False, True,  "halt"),
        ("paper", True,  False, "halt"),
        ("paper", True,  True,  "halt"),
        ("live",  False, False, "live"),   # the ONE live-resolving row
        ("live",  False, True,  "halt"),
        ("live",  True,  False, "halt"),
        ("live",  True,  True,  "halt"),
    ])
    def test_full_truth_table(self, trade_mode, halt, force_paper, expected):
        from backend.api.algo.actions import _resolve_mode

        agent = MagicMock()
        agent.trade_mode = trade_mode
        context = {"halt_live_trading": halt, "force_paper": force_paper}

        with patch("backend.shared.helpers.utils.is_prod_branch", return_value=True), \
             patch("backend.shared.helpers.settings.get_bool", return_value=True) as mock_get_bool:
            mode = _resolve_mode("place_order", agent, context)

        assert mode == expected, (
            f"trade_mode={trade_mode!r} halt={halt} force_paper={force_paper} "
            f"→ expected {expected!r}, got {mode!r}"
        )
        # The prod branch must never call get_bool() at all any more —
        # confirms the "ignores paper_trading_mode/shadow_mode entirely"
        # claim structurally, not just by coincidental outcome.
        mock_get_bool.assert_not_called()

    def test_exactly_one_of_eight_combinations_resolves_live(self):
        """Same grid, asserted as a single aggregate count — a belt-
        and-suspenders check that a future edit can't accidentally
        widen the 'live' outcome without this test noticing."""
        from backend.api.algo.actions import _resolve_mode

        live_count = 0
        for trade_mode in ("paper", "live"):
            for halt in (False, True):
                for force_paper in (False, True):
                    agent = MagicMock()
                    agent.trade_mode = trade_mode
                    with patch("backend.shared.helpers.utils.is_prod_branch", return_value=True):
                        mode = _resolve_mode(
                            "place_order", agent,
                            {"halt_live_trading": halt, "force_paper": force_paper},
                        )
                    assert mode in ("live", "halt")
                    if mode == "live":
                        live_count += 1

        assert live_count == 1


# ---------------------------------------------------------------------------
# 2. Prod ignores paper_trading_mode / shadow_mode entirely
# ---------------------------------------------------------------------------

class TestProdIgnoresLegacySettingsEntirely:
    @pytest.mark.parametrize("paper_val,shadow_val", [
        (True, True), (True, False), (False, True), (False, False),
    ])
    def test_resolve_mode_unaffected_by_any_legacy_flag_combination(
        self, paper_val, shadow_val,
    ):
        from backend.api.algo.actions import _resolve_mode

        agent = MagicMock()
        agent.trade_mode = "live"

        def _fake_get_bool(key, default=False):
            if key == "execution.paper_trading_mode":
                return paper_val
            if key == "execution.shadow_mode":
                return shadow_val
            return default

        with patch("backend.shared.helpers.utils.is_prod_branch", return_value=True), \
             patch("backend.shared.helpers.settings.get_bool", side_effect=_fake_get_bool) as mock_get_bool:
            mode = _resolve_mode("place_order", agent, {})

        # Always 'live' regardless of the legacy flags — halt is False
        # and force_paper is absent, and trade_mode='live'.
        assert mode == "live"
        mock_get_bool.assert_not_called()

    def test_get_current_mode_unaffected_by_any_legacy_flag_combination(self):
        from backend.api.routes.execution import _get_current_mode

        drv = MagicMock()
        drv.active = False
        cache = {
            "execution.halt_live_trading":   "false",
            "execution.paper_trading_mode":  "true",
            "execution.shadow_mode":         "true",
        }
        with patch("backend.api.algo.replay.driver.get_replay_driver", return_value=drv), \
             patch("backend.api.algo.sim.driver.get_driver", return_value=drv), \
             patch("backend.shared.helpers.settings._CACHE", cache):
            mode = _get_current_mode(is_prod=True)

        assert mode == "live"


# ---------------------------------------------------------------------------
# 3. OD-1 — ticket reject on prod
# ---------------------------------------------------------------------------

class TestOd1TicketRejectNonLiveOnProd:
    def test_paper_mode_rejected_on_prod(self):
        from backend.api.routes.orders_place import _ticket_reject_non_live_on_prod

        with patch("backend.shared.helpers.utils.is_prod_branch", return_value=True):
            with pytest.raises(HTTPException) as exc_info:
                _ticket_reject_non_live_on_prod("paper")

        assert exc_info.value.status_code == 403

    def test_live_mode_passes_through_on_prod(self):
        from backend.api.routes.orders_place import _ticket_reject_non_live_on_prod

        with patch("backend.shared.helpers.utils.is_prod_branch", return_value=True):
            _ticket_reject_non_live_on_prod("live")  # must not raise

    @pytest.mark.parametrize("mode", ["paper", "sim", "replay", "shadow", None, ""])
    def test_every_non_live_value_rejected_on_prod(self, mode):
        from backend.api.routes.orders_place import _ticket_reject_non_live_on_prod

        with patch("backend.shared.helpers.utils.is_prod_branch", return_value=True):
            with pytest.raises(HTTPException) as exc_info:
                _ticket_reject_non_live_on_prod(mode)
        assert exc_info.value.status_code == 403

    @pytest.mark.parametrize("mode", ["paper", "sim", "replay", "shadow", "live", None])
    def test_dev_never_rejects_any_mode(self, mode):
        """Dev regression guard — this check is a complete no-op there."""
        from backend.api.routes.orders_place import _ticket_reject_non_live_on_prod

        with patch("backend.shared.helpers.utils.is_prod_branch", return_value=False):
            _ticket_reject_non_live_on_prod(mode)  # must not raise


# ---------------------------------------------------------------------------
# 4. OD-1 — basket reject on prod (focused re-check)
# ---------------------------------------------------------------------------

class TestOd1BasketRejectNonLiveOnProd:
    def test_non_live_resolution_rejects_whole_basket_on_prod(self):
        from backend.api.routes.orders_basket import _bk_resolve_effective_mode

        with pytest.raises(HTTPException) as exc_info:
            _bk_resolve_effective_mode(
                "paper", halt=False, paper_trading_mode=False,
                shadow_on=False, is_prod=True,
            )
        assert exc_info.value.status_code == 403

    def test_live_resolution_passes_through_on_prod(self):
        from backend.api.routes.orders_basket import _bk_resolve_effective_mode

        assert _bk_resolve_effective_mode(
            "live", halt=False, paper_trading_mode=False,
            shadow_on=False, is_prod=True,
        ) == "live"

    def test_dev_never_rejects(self):
        from backend.api.routes.orders_basket import _bk_resolve_effective_mode

        assert _bk_resolve_effective_mode(
            "paper", halt=False, paper_trading_mode=False,
            shadow_on=False, is_prod=False,
        ) == "paper"


# ---------------------------------------------------------------------------
# 5. OD-6 — prod live-only cutover migration (real in-memory SQLite)
# ---------------------------------------------------------------------------

@pytest_asyncio.fixture
async def plo_session_factory():
    """Real `AlgoOrder` table only — `Setting`'s `schema` column is a
    Postgres-only JSONB type SQLite can't compile (same reason
    `test_halt_live_trading_switch.py` builds its own minimal `settings`
    Core Table rather than using the real ORM model). Not needed here
    anyway: every `settings.*` call in the functions under test is
    mocked directly (`get_bool`/`get_bool_fresh`/`set_bool`) — only
    `AlgoOrder` needs a real round trip."""
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(
            Base.metadata.create_all,
            tables=[AlgoOrder.__table__],
        )
    session_factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    yield session_factory
    await engine.dispose()


async def _seed_order(session_factory, *, order_id, mode, status="OPEN",
                       account="ZG0790", symbol="NIFTY25JULFUT", exchange="NFO"):
    async with session_factory() as session:
        session.add(AlgoOrder(
            id=order_id, account=account, symbol=symbol, exchange=exchange,
            transaction_type="BUY", quantity=1, status=status, mode=mode,
        ))
        await session.commit()


def _patch_async_session(session_factory):
    return patch("backend.api.database.async_session", new=session_factory)


class TestProdLiveOnlyCancelStaleOpenOrders:
    async def test_cancels_every_non_live_open_order_leaves_live_alone(
        self, plo_session_factory,
    ):
        from backend.api.algo.paper import _prod_live_only_cancel_stale_open_orders

        await _seed_order(plo_session_factory, order_id=1, mode="paper")
        await _seed_order(plo_session_factory, order_id=2, mode="shadow")
        await _seed_order(plo_session_factory, order_id=3, mode="sim")
        await _seed_order(plo_session_factory, order_id=4, mode="replay")
        await _seed_order(plo_session_factory, order_id=5, mode="live")
        await _seed_order(plo_session_factory, order_id=6, mode="paper", status="CANCELLED")

        with _patch_async_session(plo_session_factory), \
             patch("backend.api.algo.order_events.write_event", new=AsyncMock()) as mock_we:
            cancelled = await _prod_live_only_cancel_stale_open_orders()

        assert cancelled == 4
        mock_we.assert_awaited()  # one call per cancelled row
        assert mock_we.await_count == 4

        async with plo_session_factory() as session:
            rows = (await session.execute(select(AlgoOrder))).scalars().all()
        by_id = {r.id: r.status for r in rows}
        assert by_id[1] == "CANCELLED"
        assert by_id[2] == "CANCELLED"
        assert by_id[3] == "CANCELLED"
        assert by_id[4] == "CANCELLED"
        assert by_id[5] == "OPEN"        # live row untouched
        assert by_id[6] == "CANCELLED"   # already cancelled — untouched, still cancelled

    async def test_write_event_failure_for_one_row_does_not_abort_the_others(
        self, plo_session_factory,
    ):
        """A `write_event` failure for one row is caught and logged —
        the row stays CANCELLED (the DB write already committed before
        any event is written) and every OTHER row's event write still
        proceeds."""
        from backend.api.algo.paper import _prod_live_only_cancel_stale_open_orders

        await _seed_order(plo_session_factory, order_id=1, mode="paper")
        await _seed_order(plo_session_factory, order_id=2, mode="shadow")

        call_count = {"n": 0}

        async def _flaky_write_event(*a, **kw):
            call_count["n"] += 1
            if call_count["n"] == 1:
                raise RuntimeError("event sink unavailable")

        with _patch_async_session(plo_session_factory), \
             patch("backend.api.algo.order_events.write_event",
                   new=AsyncMock(side_effect=_flaky_write_event)):
            cancelled = await _prod_live_only_cancel_stale_open_orders()

        assert cancelled == 2
        assert call_count["n"] == 2
        async with plo_session_factory() as session:
            rows = (await session.execute(select(AlgoOrder))).scalars().all()
        assert {r.status for r in rows} == {"CANCELLED"}

    async def test_no_matching_rows_returns_zero_with_no_event_writes(
        self, plo_session_factory,
    ):
        from backend.api.algo.paper import _prod_live_only_cancel_stale_open_orders

        await _seed_order(plo_session_factory, order_id=1, mode="live")

        with _patch_async_session(plo_session_factory), \
             patch("backend.api.algo.order_events.write_event", new=AsyncMock()) as mock_we:
            cancelled = await _prod_live_only_cancel_stale_open_orders()

        assert cancelled == 0
        mock_we.assert_not_awaited()

    async def test_status_guard_never_clobbers_a_row_already_transitioned(
        self, plo_session_factory,
    ):
        """A row that was 'paper'/OPEN at SELECT time but genuinely
        transitioned to FILLED before the UPDATE runs (simulated here by
        seeding it as already FILLED) must be left alone — the
        `WHERE status='OPEN'` re-check at UPDATE time is the real guard,
        not merely the earlier SELECT."""
        from backend.api.algo.paper import _prod_live_only_cancel_stale_open_orders

        await _seed_order(plo_session_factory, order_id=1, mode="paper", status="FILLED")

        with _patch_async_session(plo_session_factory), \
             patch("backend.api.algo.order_events.write_event", new=AsyncMock()) as mock_we:
            cancelled = await _prod_live_only_cancel_stale_open_orders()

        assert cancelled == 0
        mock_we.assert_not_awaited()
        async with plo_session_factory() as session:
            row = (await session.execute(select(AlgoOrder))).scalar_one()
        assert row.status == "FILLED"  # never clobbered to CANCELLED


class TestRunProdLiveOnlyMigration:
    async def test_noop_on_dev(self, plo_session_factory):
        from backend.api.algo.paper import run_prod_live_only_migration

        with patch("backend.shared.helpers.utils.is_prod_branch", return_value=False):
            result = await run_prod_live_only_migration()

        assert result == {"forced_halt": False, "cancelled": 0}

    async def test_legacy_flag_read_failure_fails_safe_to_not_forced(
        self, plo_session_factory,
    ):
        """A DB error reading the legacy flags must never crash the
        whole migration or (worse) be mistaken for 'flags are set' —
        it fails safe to `forced_halt=False` and still proceeds to the
        OD-6 cancel step."""
        from backend.api.algo.paper import run_prod_live_only_migration

        with _patch_async_session(plo_session_factory), \
             patch("backend.shared.helpers.utils.is_prod_branch", return_value=True), \
             patch("backend.shared.helpers.settings.get_bool", return_value=False), \
             patch("backend.shared.helpers.settings.get_bool_fresh",
                   new=AsyncMock(side_effect=RuntimeError("db unavailable"))), \
             patch("backend.shared.helpers.settings.set_bool", new=AsyncMock()):
            result = await run_prod_live_only_migration()

        assert result["forced_halt"] is False
        assert result["cancelled"] == 0

    async def test_forces_halt_when_legacy_paper_flag_still_set_at_cutover(
        self, plo_session_factory,
    ):
        from backend.api.algo.paper import run_prod_live_only_migration

        async def _fresh(key, default=False):
            if key == "execution.paper_trading_mode":
                return True
            return False

        set_bool_mock = AsyncMock()
        with _patch_async_session(plo_session_factory), \
             patch("backend.shared.helpers.utils.is_prod_branch", return_value=True), \
             patch("backend.shared.helpers.settings.get_bool", return_value=False), \
             patch("backend.shared.helpers.settings.get_bool_fresh", side_effect=_fresh), \
             patch("backend.shared.helpers.settings.set_bool", set_bool_mock):
            result = await run_prod_live_only_migration()

        assert result["forced_halt"] is True
        halt_calls = [c for c in set_bool_mock.await_args_list
                      if c.args[0] == "execution.halt_live_trading"]
        assert any(c.args[1] is True for c in halt_calls)
        marker_calls = [c for c in set_bool_mock.await_args_list
                        if c.args[0] == "task_markers.prod_live_only_migration_done"]
        assert any(c.args[1] is True for c in marker_calls)

    async def test_forces_halt_when_legacy_shadow_flag_still_set_at_cutover(
        self, plo_session_factory,
    ):
        from backend.api.algo.paper import run_prod_live_only_migration

        async def _fresh(key, default=False):
            if key == "execution.shadow_mode":
                return True
            return False

        set_bool_mock = AsyncMock()
        with _patch_async_session(plo_session_factory), \
             patch("backend.shared.helpers.utils.is_prod_branch", return_value=True), \
             patch("backend.shared.helpers.settings.get_bool", return_value=False), \
             patch("backend.shared.helpers.settings.get_bool_fresh", side_effect=_fresh), \
             patch("backend.shared.helpers.settings.set_bool", set_bool_mock):
            result = await run_prod_live_only_migration()

        assert result["forced_halt"] is True

    async def test_no_force_halt_when_legacy_flags_already_clean(
        self, plo_session_factory,
    ):
        from backend.api.algo.paper import run_prod_live_only_migration

        set_bool_mock = AsyncMock()
        with _patch_async_session(plo_session_factory), \
             patch("backend.shared.helpers.utils.is_prod_branch", return_value=True), \
             patch("backend.shared.helpers.settings.get_bool", return_value=False), \
             patch("backend.shared.helpers.settings.get_bool_fresh",
                   new=AsyncMock(return_value=False)), \
             patch("backend.shared.helpers.settings.set_bool", set_bool_mock):
            result = await run_prod_live_only_migration()

        assert result["forced_halt"] is False
        halt_calls = [c for c in set_bool_mock.await_args_list
                      if c.args[0] == "execution.halt_live_trading"]
        assert halt_calls == []

    async def test_idempotent_second_run_is_a_complete_noop(self, plo_session_factory):
        """Running the migration twice must never double-cancel a row
        or error — the second run short-circuits entirely on the
        one-shot marker."""
        from backend.api.algo.paper import run_prod_live_only_migration

        await _seed_order(plo_session_factory, order_id=1, mode="paper")

        marker_state = {"done": False}

        def _get_bool(key, default=False):
            if key == "task_markers.prod_live_only_migration_done":
                return marker_state["done"]
            return default

        async def _set_bool(key, value, **kwargs):
            if key == "task_markers.prod_live_only_migration_done":
                marker_state["done"] = bool(value)

        with _patch_async_session(plo_session_factory), \
             patch("backend.shared.helpers.utils.is_prod_branch", return_value=True), \
             patch("backend.shared.helpers.settings.get_bool", side_effect=_get_bool), \
             patch("backend.shared.helpers.settings.get_bool_fresh",
                   new=AsyncMock(return_value=False)), \
             patch("backend.shared.helpers.settings.set_bool", side_effect=_set_bool), \
             patch("backend.api.algo.order_events.write_event", new=AsyncMock()):
            first = await run_prod_live_only_migration()
            second = await run_prod_live_only_migration()

        assert first["cancelled"] == 1
        assert second == {"forced_halt": False, "cancelled": 0}
        assert marker_state["done"] is True

        async with plo_session_factory() as session:
            row = (await session.execute(select(AlgoOrder))).scalar_one()
        assert row.status == "CANCELLED"  # only ever cancelled once


# ---------------------------------------------------------------------------
# 6. Dev byte-identical regression — this sprint touches prod branches only
# ---------------------------------------------------------------------------

class TestDevByteIdenticalRegression:
    """Sprint 6 only removes/retires code on the PROD branch of
    `_resolve_mode`, `_get_current_mode` and `_bk_resolve_effective_mode`.
    Every dev-branch (`is_prod=False`) combination below must produce
    the exact same result it did before this sprint — a dedicated
    regression, not merely "I didn't touch those lines"."""

    @pytest.mark.parametrize("trade_mode,halt,force_paper,sim_mode,replay_mode", [
        ("paper", False, False, False, False),
        ("live",  False, False, False, False),
        ("paper", True,  False, False, False),
        ("live",  True,  False, False, False),
        ("paper", False, True,  False, False),
        ("live",  False, True,  False, False),
        ("live",  True,  True,  False, False),
        ("live",  False, False, True,  False),   # sim wins regardless of branch
        ("live",  False, False, False, True),    # replay wins regardless of branch
    ])
    def test_resolve_mode_dev_grid(
        self, trade_mode, halt, force_paper, sim_mode, replay_mode,
    ):
        from backend.api.algo.actions import _resolve_mode

        agent = MagicMock()
        agent.trade_mode = trade_mode
        context = {
            "halt_live_trading": halt, "force_paper": force_paper,
            "sim_mode": sim_mode, "replay_mode": replay_mode,
        }

        # Sprint 8 — dev's branch now also reads `execution.shadow_mode`
        # (ahead of the bare 'paper' fallback). Pinned False here so this
        # grid stays the byte-identical regression it always was for
        # every combination of halt/force_paper/trade_mode — the
        # dedicated shadow=True cases live in
        # `test_actions_coverage.py::test_resolve_mode_dev_branch_shadow`
        # and `..._shadow_force_paper_wins`.
        with patch("backend.shared.helpers.utils.is_prod_branch", return_value=False), \
             patch("backend.shared.helpers.settings.get_bool", return_value=False):
            mode = _resolve_mode("place_order", agent, context)

        if sim_mode:
            assert mode == "sim"
        elif replay_mode:
            assert mode == "replay"
        else:
            # Dev's own branch is a bare 'paper' for every broker action
            # when shadow_mode is off — untouched by
            # halt/force_paper/trade_mode.
            assert mode == "paper"

    @pytest.mark.parametrize("dev_active,halt,shadow,paper", [
        (False, False, False, False),
        (True,  False, False, False),
        (True,  True,  True,  True),
    ])
    def test_get_current_mode_dev_grid(self, dev_active, halt, shadow, paper):
        from backend.api.routes.execution import _get_current_mode

        drv = MagicMock()
        drv.active = False
        cache = {
            "execution.dev_active":          "true" if dev_active else "false",
            "execution.halt_live_trading":   "true" if halt else "false",
            "execution.shadow_mode":         "true" if shadow else "false",
            "execution.paper_trading_mode":  "true" if paper else "false",
        }
        with patch("backend.api.algo.replay.driver.get_replay_driver", return_value=drv), \
             patch("backend.api.algo.sim.driver.get_driver", return_value=drv), \
             patch("backend.shared.helpers.settings._CACHE", cache):
            mode = _get_current_mode(is_prod=False)

        # Sprint 8 — dev_active=True + shadow=True now resolves 'shadow'
        # (SHADOW moved from prod-only to dev-only; see
        # `test_execution_mode.py::test_get_mode_shadow_on_dev` for the
        # dedicated case). Every other row in this grid has shadow=False
        # and is unaffected: dev_active decides idle vs paper exactly as
        # before this sprint.
        if not dev_active:
            assert mode == "idle"
        elif shadow:
            assert mode == "shadow"
        else:
            assert mode == "paper"

    @pytest.mark.parametrize("client_mode,halt,ptm,shadow_on", [
        ("paper", False, False, False),
        (None,    False, False, False),
    ])
    def test_bk_resolve_effective_mode_dev_grid(self, client_mode, halt, ptm, shadow_on):
        from backend.api.routes.orders_basket import _bk_resolve_effective_mode

        mode = _bk_resolve_effective_mode(
            client_mode, halt=halt, paper_trading_mode=ptm,
            shadow_on=shadow_on, is_prod=False,
        )
        # On dev, the prod-only halt-raise and the Sprint 6 reject-on-
        # non-live gate never fire. `shadow_on` still wins unconditionally
        # (unaffected by `is_prod` — see the function's own precedence);
        # every other combination degrades to 'paper', exactly as before
        # this sprint. (audit-1/F5, 2026-12: the "live" rows this grid
        # used to include moved to
        # `test_bk_resolve_effective_mode_dev_grid_live_now_refuses`
        # below — they no longer degrade to paper/shadow at all.)
        assert mode == ("shadow" if shadow_on else "paper")

    @pytest.mark.parametrize("halt,ptm,shadow_on", [
        (False, False, False),
        (False, True,  False),
        (False, False, True),
        (True,  False, False),
    ])
    def test_bk_resolve_effective_mode_dev_grid_live_now_refuses(self, halt, ptm, shadow_on):
        """audit-1/F5 (2026-12) — superseded the pre-fix grid above for
        every `client_mode="live"` row. An EXPLICIT client-requested
        `mode="live"` on dev now refuses outright (403, same outcome
        `/ticket`'s own `_opp_live_check_mode_gates()` already gave this
        exact scenario) instead of silently degrading to "paper" (or,
        when `shadow_on=True`, to "shadow") — the confirmed bug this fix
        closes. Checked ahead of `shadow_on` unconditionally, same as
        `/ticket`'s own `is_prod_branch()` check runs before that
        function ever looks at shadow/paper_trading_mode at all."""
        from backend.api.routes.orders_basket import _bk_resolve_effective_mode

        with pytest.raises(HTTPException) as exc_info:
            _bk_resolve_effective_mode(
                "live", halt=halt, paper_trading_mode=ptm,
                shadow_on=shadow_on, is_prod=False,
            )
        assert exc_info.value.status_code == 403
