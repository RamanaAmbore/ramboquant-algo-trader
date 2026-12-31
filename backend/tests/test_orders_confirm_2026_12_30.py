"""Fat-finger confirmation: repeat orders and wide spreads are refused until
confirmed, on the ticket, basket and held-release routes."""
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from litestar.exceptions import HTTPException

from backend.api.routes import orders_confirm as oc
from backend.api.routes import orders_place as op

CE = "GOLDM26MAR60000CE"


def _order(status="OPEN", qty=10, account="ZG0000", symbol=CE, side="BUY"):
    return SimpleNamespace(status=status, quantity=qty, account=account,
                           symbol=symbol, transaction_type=side)


def _patched(rows=(), spread=None):
    return (patch.object(oc, "_previous_order", AsyncMock(return_value=rows[0] if rows else None)),
            patch.object(oc, "spread_warning", AsyncMock(return_value=spread)))


async def _ask(rows=(), spread=None, intent="open", symbol=CE, **flags):
    a, b = _patched(rows, spread)
    with a, b:
        try:
            await oc.require_confirmation(
                [("ZG0000", symbol, "MCX", "BUY", intent)],
                **{"confirm_repeat": False, "confirm_spread": False, **flags})
        except HTTPException as e:
            assert e.status_code == 409
            return e.extra
    return None


@pytest.mark.asyncio
async def test_nothing_to_confirm():
    assert await _ask() is None


@pytest.mark.asyncio
async def test_one_refusal_lists_both_with_quantity_and_real_account():
    extra = await _ask([_order("FILLED", 20)], spread="Spread: too wide.")
    assert extra["needs_confirmation"] == ["repeat", "spread"]
    assert "placed just before (qty 20)" in extra["lines"][0]
    assert "account ZG0000" in extra["lines"][0]   # #33: signed-in user sees the real id


@pytest.mark.asyncio
@pytest.mark.parametrize("previous", [
    _order(account="ZG9999"), _order(symbol="GOLDM26MARFUT"), _order(side="SELL"),
    _order("REJECTED"), _order("CANCELLED"), _order("UNFILLED"),
])
async def test_a_different_or_dead_previous_order_is_not_a_repeat(previous):
    assert await _ask([previous]) is None


@pytest.mark.asyncio
async def test_each_flag_clears_only_its_own_warning():
    assert (await _ask([_order()], "Spread: x", confirm_repeat=True))["needs_confirmation"] == ["spread"]
    assert (await _ask([_order()], "Spread: x", confirm_spread=True))["needs_confirmation"] == ["repeat"]
    assert await _ask([_order()], "Spread: x", confirm_repeat=True, confirm_spread=True) is None


@pytest.mark.asyncio
async def test_spread_applies_to_opening_options_only():
    assert await _ask(spread="Spread: x", intent="close") is None
    assert await _ask(spread="Spread: x", symbol="GOLDM26MARFUT") is None


@pytest.mark.asyncio
@pytest.mark.real_order_confirm
async def test_unreadable_orders_and_quote_ask_rather_than_pass():
    with patch.object(oc, "_previous_order", AsyncMock(side_effect=RuntimeError("db"))):
        assert "could not be checked" in await oc.repeat_warning("ZG0000", CE, "BUY")
    broken = SimpleNamespace(quote=lambda keys: (_ for _ in ()).throw(RuntimeError("x")))
    with patch("backend.brokers.registry.get_market_data_broker", lambda: broken):
        assert "quote fetch failed" in await oc.spread_warning(CE, "MCX")


@pytest.mark.asyncio
async def test_ticket_places_nothing_until_confirmed():
    data = SimpleNamespace(
        intent="open", mode="live", exchange="MCX", product="NRML", account="ZG0000",
        tradingsymbol=CE, side="BUY", quantity=1, order_type="LIMIT", price=1.0, strategy_id=None)
    a, b = _patched([_order()])
    with a, b, patch.object(op, "_ticket_reject_non_live_on_prod"), \
         patch.object(op, "_ticket_validate_input", AsyncMock(return_value=("BUY", CE, 10, 10))), \
         patch.object(op, "_ticket_validate_account", return_value="ZG0000"), \
         patch.object(op, "_validate_trader_account_scope", AsyncMock()), \
         patch.object(op, "refuse_stale_close", AsyncMock()), \
         patch.object(op, "_ticket_enforce_lot_and_fat_finger", AsyncMock()), \
         patch("backend.brokers.registry.get_broker") as broker, \
         patch("backend.api.routes.orders_helpers.log_order_request"):
        with pytest.raises(HTTPException) as e:
            await op.ticket_order_handler(data, object())
    assert e.value.extra["needs_confirmation"] == ["repeat"]
    broker.assert_not_called()


@pytest.mark.asyncio
async def test_basket_is_checked_leg_by_leg_and_paper_is_not():
    leg = SimpleNamespace(tradingsymbol=CE, exchange="MCX", transaction_type="BUY", intent="open")
    data = SimpleNamespace(groups=[SimpleNamespace(account="ZG0000", legs=[leg, leg])])
    a, b = _patched([_order()])
    with a, b:
        await oc.confirm_basket(data, "paper")
        with pytest.raises(HTTPException) as e:
            await oc.confirm_basket(data, "live")
    assert len(e.value.extra["lines"]) == 2


@pytest.mark.asyncio
@pytest.mark.real_order_confirm
async def test_the_earlier_orders_query_is_a_valid_statement():
    from sqlalchemy.dialects import postgresql
    seen = []

    class _Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def execute(self, stmt):
            seen.append(str(stmt.compile(dialect=postgresql.dialect(),
                                         compile_kwargs={"render_postcompile": True})))
            return SimpleNamespace(scalars=lambda: SimpleNamespace(first=lambda: None))

    with patch("backend.api.database.async_session", _Session), \
         patch("backend.api.algo.agent_engine.get_agent_id_by_slug", AsyncMock(return_value=7)):
        assert await oc.repeat_warning("ZG0000", CE, "BUY") is None
    for column in ("mode", "engine", "status", "created_at", "agent_id"):
        assert f"algo_orders.{column}" in seen[0]
    where, order = seen[0].split("WHERE")[1].split("ORDER BY")
    assert "algo_orders.symbol" not in where and "algo_orders.id DESC" in order


@pytest.mark.asyncio
@pytest.mark.real_order_confirm
async def test_the_callers_spread_tolerance_is_used():
    quote = {"depth": {"buy": [{"price": 99.0}], "sell": [{"price": 100.0}]}, "last_price": 100.0}
    broker = SimpleNamespace(quote=lambda keys: {keys[0]: quote})
    with patch("backend.brokers.registry.get_market_data_broker", lambda: broker):
        assert await oc.spread_warning(CE, "MCX", 2.0) is None
        assert "exceeds" in await oc.spread_warning(CE, "MCX", 0.5)


def test_audit_summary_of_a_refused_confirmation_is_masked():
    """#33: the response carries the real id, the stored audit row does not."""
    import json

    from backend.api import audit
    body = json.dumps({"status_code": 409, "detail": "Confirm before placing. Repeat order: "
                       "BUY X, account ZG0000 is the same", "extra": {"needs_confirmation": ["repeat"]}})
    summary = audit._audit_parse_summary(body.encode())
    assert "ZG0000" not in summary and "Repeat order" in summary


def test_audit_summary_of_a_body_cut_at_the_cap_is_masked():
    """A long basket refusal is cut at 2 KB, so it no longer parses as JSON."""
    import json

    from backend.api import audit
    line = "Repeat order: BUY X, account ZG0000 is the same. "
    body = json.dumps({"status_code": 409, "detail": "Confirm before placing. " + line * 60,
                       "extra": {"needs_confirmation": ["repeat"]}}).encode()[:2048]
    summary = audit._audit_parse_summary(body)
    assert "Repeat order" in summary and "ZG0000" not in summary
