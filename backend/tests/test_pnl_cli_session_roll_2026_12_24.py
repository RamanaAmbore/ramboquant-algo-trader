"""GAP-22: the operator CLI P&L syncs refuse to start before the session roll."""
from __future__ import annotations

import inspect
from datetime import datetime
from unittest.mock import AsyncMock, patch

import pytest

from backend.api.background_tasks import pnl_sync_guard as g

pytestmark = pytest.mark.asyncio
NOW = datetime(2026, 12, 24, 6, 0)


async def test_refused_while_waiting_for_the_roll():
    with patch.object(g, "session_roll_gate", AsyncMock(return_value="wait")):
        r = await g.cli_session_roll_refusal(lambda: NOW)
    assert r and "counted twice" in r and "PNL_SYNC_SKIP_SESSION_ROLL_GATE" in r


@pytest.mark.parametrize("verdict", ["go", "fallback"])
async def test_allowed_on_go_and_fallback(verdict):
    with patch.object(g, "session_roll_gate", AsyncMock(return_value=verdict)):
        assert await g.cli_session_roll_refusal(lambda: NOW) is None


async def test_env_override_skips_the_gate(monkeypatch):
    monkeypatch.setenv("PNL_SYNC_SKIP_SESSION_ROLL_GATE", "1")
    gate = AsyncMock(return_value="wait")
    with patch.object(g, "session_roll_gate", gate):
        assert await g.cli_session_roll_refusal(lambda: NOW) is None
    gate.assert_not_awaited()


async def test_real_gate_waits_before_roll_on_a_trading_day():
    with patch("backend.api.helpers.exchange_clock.is_trading_day_today", return_value=True):
        assert await g.session_roll_gate(datetime(2026, 12, 24, 5, 0)) == "wait"
        assert "refusing" in (await g.cli_session_roll_refusal(lambda: datetime(2026, 12, 24, 5, 0)))


async def test_a_weekend_is_refused_without_a_close_reset_but_the_override_runs_it(monkeypatch):
    """2026-12-27: the close reset is the only trigger, so a weekend CLI run has no
    marker and is refused like any pre-reset run; the explicit override still works."""
    with patch("backend.api.background_tasks.session_cycle._pcf_marker_date", AsyncMock(return_value=None)):
        assert "refusing" in (await g.cli_session_roll_refusal(lambda: datetime(2026, 12, 26, 9, 0)))
        monkeypatch.setenv("PNL_SYNC_SKIP_SESSION_ROLL_GATE", "1")
        assert await g.cli_session_roll_refusal(lambda: datetime(2026, 12, 26, 9, 0)) is None


async def test_both_scripts_call_the_gate_after_their_dry_run():
    import scripts.dhan_pnl_sync as d
    import scripts.kite_console_pnl_sync as k
    for mod in (d, k):
        src = inspect.getsource(mod.main)
        assert "cli_session_roll_refusal" in src
        assert src.index("args.dry_run") < src.index("cli_session_roll_refusal")


async def test_dhan_main_returns_75_when_refused():
    import scripts.dhan_pnl_sync as d
    row = type("R", (), {"account": "A"})()
    with patch.object(d, "load_active_dhan_accounts", AsyncMock(return_value=[row])), \
            patch.object(d, "_register_all_active_dhan_masks"), \
            patch.object(d, "_resolve_dhan_pull_range", AsyncMock(return_value=(None, None, None))), \
            patch.object(g, "cli_session_roll_refusal", AsyncMock(return_value="refusing")):
        assert await d.main([]) == 75

