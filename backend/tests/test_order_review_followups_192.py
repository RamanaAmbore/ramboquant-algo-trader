"""#192 review follow-ups: basket strategy cap on close and failed legs, modify
of a partly filled chased order, strategy cap on modify, persisted kill intent
on a manual cancel, close raised on modify with no position row."""
from contextlib import ExitStack
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pandas as pd
import pytest
from litestar.exceptions import HTTPException

from backend.api.algo import chase
from backend.api.routes import orders, orders_leg_checks as lc, orders_place as op
from backend.tests.test_order_path_gaps_192 import (
    ACCT, SYM, _cap_leg, _db, _env, _row, _World,
    _clean_registries,  # noqa: F401 - autouse fixture
)


# ── basket strategy cap ──────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_verified_close_leg_is_not_capped_but_an_opening_leg_is():
    async def full(*_a):
        return (1000.0, 0.0)            # no room for any opening leg
    world = _World(_env(strategy_cap=full, net=75))
    out = await world.basket([_cap_leg(intent="close")])
    assert [r.status for r in out] == ["OPEN"]
    out = await world.basket([_cap_leg()])
    assert "Capacity cap" in out[0].error


@pytest.mark.asyncio
@pytest.mark.parametrize("error,second", [
    (ValueError("rejected by RMS"), "OPEN"),      # refused: reservation given back
    (TimeoutError("timed out"), "error"),          # may be live: reservation kept
])
async def test_a_failed_leg_releases_its_reservation_only_when_refused(error, second):
    async def load(*_a):
        return (10000.0, 0.0)                       # room for one 7500 leg
    world = _World(_env(strategy_cap=load))
    world.broker.place_order.side_effect = [error, "OID2"]
    out = await world.basket([_cap_leg(), _cap_leg()])
    assert [r.status for r in out] == ["error", second]


@pytest.mark.asyncio
async def test_a_leg_refused_before_the_broker_releases_its_reservation():
    async def load(*_a):
        return (10000.0, 0.0)
    world = _World(_env(strategy_cap=load))
    world.preflight.side_effect = [
        {"ok": False, "blocked": [{"code": "MARGIN_SHORTFALL", "reason": "short"}]},
        {"ok": True, "blocked": []}]
    out = await world.basket([_cap_leg(), _cap_leg()])
    assert [r.status for r in out] == ["error", "OPEN"]


# ── modify: unfilled quantity ────────────────────────────────────────────────

def _close_row(**kw):
    d = dict(intent="close", quantity=750, filled_quantity=450,
             superseded_broker_order_ids_json='["OLD1"]')
    d.update(kw)
    return _row(**d)


async def _refusal(row, new_qty, net=0.0, price=None):
    with _db(row), \
         patch("backend.brokers.adapters.kite.get_lot_size", AsyncMock(return_value=75)), \
         patch.object(lc, "_read_net", AsyncMock(return_value=net)):
        return await lc.modify_refusal("OID1", new_qty, price)


@pytest.mark.asyncio
@pytest.mark.parametrize("row,new_qty,net,refused", [
    # replaced order resting 300 of 750: 750 again would over-close a 300 position
    (_close_row(), 750, 300.0, True),
    (_close_row(), 300, 300.0, False),
    # original order, filled 450: a total of 750 leaves 300 working
    (_close_row(superseded_broker_order_ids_json=None), 750, 300.0, False),
    (_close_row(superseded_broker_order_ids_json=None), 825, 300.0, True),
    # a raised close with no position row is refused; unreadable keeps the cap rule
    (_close_row(), 375, 0.0, True),
    (_close_row(), 375, None, True),
    (_close_row(quantity=150, filled_quantity=0), 225, None, False),
])
async def test_modify_close_is_checked_on_the_unfilled_quantity(row, new_qty, net, refused):
    assert bool(await _refusal(row, new_qty, net)) is refused


@pytest.mark.asyncio
async def test_a_partly_filled_row_under_a_running_chase_counts_as_replaced():
    row = _close_row(superseded_broker_order_ids_json="[]")
    with patch.object(chase, "is_chase_active", return_value=True):
        assert lc.open_sizes(row, 750) == (450, 300, 750)


@pytest.mark.asyncio
@pytest.mark.parametrize("dfs,expected", [
    ([pd.DataFrame()], 0.0),
    ([pd.DataFrame([{"tradingsymbol": SYM, "quantity": 150, "product": "MIS"}])], 0.0),
    ([pd.DataFrame([{"tradingsymbol": SYM, "quantity": 150, "product": "NRML"}])], 150.0),
    ([], None),
    (RuntimeError("down"), None),
])
async def test_position_read_separates_flat_from_unreadable(dfs, expected):
    kw = dict(side_effect=dfs) if isinstance(dfs, Exception) else dict(return_value=dfs)
    with patch("backend.api.algo.account_positions.fetch_account_positions", **kw):
        assert await lc._read_net(_row()) == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("flag", ["stale", "fetch_failed", "interval_skipped"])
async def test_flagged_frames_are_unreadable(flag):
    df = pd.DataFrame()
    df.attrs[flag] = True
    with patch("backend.api.algo.account_positions.fetch_account_positions", return_value=[df]):
        assert await lc._read_net(_row()) is None


# ── modify: strategy cap ─────────────────────────────────────────────────────

@pytest.mark.asyncio
@pytest.mark.parametrize("row,new_qty,price,checked", [
    (_row(strategy_id=7, exchange="NSE"), 150, None, 150),       # equity increase
    (_row(strategy_id=7), None, 120.0, 75),                      # price-only rise
    (_row(strategy_id=7, exchange="NSE"), None, 120.0, 75),
    (_row(strategy_id=7, filled_quantity=25), 150, None, 125),   # own unfilled
    (_row(strategy_id=7), None, 90.0, None),                     # price cut
    (_row(strategy_id=7), 75, 100.0, None),                      # unchanged
    (_row(strategy_id=7, intent="close"), None, 120.0, None),    # F&O close re-price
])
async def test_modify_strategy_cap(row, new_qty, price, checked):
    cap = AsyncMock(side_effect=HTTPException(status_code=403, detail="Capacity cap breach"))
    with patch.object(op, "_enforce_capacity_guard", cap):
        why = await _refusal(row, new_qty, price=price)
    if checked is None:
        assert why is None and cap.await_count == 0
    else:
        assert "Capacity cap" in why and cap.await_args.kwargs["quantity"] == checked


@pytest.mark.asyncio
async def test_price_only_modify_is_not_blocked_by_a_database_fault():
    with patch("backend.api.database.async_session", side_effect=RuntimeError("db")):
        assert await lc.modify_refusal("OID1", None, 101.0) is None


@pytest.mark.asyncio
async def test_agent_price_only_modify_is_checked():
    from backend.api.algo import actions_live
    broker = MagicMock()
    refuse = AsyncMock(return_value="Capacity cap breach")
    with patch("backend.brokers.get_broker", return_value=broker), \
         patch.object(actions_live, "_al_modify_fetch_order_meta",
                      AsyncMock(return_value=("NFO", SYM))), \
         patch.object(actions_live, "_al_modify_write_reject", AsyncMock()), \
         patch.object(lc, "modify_refusal", refuse), \
         pytest.raises(ValueError, match="Capacity cap"):
        await actions_live._action_live_modify_order(
            None, {}, {"account": ACCT, "broker_order_id": "OID1", "price": 120.0})
    broker.modify_order.assert_not_called()


# ── row sync and HALT on a replaced order ────────────────────────────────────

@pytest.mark.asyncio
async def test_row_total_after_modifying_a_replaced_order():
    from backend.api.routes.orders_modify_sync import sync_row_after_modify
    row = _close_row(status="OPEN", current_limit=10.0)
    with _db(row, row), \
         patch.object(chase, "_order_status", return_value={"status": "OPEN", "filled_quantity": 0}):
        assert await sync_row_after_modify("OID1", quantity=150)
    assert row.quantity == 600          # 450 filled + 150 resting


@pytest.mark.asyncio
async def test_halt_counts_the_unfilled_quantity_of_a_replaced_order():
    with _db(_close_row()), \
         patch("backend.shared.helpers.settings.get_bool_fresh", AsyncMock(return_value=True)), \
         pytest.raises(HTTPException) as e:
        await orders._mo_refuse_halt_on_qty_increase("OID1", 750)
    assert e.value.status_code == 403


# ── manual cancel persists the kill intent ───────────────────────────────────

@pytest.mark.asyncio
@pytest.mark.parametrize("fails", [True, False])
@pytest.mark.parametrize("running", [True, False])
async def test_manual_cancel_persists_the_kill_intent(fails, running):
    broker = MagicMock()
    if fails:
        broker.cancel_order.side_effect = RuntimeError("down")
    persist = AsyncMock(return_value=True)
    request = MagicMock()
    request.state = SimpleNamespace(is_demo=False)
    with ExitStack() as st:
        st.enter_context(_db(_row(id=11)))
        for name, kw in (("is_admin_request", dict(return_value=True)),
                         ("_refuse_broker_mutation_on_dev", dict()),
                         ("_broker_for", dict(return_value=broker)),
                         ("invalidate", dict())):
            st.enter_context(patch.object(orders, name, **kw))
        st.enter_context(patch.object(chase, "is_chase_active", return_value=running))
        st.enter_context(patch("backend.api.algo.kill_intent.persist_kill_intent", persist))
        call = orders.OrdersController.cancel_order.fn(None, "OID1", request, ACCT, "regular")
        if fails:
            with pytest.raises(HTTPException):
                await call
        else:
            await call
    assert persist.await_args_list == ([((11,),)] if running else [])


@pytest.mark.asyncio
async def test_partial_fill_write_keeps_the_kill_intent():
    from backend.api.algo.kill_intent import KILL_INTENT_MARKER, has_kill_intent
    row = SimpleNamespace(filled_quantity=0, fill_price=None, detail=KILL_INTENT_MARKER)
    s = AsyncMock()
    s.__aenter__.return_value = s
    s.execute.return_value = MagicMock(**{"scalar_one_or_none.return_value": row})
    with patch.object(chase, "_async_session", return_value=s):
        await chase._record_partial_fill(11, 50, 10.0, 100)
    assert row.filled_quantity == 50 and has_kill_intent(row)


# ── the resting order has fills of its own ───────────────────────────────────

def _chased(**kw):
    return _close_row(quantity=100, filled_quantity=40, status="OPEN", current_limit=10.0, **kw)


@pytest.mark.asyncio
@pytest.mark.parametrize("new_qty,total", [(100, 100), (80, 80)])
async def test_replaced_order_with_its_own_fill_is_not_growth_and_keeps_the_total(new_qty, total):
    from backend.api.routes.orders_modify_sync import sync_row_after_modify
    status = {"status": "OPEN", "filled_quantity": 40}
    with patch.object(chase, "_order_status", return_value=status), \
         patch("backend.shared.helpers.settings.get_bool_fresh", AsyncMock(return_value=True)):
        row = _chased()
        with _db(row, row):
            await orders._mo_refuse_halt_on_qty_increase("OID1", new_qty)
        with _db(row):
            assert await lc.modify_refusal("OID1", new_qty) is None
        with _db(row, row):
            assert await sync_row_after_modify("OID1", quantity=new_qty)
    assert row.quantity == total


@pytest.mark.asyncio
async def test_unread_fill_on_a_replaced_order_refuses_growth_and_keeps_the_row_total():
    from backend.api.routes.orders_modify_sync import sync_row_after_modify
    row = _chased()
    with patch.object(chase, "_order_status", side_effect=RuntimeError("down")):
        assert "not a close" in await _refusal(row, 100, net=60.0)
        with _db(row, row):
            await sync_row_after_modify("OID1", quantity=100)
    assert row.quantity == 100


@pytest.mark.asyncio
async def test_commodity_fill_is_read_in_contracts():
    row = _chased(exchange="MCX")
    with patch.object(chase, "_order_status", return_value={"status": "OPEN", "filled_quantity": 2}), \
         patch.object(chase, "_lot_size_sync", return_value=100), \
         patch.object(chase, "_ch_mcx_lots_broker", return_value=True):
        assert await lc.resting_fill(row, "OID1") == 200
