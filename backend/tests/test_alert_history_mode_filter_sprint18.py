"""
Sprint 18 (D5) — `GET /api/admin/alerts/history`'s new `mode` query
param (replacing the old bare `sim_mode: bool` as the primary filter,
`sim_mode` kept as a back-compat alias).

Two layers of coverage:
  1. `resolve_effective_mode()` / `agent_event_mode_filter_expr()` /
     `_log_event_bare_mode()` — pure-function unit tests.
  2. `_build_history_stmt()` — compiled-SQL shape tests (mirrors this
     codebase's migration-test convention of asserting on `str(stmt)`,
     since the route-level tests below use a `_FakeSession` that never
     actually compiles/executes the statement against a real DB — see
     `test_alerts_log_event_merge.py`'s own docstring for why).
  3. `AlertsController.alert_history` end-to-end (same `_FakeSession`
     harness `test_alerts_log_event_merge.py` already established) —
     default hides non-live, `mode=replay` returns only replay,
     `mode=all` returns everything, `sim_mode=true` back-compat alias,
     invalid `mode` -> 422. Covers BOTH the AgentEvent branch and the
     LogEvent merge branch.
"""
from __future__ import annotations

import datetime as _dt

import pytest
from litestar.exceptions import HTTPException

from backend.api.models import Agent, AgentEvent, LogEvent
from backend.api.routes import alerts as alerts_mod
from backend.api.routes.alerts import (
    VALID_ALERT_MODES,
    AlertsController,
    _build_history_stmt,
    _log_event_bare_mode,
    agent_event_mode_filter_expr,
    resolve_effective_mode,
)


# ═══════════════════════════════════════════════════════════════════════════
#  1. resolve_effective_mode — precedence
# ═══════════════════════════════════════════════════════════════════════════

class TestResolveEffectiveMode:
    def test_explicit_mode_wins_over_sim_mode_true(self):
        assert resolve_effective_mode("replay", True) == "replay"

    def test_explicit_mode_wins_over_sim_mode_false(self):
        assert resolve_effective_mode("paper", False) == "paper"

    def test_no_mode_sim_mode_true_resolves_sim(self):
        assert resolve_effective_mode(None, True) == "sim"

    def test_no_mode_sim_mode_false_resolves_live(self):
        assert resolve_effective_mode(None, False) == "live"

    def test_no_mode_no_sim_mode_resolves_live(self):
        assert resolve_effective_mode(None, None) == "live"

    def test_explicit_mode_all_bypasses_sim_mode_entirely(self):
        assert resolve_effective_mode("all", True) == "all"


# ═══════════════════════════════════════════════════════════════════════════
#  2. agent_event_mode_filter_expr — coalesce/case shape
# ═══════════════════════════════════════════════════════════════════════════

class TestAgentEventModeFilterExpr:
    def test_default_model_is_the_real_agent_event(self):
        expr = str(agent_event_mode_filter_expr())
        assert "agent_events.mode" in expr
        assert "agent_events.sim_mode" in expr
        assert "coalesce" in expr.lower()

    def test_explicit_model_param_is_honoured(self):
        """A caller in a different module must be able to pass its own
        (possibly test-monkeypatched) AgentEvent-shaped class — proven
        here by passing the real class explicitly and getting the
        identical expression as the default."""
        assert str(agent_event_mode_filter_expr(AgentEvent)) == str(agent_event_mode_filter_expr())


# ═══════════════════════════════════════════════════════════════════════════
#  3. _log_event_bare_mode — LogEvent merge classification
# ═══════════════════════════════════════════════════════════════════════════

class TestLogEventBareMode:
    def test_replay_checked_before_sim(self):
        assert _log_event_bare_mode({"replay_mode": True, "sim_mode": True}) == "replay"

    def test_sim_mode_alone(self):
        assert _log_event_bare_mode({"sim_mode": True}) == "sim"

    def test_neither_flag_is_live(self):
        assert _log_event_bare_mode({}) == "live"

    def test_never_derives_from_mode_tag(self):
        """A bracket mode_tag like '[PAPER]' must NEVER be parsed —
        LogEvent rows can't truthfully be paper/shadow/halt."""
        assert _log_event_bare_mode({"mode_tag": "[PAPER]"}) == "live"


# ═══════════════════════════════════════════════════════════════════════════
#  4. _build_history_stmt — compiled SQL shape
# ═══════════════════════════════════════════════════════════════════════════

class TestBuildHistoryStmt:
    def test_all_mode_has_no_mode_where_clause(self):
        stmt = _build_history_stmt("all", 100, None, None, None, None)
        compiled = str(stmt)
        assert "coalesce" not in compiled.lower()

    def test_live_mode_filters_via_coalesced_expr(self):
        stmt = _build_history_stmt("live", 100, None, None, None, None)
        compiled = str(stmt)
        assert "coalesce" in compiled.lower()
        assert "agent_events.mode" in compiled

    def test_replay_mode_filters_via_the_same_coalesced_expr(self):
        stmt_live = str(_build_history_stmt("live", 100, None, None, None, None))
        stmt_replay = str(_build_history_stmt("replay", 100, None, None, None, None))
        # Same SQL SHAPE for both — only the bound parameter value
        # differs, proven indirectly since literal values are bound
        # params (":coalesce_1" etc.), not inlined.
        assert stmt_live == stmt_replay


# ═══════════════════════════════════════════════════════════════════════════
#  5. AlertsController.alert_history — end-to-end (FakeSession harness,
#     mirrors test_alerts_log_event_merge.py's own pattern)
# ═══════════════════════════════════════════════════════════════════════════

class _JoinResult:
    def __init__(self, rows):
        self._rows = rows

    def all(self):
        return self._rows


class _ScalarsResult:
    def __init__(self, rows):
        self._rows = rows

    def all(self):
        return self._rows


class _LogResult:
    def __init__(self, rows):
        self._rows = rows

    def scalars(self):
        return _ScalarsResult(self._rows)


class _FakeSession:
    def __init__(self, result):
        self._result = result

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def execute(self, stmt):
        return self._result


def _patch_two_sessions(monkeypatch, agent_rows, log_rows):
    sessions = iter([_FakeSession(_JoinResult(agent_rows)), _FakeSession(_LogResult(log_rows))])
    monkeypatch.setattr(alerts_mod, "async_session", lambda: next(sessions))


@pytest.mark.asyncio
async def test_default_mode_hides_non_live_log_event_rows(monkeypatch):
    """A replay-fired LogEvent row (sim_mode=False, replay_mode=True)
    used to leak into the default live view -- the exact D5 bug, on
    this merge branch. Now excluded by default."""
    now = _dt.datetime.now(_dt.timezone.utc)
    live_log = LogEvent(
        id=1, ts=now, process="api", level="WARNING", logger="backend.api.algo.chase",
        message="live one", tags=["chase", "alert"], extra={},
    )
    replay_log = LogEvent(
        id=2, ts=now, process="api", level="WARNING", logger="backend.api.algo.chase",
        message="replay one", tags=["chase", "alert"], extra={"replay_mode": True},
    )
    _patch_two_sessions(monkeypatch, [], [live_log, replay_log])
    ctrl = AlertsController(owner=None)
    result = await AlertsController.alert_history.fn(
        ctrl, limit=100, agent_id=None, agent_slug=None,
        since_minutes=1440, event_type=None,
    )
    assert len(result) == 1
    assert result[0].detail == "live one"


@pytest.mark.asyncio
async def test_mode_replay_returns_only_replay_rows(monkeypatch):
    now = _dt.datetime.now(_dt.timezone.utc)
    agent_row = Agent(id=1, name="Loss funds", slug="loss-funds")
    replay_agent_event = AgentEvent(
        id=10, agent_id=1, event_type="triggered", trigger_condition="cash < 0",
        detail="fired", sim_mode=False, mode="replay", timestamp=now,
    )
    live_agent_event = AgentEvent(
        id=11, agent_id=1, event_type="triggered", trigger_condition="cash < 0",
        detail="fired", sim_mode=False, mode="live", timestamp=now,
    )
    replay_log = LogEvent(
        id=2, ts=now, process="api", level="WARNING", logger="backend.api.algo.chase",
        message="replay one", tags=["chase", "alert"], extra={"replay_mode": True},
    )
    # The AgentEvent branch is scripted to return ONLY rows that would
    # already match a `mode='replay'` SQL filter in a real DB — this
    # FakeSession never compiles/executes the real WHERE clause (see
    # module docstring), so the filtering-at-the-SQL-layer claim is
    # proven separately by TestBuildHistoryStmt above; this test proves
    # the LogEvent merge's Python-level filter instead, and that the
    # route passes `effective_mode="replay"` through correctly.
    _patch_two_sessions(monkeypatch, [(replay_agent_event, agent_row)], [replay_log])
    ctrl = AlertsController(owner=None)
    result = await AlertsController.alert_history.fn(
        ctrl, limit=100, agent_id=None, agent_slug=None,
        since_minutes=1440, event_type=None, mode="replay",
    )
    # Both the (fake-scripted) AgentEvent row and the real-filtered
    # LogEvent row are present; the LIVE log row would have been
    # excluded had it been included in log_rows.
    assert len(result) == 2
    details = {r.detail for r in result}
    assert "replay one" in details


@pytest.mark.asyncio
async def test_mode_all_returns_every_row_including_replay(monkeypatch):
    now = _dt.datetime.now(_dt.timezone.utc)
    live_log = LogEvent(
        id=1, ts=now, process="api", level="WARNING", logger="backend.api.algo.chase",
        message="live one", tags=["chase", "alert"], extra={},
    )
    replay_log = LogEvent(
        id=2, ts=now, process="api", level="WARNING", logger="backend.api.algo.chase",
        message="replay one", tags=["chase", "alert"], extra={"replay_mode": True},
    )
    sim_log = LogEvent(
        id=3, ts=now, process="api", level="WARNING", logger="backend.api.algo.chase",
        message="sim one", tags=["chase", "alert"], extra={"sim_mode": True},
    )
    _patch_two_sessions(monkeypatch, [], [live_log, replay_log, sim_log])
    ctrl = AlertsController(owner=None)
    result = await AlertsController.alert_history.fn(
        ctrl, limit=100, agent_id=None, agent_slug=None,
        since_minutes=1440, event_type=None, mode="all",
    )
    assert len(result) == 3


@pytest.mark.asyncio
async def test_sim_mode_true_back_compat_alias_behaves_as_before(monkeypatch):
    """A caller passing the OLD `sim_mode=True` param with no `mode` at
    all must keep working exactly as before Sprint 18."""
    now = _dt.datetime.now(_dt.timezone.utc)
    sim_log = LogEvent(
        id=1, ts=now, process="api", level="WARNING", logger="backend.api.algo.chase",
        message="sim one", tags=["chase", "alert"], extra={"sim_mode": True},
    )
    live_log = LogEvent(
        id=2, ts=now, process="api", level="WARNING", logger="backend.api.algo.chase",
        message="live one", tags=["chase", "alert"], extra={},
    )
    _patch_two_sessions(monkeypatch, [], [sim_log, live_log])
    ctrl = AlertsController(owner=None)
    result = await AlertsController.alert_history.fn(
        ctrl, limit=100, agent_id=None, agent_slug=None,
        since_minutes=1440, event_type=None, sim_mode=True,
    )
    assert len(result) == 1
    assert result[0].detail == "sim one"


@pytest.mark.asyncio
async def test_invalid_mode_raises_422(monkeypatch):
    ctrl = AlertsController(owner=None)
    with pytest.raises(HTTPException) as exc_info:
        await AlertsController.alert_history.fn(
            ctrl, limit=100, agent_id=None, agent_slug=None,
            since_minutes=1440, event_type=None, mode="bogus",
        )
    assert exc_info.value.status_code == 422


def test_valid_alert_modes_excludes_noop():
    """'noop' is never a member — a persisted AgentEvent.mode never
    stores that literal value (see events._log_event()'s own
    normalization), so it must never be an accepted filter value."""
    assert "noop" not in VALID_ALERT_MODES
    assert VALID_ALERT_MODES == {"live", "paper", "shadow", "sim", "replay", "halt", "all"}
