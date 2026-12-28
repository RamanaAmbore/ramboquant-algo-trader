"""
Phase 0 (2026-10-31) — two contained sim-engine bug fixes, per
`.claude/PLAN.md`:

1. `simulator.block_during_market_hours`'s seeded default flipped
   True -> False. SimDriver's own agent-evaluation context
   (`market_state` in `sim/driver.py`) already fully ignores real
   wall-clock market status, so hard-blocking a sim START while a real
   exchange is open was backwards for a backtesting/scenario tool.
   The gate mechanism itself is untouched — an operator who wants it
   can still turn it back on via /admin/settings.

2. `SimDriver._internal_stop()` used to log the count of still-open
   paper orders at stop time but never wrote a terminal status to
   them — the owning `PaperTradeEngine` is discarded with those rows
   left dangling at `status='OPEN', mode='sim'` forever. Fixed via
   `_sd_finalize_stale_open_orders()`, which reuses
   `PaperTradeEngine.cancel_paper_order(..., source="sim_stop")` — the
   exact mechanism the operator Kill button and the MCP cancel tool
   already use.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, time as dtime
from unittest.mock import AsyncMock, MagicMock, patch
from zoneinfo import ZoneInfo

import pytest

IST = ZoneInfo("Asia/Kolkata")

# A fixture time where MCX genuinely reads OPEN under the real gate logic
# (plain weekday, inside the 09:00-23:30 commodity session, no holiday).
_MARKET_OPEN_NOW = datetime(2026, 10, 19, 18, 0, tzinfo=IST)  # Monday


def _fake_holidays(exchange: str) -> set:
    return set()


def _fake_special_sessions(exchange: str) -> list:
    return []


# ---------------------------------------------------------------------------
# Fix 1 — simulator.block_during_market_hours default flipped True -> False
# ---------------------------------------------------------------------------

def test_seed_default_is_false():
    """The SEEDS tuple — the actual seeded default, not just a read-site
    fallback — must ship False. Existing/fresh installs both read this
    through `_upsert_seeds` / `_flip_sim_block_default_once`."""
    from backend.shared.helpers.settings import SEEDS

    row = next(s for s in SEEDS if s[1] == "simulator.block_during_market_hours")
    assert row[2] == "bool"
    assert row[3] is False, (
        "simulator.block_during_market_hours must seed False by default "
        "(2026-10-31) — blocking sim starts during real market hours is "
        "backwards for a tool whose own engine already ignores real "
        "wall-clock market status"
    )


def test_read_site_fallbacks_no_longer_default_true():
    """Both get_bool call sites in routes/simulator.py must pass False as
    their own in-code fallback, matching the new seeded default — not just
    the seed tuple changing while a stale read-site literal silently keeps
    the old behaviour whenever the DB/YAML lookup misses."""
    import inspect
    from backend.api.routes import simulator as sim

    src = inspect.getsource(sim)
    assert 'get_bool("simulator.block_during_market_hours", True)' not in src
    assert src.count('get_bool("simulator.block_during_market_hours", False)') == 2


def test_sim_start_not_blocked_by_default_during_real_market_hours():
    """Starting a sim while a real segment is open must NOT raise 409 by
    default — no explicit DB/YAML override present, so the call falls
    through to the (now False) in-code fallback. This is the actual
    behaviour change, not just a settings-table fixture."""
    from backend.api.routes import simulator as sim
    from backend.shared.helpers import settings
    from backend.api import background as bg

    # Simulate "no seeded row yet" / "not explicitly overridden" — the
    # in-process cache has no entry for this key, and there is no YAML
    # fallback for it either (confirmed: not present in backend_config.yaml).
    # patch.dict snapshots + restores the whole _CACHE dict so popping this
    # one key here can't leak into any other test that runs in the same
    # process.
    with patch.dict(settings._CACHE, {}, clear=False):
        settings._CACHE.pop("simulator.block_during_market_hours", None)

        with patch.object(bg, "_get_segments", return_value=[
                {"name": "MCX", "hours_start": dtime(9, 0), "hours_end": dtime(23, 30),
                 "holiday_exchange": "MCX"},
             ]), \
             patch("backend.brokers.broker_apis.fetch_holidays", side_effect=_fake_holidays), \
             patch("backend.brokers.broker_apis.fetch_special_sessions", side_effect=_fake_special_sessions), \
             patch("backend.shared.helpers.date_time_utils.timestamp_indian", return_value=_MARKET_OPEN_NOW):
            # Precondition: the market really does read open at this fixture,
            # otherwise this test would pass for the wrong reason (segment
            # closed, not "gate defaults off").
            assert sim._markets_currently_open() is True
            # The real assertion: no HTTPException(409) raised by default.
            sim._market_hours_block_check()  # must not raise


def test_sim_start_can_still_be_blocked_when_operator_opts_in():
    """The gate mechanism itself is NOT removed — an operator who
    explicitly flips the setting back on must still get the 409."""
    from backend.api.routes import simulator as sim
    from backend.api import background as bg
    from litestar.exceptions import HTTPException

    with patch("backend.shared.helpers.settings.get_bool", return_value=True), \
         patch.object(bg, "_get_segments", return_value=[
             {"name": "MCX", "hours_start": dtime(9, 0), "hours_end": dtime(23, 30),
              "holiday_exchange": "MCX"},
         ]), \
         patch("backend.brokers.broker_apis.fetch_holidays", side_effect=_fake_holidays), \
         patch("backend.brokers.broker_apis.fetch_special_sessions", side_effect=_fake_special_sessions), \
         patch("backend.shared.helpers.date_time_utils.timestamp_indian", return_value=_MARKET_OPEN_NOW):
        with pytest.raises(HTTPException) as exc_info:
            sim._market_hours_block_check()
    assert exc_info.value.status_code == 409


# ---------------------------------------------------------------------------
# Fix 1b — the one-shot DB migration that flips an ALREADY-SEEDED row's
# `value`, since `_upsert_seeds` never touches `value` on an existing row.
# ---------------------------------------------------------------------------

class _FakeSettingRow:
    def __init__(self, value: str):
        self.value = value


def test_flip_sim_block_default_once_flips_existing_true_value():
    from backend.shared.helpers import settings

    session = MagicMock()
    row = _FakeSettingRow("true")
    existing_by_key = {"simulator.block_during_market_hours": row}

    flipped = settings._flip_sim_block_default_once(session, existing_by_key)

    assert flipped is True
    assert row.value == "false", (
        "an existing install's untouched auto-seeded row (still at the "
        "old default 'true') must be flipped by this one-shot migration"
    )
    session.add.assert_called_once()
    added_row = session.add.call_args.args[0]
    assert added_row.key == settings._SIM_BLOCK_DEFAULT_FLIP_MARKER
    assert added_row.category == "task_markers"


def test_flip_sim_block_default_once_is_noop_when_marker_already_present():
    from backend.shared.helpers import settings

    session = MagicMock()
    row = _FakeSettingRow("true")
    existing_by_key = {
        "simulator.block_during_market_hours": row,
        settings._SIM_BLOCK_DEFAULT_FLIP_MARKER: MagicMock(),
    }

    flipped = settings._flip_sim_block_default_once(session, existing_by_key)

    assert flipped is False
    assert row.value == "true", "already-flipped-once database must never re-flip"
    session.add.assert_not_called()


def test_flip_sim_block_default_once_leaves_non_true_value_untouched():
    """An operator who already set it to 'false' (or any non-'true'
    value) keeps that exact value — only a bare 'true' gets flipped."""
    from backend.shared.helpers import settings

    session = MagicMock()
    row = _FakeSettingRow("false")
    existing_by_key = {"simulator.block_during_market_hours": row}

    flipped = settings._flip_sim_block_default_once(session, existing_by_key)

    assert flipped is True  # marker row still gets written exactly once
    assert row.value == "false"


def test_flip_sim_block_default_once_handles_missing_row_gracefully():
    """A database with no simulator.block_during_market_hours row at all
    (fresh install, inserted by _upsert_seeds in the SAME seed_settings()
    call, so not yet in `existing_by_key`) must not raise."""
    from backend.shared.helpers import settings

    session = MagicMock()
    existing_by_key: dict = {}

    flipped = settings._flip_sim_block_default_once(session, existing_by_key)

    assert flipped is True
    session.add.assert_called_once()


# ---------------------------------------------------------------------------
# Fix 2 — SimDriver._internal_stop() must finalize stale OPEN paper orders
# ---------------------------------------------------------------------------

def _make_stale_sim_order(order_id: int = 4242) -> dict:
    return {
        "algo_order_id": order_id,
        "account": "ZG0790",
        "symbol": "NIFTY25JULFUT",
        "side": "BUY",
        "qty": 50,
        "limit_price": 100.0,
        "exchange": "NFO",
        "status": "OPEN",
        "attempts": 1,
    }


def _patch_db_session(row: MagicMock):
    mock_session = AsyncMock()
    mock_session.execute = AsyncMock(
        return_value=MagicMock(scalar_one_or_none=MagicMock(return_value=row))
    )
    mock_session.commit = AsyncMock()
    mock_session.__aenter__ = AsyncMock(return_value=mock_session)
    mock_session.__aexit__ = AsyncMock(return_value=False)
    return MagicMock(return_value=mock_session)


@pytest.fixture
def sim_driver_clean():
    """SimDriver() always returns the process-wide singleton (`__new__`
    reuses `cls._instance`; `__init__` no-ops once `_initialized` is set)
    — there is no "fresh instance" for direct construction, matching
    `test_sim_recording.py`'s own documented caveat. Save/restore the
    handful of fields this test touches so no state leaks into other
    tests that also reach the singleton."""
    from backend.api.algo.sim.driver import SimDriver

    d = SimDriver()
    saved = {
        "active": d.active,
        "_run_active": d._run_active,
        "_scheduler_task": d._scheduler_task,
        "_task": d._task,
        "_recording_active": d._recording_active,
        "iteration_end_reason": d.iteration_end_reason,
        "open_orders": list(d._paper._open_orders),
    }
    try:
        yield d
    finally:
        d.active = saved["active"]
        d._run_active = saved["_run_active"]
        d._scheduler_task = saved["_scheduler_task"]
        d._task = saved["_task"]
        d._recording_active = saved["_recording_active"]
        d.iteration_end_reason = saved["iteration_end_reason"]
        d._paper._open_orders = saved["open_orders"]


@pytest.mark.asyncio
async def test_stop_finalizes_stale_open_sim_order_to_cancelled(sim_driver_clean):
    """The core regression: a sim order left OPEN when stop() runs must
    get a real terminal status, not be abandoned forever. Pre-fix, this
    assertion fails — row.status stays 'OPEN' because _internal_stop
    never called cancel_paper_order on it."""
    d = sim_driver_clean
    d.active = True
    d._run_active = False
    d._scheduler_task = None
    d._recording_active = False

    order = _make_stale_sim_order(4242)
    d._paper._open_orders = [dict(order)]

    row = MagicMock()
    row.id = order["algo_order_id"]
    row.status = "OPEN"
    row.attempts = 0
    row.detail = ""

    with (
        patch("backend.api.database.async_session", _patch_db_session(row)),
        patch("backend.api.algo.order_events.write_event", AsyncMock()),
        patch("backend.api.routes.orders._postback_broadcast_fanout", MagicMock()),
        patch("backend.shared.helpers.utils.mask_account", return_value="ZG####"),
    ):
        await d.stop()
        # cancel_paper_order's DB write is fire-and-forget via
        # asyncio.create_task — drain the engine's own pending-update
        # bookkeeping set (same mechanism paper.py itself tracks) before
        # asserting on the row.
        pending = list(d._paper._pending_updates)
        if pending:
            await asyncio.gather(*pending)

    assert row.status == "CANCELLED", (
        "a sim order still OPEN when the sim session stops must not be "
        "abandoned forever at status='OPEN'"
    )
    assert "sim session" in row.detail.lower()


@pytest.mark.asyncio
async def test_stop_is_a_noop_when_no_open_orders(sim_driver_clean):
    """No open orders at stop time — no DB calls, no crash."""
    d = sim_driver_clean
    d.active = True
    d._run_active = False
    d._scheduler_task = None
    d._recording_active = False
    d._paper._open_orders = []

    with patch("backend.api.database.async_session") as mock_async_session:
        await d.stop()
        await asyncio.sleep(0.01)
        mock_async_session.assert_not_called()


@pytest.mark.asyncio
async def test_stop_finalizes_multiple_stale_open_orders(sim_driver_clean):
    """More than one abandoned order at stop time — every one of them
    gets finalized, not just the first."""
    d = sim_driver_clean
    d.active = True
    d._run_active = False
    d._scheduler_task = None
    d._recording_active = False

    orders = [_make_stale_sim_order(100), _make_stale_sim_order(101)]
    d._paper._open_orders = [dict(o) for o in orders]

    rows = {}
    for o in orders:
        r = MagicMock()
        r.id = o["algo_order_id"]
        r.status = "OPEN"
        r.attempts = 0
        r.detail = ""
        rows[o["algo_order_id"]] = r

    async def _fake_safe_update_cancel(order_dict, *, source="operator"):
        rows[order_dict["algo_order_id"]].status = "CANCELLED"

    with patch.object(d._paper, "_safe_update_algo_order_cancel", _fake_safe_update_cancel):
        await d.stop()
        pending = list(d._paper._pending_updates)
        if pending:
            await asyncio.gather(*pending)

    assert all(r.status == "CANCELLED" for r in rows.values())


def test_sim_stop_finalize_reuses_cancel_paper_order_mechanism():
    """Source-level guard — `_sd_finalize_stale_open_orders` must call
    the EXISTING `cancel_paper_order` mechanism (same path the operator
    Kill button and the MCP cancel tool use), not a new independent
    AlgoOrder-status-transition implementation."""
    import inspect
    from backend.api.algo.sim.driver import SimDriver

    src = inspect.getsource(SimDriver._sd_finalize_stale_open_orders)
    assert "cancel_paper_order" in src
    assert 'source="sim_stop"' in src


def test_internal_stop_calls_finalize_before_recording_count():
    """Source-level guard — _internal_stop must now delegate its whole
    teardown (settings revert, stale-order finalize, tick-log entry,
    recording flush, kick_performance) to the shared `_finalize_iteration`
    helper (Sprint 12 extraction), rather than inlining the open-order
    count + recording logic itself. The original regression this test
    guarded against — a second `open_order_details()` call made AFTER
    the cancel loop, which would always read back 0 — is now guarded
    inside `_finalize_iteration` itself (see
    `test_finalize_iteration_uses_stale_order_count_from_finalize_call`
    below), since that is where the count is produced today."""
    import inspect
    from backend.api.algo.sim.driver import SimDriver

    src = inspect.getsource(SimDriver._internal_stop)
    assert "_finalize_iteration" in src
    assert "_sd_finalize_stale_open_orders" not in src, (
        "_internal_stop must not call _sd_finalize_stale_open_orders "
        "directly any more — that now happens inside _finalize_iteration, "
        "the single shared teardown helper"
    )


@pytest.mark.asyncio
async def test_internal_stop_recording_kind_stays_sim_stop_not_sim_stopped(
    sim_driver_clean,
):
    """Regression: _finalize_iteration maps reason -> recording kind as
    f"sim_{reason}" generically, which would rename the normal stop
    path's recording event from "sim_stop" to "sim_stopped" — a real
    behaviour change this sprint must NOT introduce (the brief requires
    _internal_stop to stay byte-identical). Pins the exact kind string
    and payload shape a normal operator Stop has always recorded."""
    d = sim_driver_clean
    d.active = True
    d._run_active = False
    d._scheduler_task = None
    d._recording_active = True
    d._paper._open_orders = []

    with (
        patch.object(d, "_record") as mock_record,
        patch("backend.api.background.kick_performance"),
        patch("asyncio.create_task") as mock_create_task,
    ):
        await d.stop()
        # asyncio.create_task is mocked, so the real coroutine it was
        # handed (self._flush_recording()) is never actually scheduled
        # or awaited against the singleton driver — close it explicitly
        # to avoid a stray "coroutine was never awaited" RuntimeWarning
        # surfacing on a later, unrelated test during garbage collection.
        if mock_create_task.called:
            mock_create_task.call_args.args[0].close()

    mock_record.assert_called_once()
    kind, payload = mock_record.call_args.args
    assert kind == "sim_stop", (
        "the normal-stop recording event kind must stay the literal "
        "'sim_stop' it has always been — not 'sim_stopped'"
    )
    assert set(payload.keys()) == {"tick_index", "positions_left", "open_orders"}


# ---------------------------------------------------------------------------
# Sprint 12 — _finalize_iteration() shared teardown, and its two new
# callers: _run_loop()'s crash handler and _check_auto_complete().
# ---------------------------------------------------------------------------

def test_finalize_iteration_uses_stale_order_count_from_finalize_call():
    """Source-level guard — _finalize_iteration must capture the
    open-order count from _sd_finalize_stale_open_orders()'s own return
    value (used for both the recording payload and the return value),
    never a second open_order_details() call made after the cancel loop
    (which would always read back 0)."""
    import inspect
    from backend.api.algo.sim.driver import SimDriver

    src = inspect.getsource(SimDriver._finalize_iteration)
    assert "_sd_finalize_stale_open_orders" in src
    assert "stale_open_orders" in src


@pytest.mark.asyncio
async def test_finalize_iteration_reverts_settings_finalizes_orders_and_records_tick(
    sim_driver_clean,
):
    """Direct unit test of the shared helper: settings reverted, stale
    orders finalized, a tick-log entry written with the caller's own
    kind/note, and kick_performance attempted."""
    d = sim_driver_clean
    d.active = True
    d._recording_active = False
    d._setting_overrides = {"some.setting": "old_value"}

    order = _make_stale_sim_order(5050)
    d._paper._open_orders = [dict(order)]

    row = MagicMock()
    row.id = order["algo_order_id"]
    row.status = "OPEN"
    row.attempts = 0
    row.detail = ""

    from backend.shared.helpers.settings import _OVERRIDES

    with (
        patch("backend.api.database.async_session", _patch_db_session(row)),
        patch("backend.api.algo.order_events.write_event", AsyncMock()),
        patch("backend.api.routes.orders._postback_broadcast_fanout", MagicMock()),
        patch("backend.shared.helpers.utils.mask_account", return_value="ZG####"),
        patch("backend.api.background.kick_performance") as mock_kick,
        patch.dict(_OVERRIDES, {"some.setting": "new_value"}, clear=False),
    ):
        tick_log_before = len(d._tick_log)
        result = d._finalize_iteration("my_reason", "my note text")
        pending = list(d._paper._pending_updates)
        if pending:
            await asyncio.gather(*pending)

        # 1. settings reverted — must be asserted INSIDE the patch.dict
        # scope, since exiting it restores _CACHE to its pre-test state.
        assert "some.setting" not in _OVERRIDES
        assert d._setting_overrides == {}
        # 4. kick_performance attempted
        mock_kick.assert_called_once()

    # 2. stale orders finalized + returned
    assert row.status == "CANCELLED"
    assert len(result) == 1
    assert result[0]["algo_order_id"] == 5050
    # 3. tick-log entry written with the caller's own kind/note — the
    # cancel of the stale order ALSO writes its own tick-log entry (via
    # PaperTradeEngine._record_event), so we assert on the terminal
    # entry's own fields, not a strict +1 count delta.
    assert len(d._tick_log) > tick_log_before
    last_entry = d._tick_log[-1]
    assert last_entry["kind"] == "my_reason"
    assert last_entry["note"] == "my note text"


def test_finalize_iteration_schedules_flush_only_when_recording_active(
    sim_driver_clean,
):
    """Regression guard for the existing `if self._recording_active:`
    conditional around the recording-flush schedule — must still be
    skipped entirely when recording is off, and still attempted when on."""
    d = sim_driver_clean
    d.active = True
    d._paper._open_orders = []

    # recording OFF — no _record(), no create_task for flush
    d._recording_active = False
    with (
        patch("backend.api.background.kick_performance"),
        patch.object(d, "_record") as mock_record,
        patch("asyncio.create_task") as mock_create_task,
    ):
        d._finalize_iteration("off_case", "note")
        mock_record.assert_not_called()
        mock_create_task.assert_not_called()

    # recording ON — _record() called with sim_<reason>, flush scheduled
    d._recording_active = True
    with (
        patch("backend.api.background.kick_performance"),
        patch.object(d, "_record") as mock_record,
        patch("asyncio.create_task") as mock_create_task,
    ):
        d._finalize_iteration("on_case", "note")
        mock_record.assert_called_once()
        assert mock_record.call_args.args[0] == "sim_on_case"
        mock_create_task.assert_called_once()
        # asyncio.create_task is mocked, so the real coroutine it was
        # handed (self._flush_recording()) is never actually scheduled
        # or awaited — close it explicitly to avoid a stray "coroutine
        # was never awaited" RuntimeWarning surfacing on a later,
        # unrelated test during garbage collection.
        mock_create_task.call_args.args[0].close()
    d._recording_active = False


def test_finalize_iteration_swallows_kick_performance_exception(sim_driver_clean):
    """kick_performance failing must never propagate out of
    _finalize_iteration — it's a best-effort nudge, not load-bearing."""
    d = sim_driver_clean
    d.active = True
    d._recording_active = False
    d._paper._open_orders = []

    with patch(
        "backend.api.background.kick_performance",
        side_effect=RuntimeError("boom"),
    ):
        # must not raise
        d._finalize_iteration("reason", "note")


# ---------------------------------------------------------------------------
# Sprint 12 — _run_loop()'s own crash handler must run the full finalize
# sequence, not just flip self.active.
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_run_loop_crash_handler_runs_full_finalize(sim_driver_clean):
    """A loop-body exception must: set iteration_end_reason='failed',
    set active=False, revert settings, finalize any stale OPEN order
    (source='sim_stop' — reused, no separate 'crashed' label), record a
    tick-log entry with kind='failed', and attempt kick_performance —
    i.e. the identical teardown _internal_stop() gives a normal Stop."""
    d = sim_driver_clean
    d.active = True
    d.iteration_end_reason = None
    d._recording_active = False
    d._setting_overrides = {"crash.setting": "old"}

    order = _make_stale_sim_order(7070)
    d._paper._open_orders = [dict(order)]

    row = MagicMock()
    row.id = order["algo_order_id"]
    row.status = "OPEN"
    row.attempts = 0
    row.detail = ""

    from backend.shared.helpers.settings import _OVERRIDES

    with (
        patch.object(d, "_sd_check_global_cap", return_value=False),
        patch.object(d, "_sd_check_iteration_cap", AsyncMock(return_value=False)),
        patch.object(
            d, "_apply_next_tick", side_effect=RuntimeError("tick blew up"),
        ),
        patch("backend.api.database.async_session", _patch_db_session(row)),
        patch("backend.api.algo.order_events.write_event", AsyncMock()),
        patch("backend.api.routes.orders._postback_broadcast_fanout", MagicMock()),
        patch("backend.shared.helpers.utils.mask_account", return_value="ZG####"),
        patch("backend.api.background.kick_performance") as mock_kick,
        patch.dict(_OVERRIDES, {"crash.setting": "new"}, clear=False),
    ):
        tick_log_before = len(d._tick_log)
        await d._run_loop()
        pending = list(d._paper._pending_updates)
        if pending:
            await asyncio.gather(*pending)

        # Asserted INSIDE the patch.dict scope — exiting it restores
        # _CACHE to its pre-test state.
        assert "crash.setting" not in _OVERRIDES, "settings must be reverted on crash"
        mock_kick.assert_called_once()

    assert d.iteration_end_reason == "failed"
    assert d.active is False
    assert row.status == "CANCELLED", (
        "a sim order still OPEN at crash time must be finalized, same as "
        "a normal stop"
    )
    # the cancel of the stale order ALSO writes its own tick-log entry
    # (via PaperTradeEngine._record_event), so assert on the terminal
    # entry's own fields, not a strict +1 count delta.
    assert len(d._tick_log) > tick_log_before
    assert d._tick_log[-1]["kind"] == "failed"


@pytest.mark.asyncio
async def test_run_loop_crash_handler_preserves_existing_end_reason(sim_driver_clean):
    """If something upstream already set iteration_end_reason before the
    crash (e.g. time_limit), the crash handler must not clobber it —
    pre-existing `if not self.iteration_end_reason` guard, unchanged."""
    d = sim_driver_clean
    d.active = True
    d.iteration_end_reason = "time_limit"
    d._recording_active = False
    d._paper._open_orders = []

    with (
        patch.object(d, "_sd_check_global_cap", return_value=False),
        patch.object(d, "_sd_check_iteration_cap", AsyncMock(return_value=False)),
        patch.object(
            d, "_apply_next_tick", side_effect=RuntimeError("tick blew up"),
        ),
        patch("backend.api.background.kick_performance"),
    ):
        await d._run_loop()

    assert d.iteration_end_reason == "time_limit"
    assert d.active is False


def _ast_function_calls_task_cancel(func_source: str) -> bool:
    """True if any statement in `func_source` is a real call to
    `self._task.cancel(...)` — comments and the docstring are never
    part of the AST, so this is immune to wording in either."""
    import ast
    import textwrap

    tree = ast.parse(textwrap.dedent(func_source))
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        f = node.func
        if (
            isinstance(f, ast.Attribute) and f.attr == "cancel"
            and isinstance(f.value, ast.Attribute) and f.value.attr == "_task"
            and isinstance(f.value.value, ast.Name) and f.value.value.id == "self"
        ):
            return True
    return False


def _ast_function_assigns_or_reads_attr(func_source: str, attr: str) -> bool:
    """True if `func_source` has a real AST node reading or assigning
    `self.<attr>` — comments and the docstring are never part of the
    AST, so this is immune to wording in either."""
    import ast
    import textwrap

    tree = ast.parse(textwrap.dedent(func_source))
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Attribute) and node.attr == attr
            and isinstance(node.value, ast.Name) and node.value.id == "self"
        ):
            return True
    return False


def test_run_loop_crash_handler_does_not_cancel_its_own_task():
    """AST-level guard — the crash-handler branch inside _run_loop must
    never call self._task.cancel() on itself (it is running INSIDE the
    very coroutine self._task wraps); only _finalize_iteration (which
    itself never touches self._task) may be called there."""
    import inspect
    from backend.api.algo.sim.driver import SimDriver

    src = inspect.getsource(SimDriver._run_loop)
    assert "_finalize_iteration" in src
    assert not _ast_function_calls_task_cancel(src)


def test_finalize_iteration_does_not_touch_active_or_task():
    """AST-level guard — _finalize_iteration must never read or assign
    self.active or self._task; every caller already owns that
    responsibility in a way that differs per call site (see docstring)."""
    import inspect
    from backend.api.algo.sim.driver import SimDriver

    src = inspect.getsource(SimDriver._finalize_iteration)
    assert not _ast_function_assigns_or_reads_attr(src, "active")
    assert not _ast_function_assigns_or_reads_attr(src, "_task")


# ---------------------------------------------------------------------------
# Sprint 12 — _check_auto_complete() must run the full finalize sequence,
# and must not double-record the terminal tick-log entry.
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_check_auto_complete_runs_full_finalize_exactly_once(sim_driver_clean):
    """When the book is genuinely empty (no positions, no open sim
    orders): settings reverted, any stale order finalized, kick_performance
    attempted, and — the specific regression this sprint must prove —
    exactly ONE _record_tick call with kind='completed', never two (the
    old code had a standalone _record_tick plus what would otherwise be
    a second one inside the new shared helper)."""
    d = sim_driver_clean
    d.active = True
    d._recording_active = False
    d._positions_rows = []
    d._setting_overrides = {"ac.setting": "old"}

    order = _make_stale_sim_order(9090)
    d._paper._open_orders = [dict(order)]

    row = MagicMock()
    row.id = order["algo_order_id"]
    row.status = "OPEN"
    row.attempts = 0
    row.detail = ""

    from backend.shared.helpers.settings import _OVERRIDES

    with (
        patch.object(d._paper, "has_open_orders", return_value=False),
        patch("backend.api.database.async_session", _patch_db_session(row)),
        patch("backend.api.algo.order_events.write_event", AsyncMock()),
        patch("backend.api.routes.orders._postback_broadcast_fanout", MagicMock()),
        patch("backend.shared.helpers.utils.mask_account", return_value="ZG####"),
        patch("backend.api.background.kick_performance") as mock_kick,
        patch.object(d, "_record_tick", wraps=d._record_tick) as mock_record_tick,
        patch.dict(_OVERRIDES, {"ac.setting": "new"}, clear=False),
    ):
        d._check_auto_complete()
        pending = list(d._paper._pending_updates)
        if pending:
            await asyncio.gather(*pending)

        # Asserted INSIDE the patch.dict scope — exiting it restores
        # _CACHE to its pre-test state.
        assert "ac.setting" not in _OVERRIDES
        mock_kick.assert_called_once()

    assert d.active is False
    assert row.status == "CANCELLED"
    completed_calls = [
        c for c in mock_record_tick.call_args_list
        if c.kwargs.get("kind") == "completed"
    ]
    assert len(completed_calls) == 1, (
        "_check_auto_complete must record exactly one 'completed' "
        "tick-log entry, not two"
    )


def test_check_auto_complete_guard_blocks_when_positions_remain(sim_driver_clean):
    """Pre-existing guard, unchanged: a non-empty position book must
    block the whole finalize sequence, not just the old _record_tick
    call."""
    d = sim_driver_clean
    d.active = True
    d._positions_rows = [{"tradingsymbol": "NIFTY25JULFUT"}]

    with (
        patch.object(d, "_revert_settings") as mock_revert,
        patch.object(d, "_sd_finalize_stale_open_orders") as mock_finalize_orders,
        patch("backend.api.background.kick_performance") as mock_kick,
    ):
        d._check_auto_complete()

    assert d.active is True, "must not stop while positions remain"
    mock_revert.assert_not_called()
    mock_finalize_orders.assert_not_called()
    mock_kick.assert_not_called()


def test_check_auto_complete_guard_blocks_when_open_sim_orders_remain(sim_driver_clean):
    """Pre-existing guard, unchanged: an open sim order (mid-chase) must
    block the whole finalize sequence even with an empty position book."""
    d = sim_driver_clean
    d.active = True
    d._positions_rows = []

    with (
        patch.object(d._paper, "has_open_orders", return_value=True),
        patch.object(d, "_revert_settings") as mock_revert,
        patch.object(d, "_sd_finalize_stale_open_orders") as mock_finalize_orders,
        patch("backend.api.background.kick_performance") as mock_kick,
    ):
        d._check_auto_complete()

    assert d.active is True, "must not stop while a sim order is still open"
    mock_revert.assert_not_called()
    mock_finalize_orders.assert_not_called()
    mock_kick.assert_not_called()


def test_check_auto_complete_is_noop_when_already_inactive(sim_driver_clean):
    """Pre-existing guard, unchanged: calling this on an already-stopped
    driver must do nothing."""
    d = sim_driver_clean
    d.active = False
    d._positions_rows = []

    with (
        patch.object(d._paper, "has_open_orders", return_value=False),
        patch.object(d, "_revert_settings") as mock_revert,
        patch("backend.api.background.kick_performance") as mock_kick,
    ):
        d._check_auto_complete()

    mock_revert.assert_not_called()
    mock_kick.assert_not_called()


# ---------------------------------------------------------------------------
# Sprint 12 hardening (post-advisor review) — the crash handler must not
# double-finalize when _check_auto_complete already tore this iteration
# down earlier in the SAME pass through the while-loop body, and a
# secondary failure inside the crash-handler's own finalize call must
# never escape _run_loop (nothing awaits this task's result).
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_run_loop_crash_handler_skips_finalize_when_already_inactive(
    sim_driver_clean,
):
    """If self.active is already False when the crash is caught (e.g.
    _check_auto_complete, called synchronously from inside
    _apply_next_tick earlier in this same loop-body pass, already
    finalized this iteration before a later statement crashed), the
    crash handler must NOT finalize a second time."""
    d = sim_driver_clean
    d.active = True
    d.iteration_end_reason = None
    d._recording_active = False
    d._paper._open_orders = []

    async def _fake_run_cycle_once():
        # Simulate _check_auto_complete() having already flipped
        # self.active = False (and finalized) earlier in this exact
        # pass through the while-loop body, before this later statement
        # raises an unrelated error.
        d.active = False
        raise RuntimeError("unrelated crash after auto-complete already ran")

    with (
        patch.object(d, "_sd_check_global_cap", return_value=False),
        patch.object(d, "_sd_check_iteration_cap", AsyncMock(return_value=False)),
        patch.object(d, "_apply_next_tick"),
        patch.object(d, "_run_cycle_once", side_effect=_fake_run_cycle_once),
        patch.object(d, "_finalize_iteration") as mock_finalize,
    ):
        await d._run_loop()

    assert d.active is False
    assert d.iteration_end_reason == "failed"
    assert not mock_finalize.called, (
        "a crash caught while self.active was ALREADY False means "
        "something earlier in this same pass already finalized — "
        "finalizing again would double every side effect"
    )


@pytest.mark.asyncio
async def test_run_loop_crash_handler_finalizes_when_still_active(sim_driver_clean):
    """Sanity companion to the guard test above: the ordinary case
    (self.active still True when the crash is caught) must still
    finalize exactly once — the guard must not accidentally suppress
    the real, intended call."""
    d = sim_driver_clean
    d.active = True
    d.iteration_end_reason = None
    d._recording_active = False
    d._paper._open_orders = []

    with (
        patch.object(d, "_sd_check_global_cap", return_value=False),
        patch.object(d, "_sd_check_iteration_cap", AsyncMock(return_value=False)),
        patch.object(
            d, "_apply_next_tick", side_effect=RuntimeError("tick blew up"),
        ),
        patch.object(d, "_finalize_iteration") as mock_finalize,
    ):
        await d._run_loop()

    mock_finalize.assert_called_once_with(
        "failed", "Loop crashed: tick blew up",
    )


@pytest.mark.asyncio
async def test_run_loop_crash_handler_contains_a_secondary_finalize_failure(
    sim_driver_clean,
):
    """A failure INSIDE the crash-handler's own _finalize_iteration call
    (e.g. a DB error while reverting settings) must never escape
    _run_loop — nothing awaits this task's result, so an escaped
    exception would only ever surface as an orphaned 'exception was
    never retrieved' warning, never a handled error path."""
    d = sim_driver_clean
    d.active = True
    d.iteration_end_reason = None
    d._recording_active = False
    d._paper._open_orders = []

    with (
        patch.object(d, "_sd_check_global_cap", return_value=False),
        patch.object(d, "_sd_check_iteration_cap", AsyncMock(return_value=False)),
        patch.object(
            d, "_apply_next_tick", side_effect=RuntimeError("tick blew up"),
        ),
        patch.object(
            d, "_finalize_iteration",
            side_effect=RuntimeError("finalize itself blew up too"),
        ),
    ):
        # must not raise
        await d._run_loop()

    assert d.active is False
    assert d.iteration_end_reason == "failed"
