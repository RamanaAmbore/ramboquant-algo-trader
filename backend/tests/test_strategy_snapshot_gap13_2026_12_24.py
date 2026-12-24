"""GAP-13 (#25 Sprint 1): the strategy snapshot is not rewritten after every restart,
never runs on a non-trading day, and never writes a cold 0.0."""
from __future__ import annotations

from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from zoneinfo import ZoneInfo

import pytest

from backend.api.background_tasks import post_market as pm

NOW = datetime(2026, 12, 23, 16, 0, tzinfo=ZoneInfo("Asia/Kolkata"))


def _session(have_ids=()):
    strategies = [SimpleNamespace(id=1, slug="s1", is_active=True),
                  SimpleNamespace(id=2, slug="s2", is_active=True)]
    r_strat = MagicMock()
    r_strat.scalars.return_value.all.return_value = strategies
    r_have = MagicMock()
    r_have.all.return_value = [(i,) for i in have_ids]
    inserts = []

    async def _exec(stmt, *a, **k):
        txt = str(stmt)
        if "INSERT" in txt.upper()[:20]:
            inserts.append(stmt)
            return MagicMock()
        return r_have if "strategy_snapshots" in txt else r_strat
    s = AsyncMock()
    s.__aenter__ = AsyncMock(return_value=s)
    s.__aexit__ = AsyncMock(return_value=False)
    s.execute = _exec
    s.commit = AsyncMock()
    return s, inserts


async def _run(session, *, trading=True, lots=0, mtm=None, state=None):
    state = {} if state is None else state
    pnl_calls = []

    async def _pnl(s, sid):
        pnl_calls.append(sid)
        return {"open_lots_count": lots, "realised_pnl": 1.0}
    with patch.object(pm, "timestamp_indian", return_value=NOW), \
         patch.object(pm, "is_trading_day_today", return_value=trading), \
         patch("backend.api.database.async_session", return_value=session), \
         patch.object(pm, "_strategy_snapshot_notional_by_id", AsyncMock(return_value={})), \
         patch.object(pm, "_strategy_snapshot_algo_pnl_fallback_by_id", AsyncMock(return_value={})), \
         patch("backend.api.algo.lot_ledger.compute_strategy_pnl", _pnl), \
         patch("backend.api.algo.lot_ledger.compute_unrealised_marked_to_ltp",
               AsyncMock(return_value=mtm)):
        await pm._run_strategy_snapshot_once(state)
    return state, pnl_calls


@pytest.mark.asyncio
async def test_non_trading_day_writes_nothing_and_does_not_latch():
    s, ins = _session()
    state, pnl_calls = await _run(s, trading=False)
    assert ins == [] and pnl_calls == [] and "strategy_done" not in state


@pytest.mark.asyncio
async def test_restart_does_not_rewrite_strategies_that_already_have_a_row():
    s, ins = _session(have_ids=(1,))
    _, pnl_calls = await _run(s)
    assert pnl_calls == [2]
    assert len(ins) == 1


@pytest.mark.asyncio
async def test_cold_ltp_with_open_lots_is_skipped_not_written_as_zero():
    s, ins = _session()
    state, _ = await _run(s, lots=3, mtm=None)
    assert ins == []
    assert "strategy_done" not in state  # retried on the next poll


@pytest.mark.asyncio
async def test_warm_ltp_with_open_lots_is_written():
    s, ins = _session()
    state, _ = await _run(s, lots=3, mtm=12.5)
    assert len(ins) == 2 and state["strategy_done"] == NOW.date()
