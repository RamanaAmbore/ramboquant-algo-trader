"""GAP-33 (#25): the 05:35 market-status marker is written only after a
successful send, a raise retries (bounded), a deliberate pause is final."""
from __future__ import annotations

from datetime import datetime
from unittest.mock import AsyncMock, patch
from zoneinfo import ZoneInfo

import pytest

from backend.api.helpers import post_market_markers as pmm

IST = ZoneInfo("Asia/Kolkata")
NOW = datetime(2026, 12, 24, 5, 40, tzinfo=IST)


async def _tick(*, send, active=True, done_ref=None):
    from backend.api.background import _ds_tick_market_status_report
    mark = AsyncMock()
    ref = done_ref if done_ref is not None else [None]
    with patch("backend.api.background._market_status_agent_is_active", AsyncMock(return_value=active)), \
         patch("backend.api.background._msr_marker_date", AsyncMock(return_value=None)), \
         patch("backend.api.background._msr_mark_done", mark), \
         patch("backend.shared.helpers.utils.is_engine_idle", return_value=False), \
         patch("backend.api.algo.actions_live._action_live_send_market_status", send):
        await _ds_tick_market_status_report(NOW, NOW.date(), ref)
    return mark, ref


@pytest.fixture(autouse=True)
def _clear():
    pmm._retries.clear()


@pytest.mark.asyncio
async def test_success_writes_marker_after_send():
    order = []
    send = AsyncMock(side_effect=lambda *a: order.append("send"))
    from backend.api.background import _ds_tick_market_status_report
    mark = AsyncMock(side_effect=lambda *a: order.append("mark"))
    with patch("backend.api.background._market_status_agent_is_active", AsyncMock(return_value=True)), \
         patch("backend.api.background._msr_marker_date", AsyncMock(return_value=None)), \
         patch("backend.api.background._msr_mark_done", mark), \
         patch("backend.shared.helpers.utils.is_engine_idle", return_value=False), \
         patch("backend.api.algo.actions_live._action_live_send_market_status", send):
        await _ds_tick_market_status_report(NOW, NOW.date(), [None])
    assert order == ["send", "mark"]


@pytest.mark.asyncio
async def test_failed_send_leaves_marker_unwritten_and_retries():
    mark, ref = await _tick(send=AsyncMock(side_effect=RuntimeError("boom")))
    mark.assert_not_awaited()
    assert ref[0] is None  # next tick may retry


@pytest.mark.asyncio
async def test_retry_budget_is_bounded():
    ref = [None]
    for _ in range(5):
        await _tick(send=AsyncMock(side_effect=RuntimeError("boom")), done_ref=ref)
        if ref[0] is not None:
            break
    assert ref[0] == NOW.date()


@pytest.mark.asyncio
async def test_paused_agent_marks_done_without_sending():
    send = AsyncMock()
    mark, ref = await _tick(send=send, active=False)
    send.assert_not_awaited()
    mark.assert_awaited_once()
    assert ref[0] == NOW.date()
