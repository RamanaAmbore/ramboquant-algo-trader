"""GAP-15: releasing a HELD order is refused while its exchange is closed."""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.api.algo import order_release as m
from backend.api.algo.order_release_gate import closed_exchange_reason

pytestmark = pytest.mark.asyncio

_P = "backend.api.algo.agent_engine"


async def test_closed_exchange_returns_a_reason():
    with patch(f"{_P}._prewarm_special_sessions_for_exchange", new=AsyncMock()), \
            patch(f"{_P}._build_now_ctx", return_value={}), \
            patch(f"{_P}._symbol_exchange_open", return_value=False):
        r = await closed_exchange_reason("MCX")
    assert r and "MCX is closed" in r and "HELD" in r


async def test_open_exchange_returns_none():
    with patch(f"{_P}._prewarm_special_sessions_for_exchange", new=AsyncMock()), \
            patch(f"{_P}._build_now_ctx", return_value={}), \
            patch(f"{_P}._symbol_exchange_open", return_value=True):
        assert await closed_exchange_reason("NFO") is None


async def test_internal_error_fails_open():
    with patch(f"{_P}._prewarm_special_sessions_for_exchange", new=AsyncMock(side_effect=RuntimeError("x"))):
        assert await closed_exchange_reason("NFO") is None


async def test_release_refused_when_closed_and_row_untouched():
    row = SimpleNamespace(id=7, status="HELD", exchange="NFO", symbol="X", account="A",
                          hold_json=None, quantity=1)
    res = MagicMock()
    res.scalar_one_or_none.return_value = row
    sess = MagicMock()
    sess.execute = AsyncMock(return_value=res)
    sess.commit = AsyncMock()
    sess.__aenter__ = AsyncMock(return_value=sess)
    sess.__aexit__ = AsyncMock(return_value=False)
    with patch("backend.api.database.async_session", return_value=sess), \
            patch("backend.shared.helpers.utils.is_prod_branch", return_value=False), \
            patch.object(m, "closed_exchange_reason", new=AsyncMock(return_value="NFO is closed; the order stays HELD until it opens")):
        out = await m.release_held_order(7, actor="operator")
    assert out["ok"] is False and out["status"] == "HELD" and "closed" in out["reason"]
    assert row.status == "HELD"
    sess.commit.assert_not_awaited()
