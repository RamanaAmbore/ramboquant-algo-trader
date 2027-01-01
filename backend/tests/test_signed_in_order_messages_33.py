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


@pytest.fixture
def _registered():
    from backend.shared.helpers import utils
    saved = dict(utils._REGISTRY)
    utils.register_accounts([ACCT])
    yield
    utils._REGISTRY.clear()
    utils._REGISTRY.update(saved)


@pytest.mark.asyncio
async def test_ticket_preflight_503_shows_the_real_account(_registered):
    from backend.api.routes import orders_place
    data = SimpleNamespace(exchange="NFO", order_type="LIMIT", product="NRML", variety="regular",
                           intent=None, price=1.0, trigger_price=0)
    boom = RuntimeError(f"conn_service unreachable for {ACCT}.positions")
    with patch("backend.api.algo.actions.run_preflight", AsyncMock(side_effect=boom)), \
         pytest.raises(HTTPException) as e:
        await orders_place._ticket_run_preflight(data, ACCT, "NIFTY26OCTFUT", "BUY", 50)
    assert e.value.status_code == 503 and ACCT in e.value.detail


@pytest.mark.parametrize("path,status,detail", [
    ("/api/orders/ticket", 400, f"{ACCT}.place_order failed: NIFTY50 RMS blocked (diag)"),
    ("/api/orders/ticket", 503, f"Preflight check failed: unreachable for {ACCT}.positions"),
    ("/api/orders/250915000111222", 400, f"{ACCT}.cancel_order failed: gone"),
])
def test_stored_order_error_is_masked(_registered, path, status, detail):
    from backend.api import audit
    out = audit._stored_summary(path, status, detail)
    assert ACCT not in out and mask_account(ACCT) in out
    assert ("NIFTY50" in out) == ("NIFTY50" in detail)


def test_other_summaries_are_left_alone(_registered):
    from backend.api import audit
    assert audit._stored_summary("/api/orders/ticket", 200, ACCT) == ACCT
    assert audit._stored_summary("/api/users/x", 400, ACCT) == ACCT
    assert audit._stored_summary("/api/orders/ticket", 400, None) is None
    blocked = {"blocked": [{"reason": f"Account {ACCT}"}]}
    assert ACCT not in audit._stored_summary("/api/orders/ticket", 422, blocked)


def test_basket_leg_errors_inside_a_2xx_are_stored_masked(_registered):
    from backend.api import audit
    body = f'{{"groups":[{{"account":"{ACCT}","results":[{{"error":"{ACCT}.place_order failed"}}]}}]}}'
    out = audit._stored_summary("/api/orders/basket", 201, body)
    assert ACCT not in out and mask_account(ACCT) in out



def _blocked_pf():
    text = f"Account {mask_account(ACCT)} not loaded in broker connections"
    return {"ok": False, "blocked": [{"code": "ACCOUNT_UNKNOWN", "reason": text,
                                      "fix": "f", "data": {"broker_error": text}}]}


@pytest.mark.parametrize("masked_caller", [True, False])
def test_blocker_texts_are_real_only_for_a_signed_in_caller(_registered, masked_caller):
    from backend.api.routes.orders_leg_checks import signed_in
    pf = _blocked_pf()
    with patch("backend.api.auth_guard.should_mask_accounts", return_value=masked_caller):
        out = signed_in({"blocked": pf["blocked"]}, ACCT, MagicMock())
    assert (ACCT in str(out)) is not masked_caller
    assert ACCT not in str(pf)              # the source stays masked for logs


@pytest.mark.asyncio
async def test_ticket_422_carries_the_real_account_and_the_audit_copy_does_not(_registered):
    from backend.api import audit
    from backend.api.routes import orders_place
    data = SimpleNamespace(order_type="LIMIT", intent=None)
    with patch.object(orders_place, "_opp_live_check_mode_gates", AsyncMock()), \
         patch.object(orders_place, "_ticket_run_preflight", AsyncMock(return_value=_blocked_pf())), \
         patch.object(orders_place, "_ticket_record_preflight_block", AsyncMock()), \
         patch("backend.api.routes.orders_leg_checks.note_rejection"), \
         patch("backend.api.auth_guard.should_mask_accounts", return_value=False), \
         pytest.raises(HTTPException) as e:
        await orders_place._ticket_place_live(data, MagicMock(), ACCT, "NIFTY26OCTFUT",
                                              "BUY", 50, 50)
    assert e.value.status_code == 422 and ACCT in e.value.detail["blocked"][0]["reason"]
    assert ACCT not in audit._stored_summary("/api/orders/ticket", 422, e.value.detail)


@pytest.mark.asyncio
async def test_basket_blocker_text_is_real_for_a_signed_in_caller(_registered):
    from backend.tests.test_order_path_gaps_192 import _World, _cap_leg, _env
    world = _World(_env(preflight=_blocked_pf(), strategy_cap=lambda *a: (10**9, 0.0)))
    with patch("backend.tests.test_order_path_gaps_192.ACCT", ACCT), \
         patch("backend.api.auth_guard.should_mask_accounts", return_value=False):
        out = await world.basket([_cap_leg()])
    assert ACCT in out[0].error


@pytest.mark.asyncio
async def test_mcp_masks_a_structured_preflight_refusal(_registered):
    err = HTTPException(status_code=422, detail={"blocked": [{"reason": f"Account {ACCT}"}]})
    with pytest.raises(HTTPException) as e, patch("backend.api.routes.lab._res_mcp_audit", AsyncMock()):
        await _mcp_place(error=err)
    assert ACCT not in str(e.value.detail)


@pytest.mark.asyncio
async def test_preflight_preview_gives_the_signed_in_caller_the_real_account(_registered):
    from backend.api.routes import orders
    result = {"ok": False, "blocked": [{"reason": f"Account {mask_account(ACCT)} not loaded"}]}
    request = MagicMock()
    request.state = SimpleNamespace(is_demo=False)
    request.json = AsyncMock(return_value={
        "account": ACCT, "exchange": "NFO", "tradingsymbol": "NIFTY26OCTFUT", "quantity": 75, "side": "BUY"})
    with patch("backend.api.algo.actions.run_preflight", AsyncMock(return_value=result)), \
         patch("backend.api.auth_guard.should_mask_accounts", return_value=False):
        out = await orders.OrdersController.preflight_order.fn(None, request)
    assert ACCT in out["blocked"][0]["reason"]
