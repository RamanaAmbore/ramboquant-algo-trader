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


async def test_non_trading_day_is_allowed():
    with patch("backend.api.helpers.exchange_clock.is_trading_day_today", return_value=False):
        assert await g.cli_session_roll_refusal(lambda: datetime(2026, 12, 26, 5, 0)) is None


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


async def test_broker_refresh_is_not_due_on_a_non_trading_day():
    """Operator rule 2026-12-27: Dhan (and a future Groww) refresh with the close
    reset of a market-open day, like Kite's plan; weekends and holidays are out."""
    with patch("backend.api.helpers.exchange_clock.is_trading_day_today", return_value=False):
        assert g.broker_refresh_due(datetime(2026, 12, 27).date()) is False
    with patch("backend.api.helpers.exchange_clock.is_trading_day_today", return_value=True):
        assert g.broker_refresh_due(datetime(2026, 12, 28).date()) is True


@pytest.mark.parametrize("trading,dhan_steps", [(False, 0), (True, 2)])
async def test_the_cycle_launches_the_dhan_steps_only_on_a_market_open_day(trading, dhan_steps):
    from backend.api import background as bg
    launched = []

    async def step(label, argv, *, root, timeout_s=None):
        launched.append(label)
        return True

    with patch.object(bg, "_run_pnl_sync_step", step), \
         patch("backend.api.helpers.exchange_clock.is_trading_day_today", return_value=trading), \
         patch("backend.api.algo.entry_baseline_reconcile.run_entry_baseline_reconciliation", AsyncMock()), \
         patch.object(bg, "_check_tradebook_month_coverage_gap", AsyncMock()), \
         patch.object(bg, "_pnl_sync_finish", AsyncMock()) as fin:
        await bg._daily_pnl_sync_cycle()
    assert sum("dhan" in x for x in launched) == dhan_steps
    assert sum(x.startswith("kite") for x in launched) == 1      # Kite plans its own "nothing to do"
    fin.assert_awaited_once()
