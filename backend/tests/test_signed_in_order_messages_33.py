"""#33: the signed-in ticket messages carry the real account; stored and MCP copies stay masked."""
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from litestar.exceptions import HTTPException

from backend.shared.helpers.utils import mask_account, mask_confirmation_text

ACCT = "ZG0790"
BREAKER = f"Circuit breaker: 3+ rejections in the last hour for X BUY 50 on {ACCT}. "
PLACED = f'{{"detail":"Live broker order #250915 placed at {ACCT}."}}'


@pytest.mark.parametrize("text", [BREAKER, PLACED])
def test_audit_copy_is_masked(text):
    out = mask_confirmation_text(text)
    assert ACCT not in out and mask_account(ACCT) in out


async def _mcp_place(result=None, error=None):
    from backend.api.routes import lab
    from backend.api.routes.lab_schemas import PlaceOrderRequest

    handler = SimpleNamespace(fn=AsyncMock(return_value=result, side_effect=error))
    audit = AsyncMock()
    data = PlaceOrderRequest(account=ACCT, tradingsymbol="NIFTY26OCTFUT", side="BUY",
                             quantity=1, confirm_token="t")
    ctrl = MagicMock()
    ctrl.ticket_order = handler
    with patch.object(lab, "_consume_token", return_value=None), \
         patch.object(lab, "_res_mcp_audit", audit), \
         patch.object(lab, "_res_place_telegram_ping"), \
         patch("backend.api.routes.orders.OrdersController", MagicMock(return_value=ctrl,
                                                                      ticket_order=handler)):
        out = await lab.McpController.place_order.fn(MagicMock(), data, MagicMock())
    return out, audit


@pytest.mark.asyncio
async def test_mcp_response_is_masked():
    res = SimpleNamespace(order_id="1", mode="live", status="OPEN",
                          detail=f"Live broker order #1 placed at {ACCT}.")
    out, _ = await _mcp_place(result=res)
    assert ACCT not in out.detail and mask_account(ACCT) in out.detail


@pytest.mark.asyncio
async def test_mcp_refusal_and_its_audit_row_are_masked():
    audit = AsyncMock()
    with pytest.raises(HTTPException) as e, patch("backend.api.routes.lab._res_mcp_audit", audit):
        await _mcp_place(error=HTTPException(status_code=423, detail=BREAKER))
    assert ACCT not in e.value.detail
