"""#56: a chase that stops before placing anything finalises its row instead of leaving it pending."""
from unittest.mock import AsyncMock, patch

import pytest

from backend.api.algo import chase as _c
from backend.api.algo.chase_terminal import _ch_not_started


@pytest.mark.asyncio
async def test_not_started_finalises_the_row_rejected_with_the_reason():
    with patch("backend.api.algo.chase_terminal._emit_chase_terminal", new_callable=AsyncMock) as emit:
        r = await _ch_not_started("A1", "GOLDM", "BUY", 1, 77, _c.ChaseStatus.FAILED, "MCX closed — chase not started")
    emit.assert_awaited_once()
    assert emit.await_args.args[1] == "chase_failed" and emit.await_args.kwargs["algo_order_id"] == 77
    assert r.status == _c.ChaseStatus.FAILED and "closed" in r.detail and r.symbol == "GOLDM"


@pytest.mark.asyncio
async def test_not_started_without_a_row_only_returns_the_result_and_survives_a_write_error():
    with patch("backend.api.algo.chase_terminal._emit_chase_terminal", new_callable=AsyncMock) as emit:
        r = await _ch_not_started("A1", "X", "SELL", 2, None, _c.ChaseStatus.CANCELLED, "non-prod branch")
        emit.assert_not_awaited()
    assert r.status == _c.ChaseStatus.CANCELLED
    with patch("backend.api.algo.chase_terminal._emit_chase_terminal", new_callable=AsyncMock, side_effect=RuntimeError("db")):
        r = await _ch_not_started("A1", "X", "SELL", 2, 5, _c.ChaseStatus.FAILED, "closed")
    assert r.status == _c.ChaseStatus.FAILED


@pytest.mark.asyncio
async def test_chase_order_market_closed_early_return_finalises_the_row():
    with patch("backend.shared.helpers.utils.is_prod_branch", return_value=True), \
         patch("backend.api.algo.agent_engine._symbol_exchange_open", return_value=False), \
         patch("backend.api.algo.agent_engine._prewarm_special_sessions_for_exchange", new_callable=AsyncMock), \
         patch("backend.api.algo.chase_terminal._emit_chase_terminal", new_callable=AsyncMock) as emit:
        r = await _c.chase_order("A1", "GOLDM", "BUY", 1, algo_order_id=9)
    assert r.status == _c.ChaseStatus.FAILED and "chase not started" in r.detail
    assert emit.await_args.kwargs["algo_order_id"] == 9
