"""#192 remaining gaps: ticket/basket parity, strategy cap summed across legs,
size caps on an increasing modify, and manual cancel of a replaced order id."""
from contextlib import ExitStack
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pandas as pd
import pytest
from litestar.exceptions import HTTPException

from backend.api.algo import chase
from backend.api.routes import orders, orders_basket as ob, orders_helpers, orders_place as op
from backend.api.schemas import BasketGroup, BasketLeg, BasketOrderRequest, TicketOrderRequest

ACCT, SYM = "TEST001", "NIFTY25APRFUT"


@pytest.fixture(autouse=True)
def _clean_registries():
    regs = (orders_helpers._REJECTION_TRACKER, orders_helpers._BREAKER_LAST_ALERT,
            chase._KILLED_ALGO_ORDER_IDS, chase._KILLED_ORDER_IDS, chase._ACTIVE_CHASE_REFCOUNT)
    for reg in regs:
        reg.clear()
    yield
    for reg in regs:
        reg.clear()


def _env(**kw):
    d = dict(lot=75, listing="listed", net=0, product="NRML", unreadable=False,
             market_open=True, preflight={"ok": True, "blocked": []}, strategy_cap=None)
    d.update(kw)
    return SimpleNamespace(**d)


class _World:
    """Broker, database, positions and settings faked once for both order paths."""

    def __init__(self, env):
        self.env = env
        self.rows: list = []
        self.broker = MagicMock()
        self.broker.place_order = MagicMock(return_value="OID1")
        self.broker.translate_qty = MagicMock(side_effect=lambda e, q, ls: q)
        self.broker.basket_order_margins = MagicMock(return_value=[])
        self.preflight = AsyncMock(return_value=env.preflight)

    def _session(self, *_a, **_kw):
        s = AsyncMock()
        s.__aenter__.return_value = s
        s.__aexit__.return_value = False

        def _add(obj):
            obj.id = 5000 + len(self.rows)
            self.rows.append(obj)
        s.add = MagicMock(side_effect=_add)
        return s

    def patches(self, st, exch, sym):
        env = self.env
        df = pd.DataFrame([{"tradingsymbol": sym, "quantity": env.net, "exchange": exch,
                            "account": ACCT, "product": env.product}])
        fetch = (dict(side_effect=RuntimeError("down")) if env.unreadable
                 else dict(return_value=[df]))
        targets = [
            ("backend.brokers.registry._loaded_accounts", dict(return_value=[ACCT])),
            ("backend.brokers.adapters.kite.get_lot_size", dict(new=AsyncMock(return_value=env.lot))),
            ("backend.brokers.adapters.kite.instrument_listing_status",
             dict(new=AsyncMock(return_value=env.listing))),
            ("backend.brokers.broker_apis.fetch_positions", fetch),
            ("backend.api.algo.fill_baseline.note_before_order", dict(new=AsyncMock())),
            ("backend.api.algo.actions.run_preflight", dict(new=self.preflight)),
            ("backend.api.algo.agent_engine._symbol_exchange_open",
             dict(return_value=env.market_open)),
            ("backend.api.algo.agent_engine._build_now_ctx", dict(return_value=MagicMock())),
            ("backend.api.algo.agent_engine._prewarm_special_sessions_for_exchange",
             dict(new=AsyncMock())),
            ("backend.shared.helpers.utils.is_prod_branch", dict(return_value=True)),
            ("backend.shared.helpers.settings.get_bool", dict(return_value=False)),
            ("backend.shared.helpers.settings.get_bool_fresh", dict(new=AsyncMock(return_value=False))),
            ("backend.api.database.async_session", dict(side_effect=self._session)),
            ("backend.api.routes.orders_helpers._maybe_send_breaker_alert", dict()),
            ("backend.api.routes.orders_helpers._align_price_to_tick",
             dict(new=AsyncMock(side_effect=lambda e, s, p: p))),
        ]
        if env.strategy_cap is not None:
            targets.append(("backend.api.routes.orders_place._opp_load_strategy_cap",
                            dict(new=AsyncMock(side_effect=env.strategy_cap))))
        for target, kw in targets:
            st.enter_context(patch(target, **kw))

    async def ticket(self, **leg):
        data = TicketOrderRequest(account=ACCT, mode="live", **{"chase": False, **leg})
        with ExitStack() as st:
            self.patches(st, data.exchange, data.tradingsymbol)
            st.enter_context(patch("backend.api.routes.orders_helpers._broker_for",
                                   return_value=self.broker))
            st.enter_context(patch("backend.api.routes.orders_helpers.log_order_request"))
            for name, kw in (("_ticket_reject_non_live_on_prod", dict()),
                             ("_ticket_validate_account", dict(return_value=ACCT)),
                             ("_validate_trader_account_scope", dict(new=AsyncMock())),
                             ("confirm_ticket", dict(new=AsyncMock())),
                             ("_ticket_record_preflight_block", dict(new=AsyncMock())),
                             ("_ticket_seed_broker_order_id", dict(new=AsyncMock())),
                             ("_opp_live_handle_success",
                              dict(new=AsyncMock(return_value=SimpleNamespace(status="OPEN"))))):
                st.enter_context(patch.object(op, name, **kw))
            req = MagicMock()
            req.state = SimpleNamespace(is_demo=False)
            req.scope = {}
            await op.ticket_order_handler(data, req)

    async def basket(self, *groups):
        data = BasketOrderRequest(groups=[BasketGroup(account=ACCT, legs=g) for g in groups])
        req = MagicMock()
        req.state = SimpleNamespace(is_demo=False)
        with ExitStack() as st:
            self.patches(st, groups[0][0].exchange, groups[0][0].tradingsymbol)
            for name, kw in (("_broker_for", dict(return_value=self.broker)),
                             ("_resolve_target_pct", dict(return_value=0.0)),
                             ("confirm_basket", dict(new=AsyncMock())),
                             ("_ticket_seed_broker_order_id", dict(new=AsyncMock()))):
                st.enter_context(patch.object(ob, name, **kw))
            res = await ob.basket_order_handler(data, req)
        return [r for g in res.groups for r in g.results]


def _kwargs(**kw):
    d = dict(tradingsymbol=SYM, exchange="NFO", quantity=1, order_type="LIMIT", price=100.0)
    d.update(kw)
    return d


# name, env, order overrides, placed?, intent seen by preflight
SCENARIOS = [
    ("plain", {}, {}, True, None),
    ("unlisted", {"listing": "unlisted"}, {}, False, None),
    ("unknown-lot", {"lot": 0}, {}, False, None),
    ("lot-mismatch", {}, {"expect_lot_size": 50}, False, None),
    ("over-5-lots", {}, {"quantity": 6}, False, None),
    ("verified-close-6-lots", {"net": 450}, {"quantity": 6, "intent": "close"}, True, "close"),
    ("close-bigger-than-position", {"net": 75}, {"quantity": 2, "intent": "close"}, False, None),
    ("close-on-other-product", {"net": 75}, {"intent": "close", "product": "MIS"}, True, None),
    ("unreadable-close-over-cap", {"unreadable": True}, {"quantity": 6, "intent": "close"}, False, None),
    ("mcx-20", {"lot": 100}, {"exchange": "MCX", "quantity": 20}, True, None),
    ("mcx-21", {"lot": 100}, {"exchange": "MCX", "quantity": 21}, False, None),
    ("market-closed", {"market_open": False}, {}, False, None),
    ("preflight-block", {"preflight": {"ok": False, "blocked": [{"code": "X"}]}}, {}, False, None),
    ("lot-size-1-over-cap", {"lot": 1}, {"exchange": "CDS", "quantity": 6}, False, None),
    ("lot-size-1-unbacked-close", {"lot": 1, "unreadable": True}, {"exchange": "CDS", "intent": "close"}, True, None),
    ("capacity-cap", {"strategy_cap": lambda *a: (500.0, 0.0)}, {"strategy_id": 7}, False, None),
]


async def _run(path, env_kw, order):
    world = _World(_env(**env_kw))
    kw = _kwargs(**order)
    if path == "ticket":
        try:
            await world.ticket(side="SELL", **kw)
        except HTTPException:
            pass
    else:
        await world.basket([BasketLeg(transaction_type="SELL", chase=False, **kw)])
    placed = world.broker.place_order.called
    intent = world.preflight.await_args.args[1]["intent"] if placed else None
    return placed, intent


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["ticket", "basket"])
@pytest.mark.parametrize("name,env,order,placed,intent", SCENARIOS, ids=[s[0] for s in SCENARIOS])
async def test_ticket_and_basket_give_the_same_answer(path, name, env, order, placed, intent):
    assert await _run(path, env, order) == (placed, intent)


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["ticket", "basket"])
async def test_tripped_breaker_refuses_on_both_paths(path):
    key = orders_helpers._rejection_key(ACCT, SYM, "SELL", 75)
    for _ in range(orders_helpers._REJECTION_THRESHOLD):
        orders_helpers._record_rejection(key)
    assert await _run(path, {}, {}) == (False, None)


# ── strategy capacity cap, summed across the legs of one request ─────────────

def _cap_leg(**kw):
    return BasketLeg(transaction_type="SELL", chase=False, **_kwargs(strategy_id=7, **kw))


@pytest.mark.asyncio
@pytest.mark.parametrize("split", [False, True])
async def test_capacity_cap_counts_the_other_legs(split):
    world = _World(_env(strategy_cap=lambda *a: (10000.0, 0.0)))  # room for one 7500 leg
    a, b = _cap_leg(), _cap_leg()
    out = await (world.basket([a], [b]) if split else world.basket([a, b]))
    assert sorted(r.status for r in out) == ["OPEN", "error"]
    assert world.broker.place_order.call_count == 1
    assert any("Capacity cap" in (r.error or "") for r in out)


@pytest.mark.asyncio
async def test_capacity_cap_ignores_close_legs():
    async def load(_s, _sid, _acct, sym, _side):
        return (None, 0.0) if sym.startswith("BANK") else (10000.0, 0.0)
    world = _World(_env(strategy_cap=load))
    out = await world.basket([_cap_leg(tradingsymbol="BANKNIFTY25APRFUT"), _cap_leg()])
    assert [r.status for r in out] == ["OPEN", "OPEN"]


# ── modify: size caps on an increase ─────────────────────────────────────────

def _row(**kw):
    d = dict(id=11, mode="live", status="OPEN", account=ACCT, symbol=SYM, exchange="NFO",
             transaction_type="SELL", quantity=75, filled_quantity=0, product="NRML",
             intent=None, strategy_id=None, initial_price=100.0, broker_order_id="OID1",
             detail="")
    d.update(kw)
    return SimpleNamespace(**d)


def _db(*found):
    """Session whose successive queries return `found` (then nothing)."""
    queue = list(found)
    s = AsyncMock()
    s.__aenter__.return_value = s
    s.__aexit__.return_value = False

    async def _execute(*_a, **_kw):
        row = queue.pop(0) if queue else None
        res = MagicMock()
        res.scalar_one_or_none.return_value = row
        res.scalars.return_value.first.return_value = row
        res.scalars.return_value.all.return_value = [row] if row else []
        return res
    s.execute = _execute
    return patch("backend.api.database.async_session", return_value=s)


async def _refusal(row, new_qty, net=0.0, lot=75):
    from backend.api.routes.orders_leg_checks import modify_refusal
    with _db(row), \
         patch("backend.brokers.adapters.kite.get_lot_size", AsyncMock(return_value=lot)), \
         patch("backend.api.routes.orders_leg_checks._read_net", AsyncMock(return_value=net)):
        return await modify_refusal("OID1", new_qty)


@pytest.mark.asyncio
@pytest.mark.parametrize("row,new_qty,net,refused", [
    (_row(), 450, 0.0, True),                               # 6 lots
    (_row(), 375, 0.0, False),                              # 5 lots
    (_row(quantity=900), 750, 0.0, False),                  # a decrease is never capped
    (_row(mode="paper"), 900, 0.0, False),
    (_row(exchange="NSE"), 900, 0.0, False),
    (_row(intent="close"), 450, 450.0, False),              # verified close
    (_row(intent="close"), 450, 150.0, True),               # more than the position
    (_row(intent="close", filled_quantity=300), 450, 150.0, False),
    (_row(intent="close"), 450, None, True),                # unreadable: cap applies
    (_row(intent="close"), 150, None, False),
    (_row(exchange="MCX", quantity=100), 2100, 0.0, True),  # 21 lots of 75+
])
async def test_modify_size_cap(row, new_qty, net, refused):
    lot = 100 if row.exchange == "MCX" else 75
    assert bool(await _refusal(row, new_qty, net, lot)) is refused


@pytest.mark.asyncio
async def test_modify_increase_checks_the_strategy_cap_on_the_unfilled_quantity():
    cap = AsyncMock(side_effect=HTTPException(status_code=403, detail="Capacity cap breach"))
    with patch.object(op, "_enforce_capacity_guard", cap):
        assert "Capacity cap" in await _refusal(_row(strategy_id=7), 150)
    assert cap.await_args.kwargs["quantity"] == 150


@pytest.mark.asyncio
async def test_modify_is_refused_when_the_row_cannot_be_read():
    from backend.api.routes.orders_leg_checks import modify_refusal
    with patch("backend.api.database.async_session", side_effect=RuntimeError("db down")):
        assert "not modified" in await modify_refusal("OID1", 450)


@pytest.mark.asyncio
async def test_manual_modify_route_refuses_before_the_broker():
    broker = MagicMock()
    data = SimpleNamespace(account=ACCT, quantity=450, price=None, order_type=None,
                           trigger_price=None, validity=None, variety="regular")
    request = MagicMock()
    request.state = SimpleNamespace(is_demo=False)
    with patch.object(orders, "is_admin_request", return_value=True), \
         patch.object(orders, "_refuse_broker_mutation_on_dev"), \
         patch.object(orders, "_mo_refuse_halt_on_qty_increase", AsyncMock()), \
         patch.object(orders, "_broker_for", return_value=broker), \
         patch("backend.api.routes.orders_leg_checks.modify_refusal",
               AsyncMock(return_value="6 lots exceeds the cap")), \
         pytest.raises(HTTPException) as e:
        await orders.OrdersController.modify_order.fn(None, "OID1", data, request)
    assert e.value.status_code == 400 and "6 lots" in e.value.detail
    broker.modify_order.assert_not_called()


@pytest.mark.asyncio
async def test_agent_modify_refuses_before_the_broker():
    from backend.api.algo import actions_live
    broker = MagicMock()
    with patch("backend.brokers.get_broker", return_value=broker), \
         patch.object(actions_live, "_al_modify_fetch_order_meta",
                      AsyncMock(return_value=("NFO", SYM))), \
         patch.object(actions_live, "_al_modify_write_reject", AsyncMock()) as note, \
         patch("backend.api.routes.orders_leg_checks.modify_refusal",
               AsyncMock(return_value="6 lots exceeds the cap")), \
         pytest.raises(ValueError, match="6 lots"):
        await actions_live._action_live_modify_order(
            None, {}, {"account": ACCT, "broker_order_id": "OID1", "new_qty": 450})
    broker.modify_order.assert_not_called()
    note.assert_awaited_once()


# ── manual cancel of an order id the chase already replaced ──────────────────

async def _cancel(*found, chasing=False, broker_error=None):
    broker = MagicMock()
    broker.cancel_order = MagicMock(side_effect=broker_error)
    request = MagicMock()
    request.state = SimpleNamespace(is_demo=False)
    if chasing:
        chase._ACTIVE_CHASE_REFCOUNT[11] = 1
    err = None
    with _db(*found), \
         patch.object(orders, "is_admin_request", return_value=True), \
         patch.object(orders, "_refuse_broker_mutation_on_dev"), \
         patch.object(orders, "_broker_for", return_value=broker):
        try:
            await orders.OrdersController.cancel_order.fn(
                None, "OLD1", request, account=ACCT, variety="regular")
        except HTTPException as e:
            err = e
    return broker.cancel_order, err


@pytest.mark.asyncio
async def test_cancel_of_a_replaced_id_cancels_the_current_order_and_stops_the_chase():
    call, err = await _cancel(None, _row(broker_order_id="NEW2"))
    assert err is None and call.call_args.args[0] == "NEW2"
    assert chase.is_order_killed(11)


@pytest.mark.asyncio
async def test_replaced_id_stops_the_chase_even_if_the_broker_cancel_fails():
    call, err = await _cancel(None, _row(broker_order_id="NEW2"),
                              broker_error=RuntimeError("already cancelled"))
    assert err.status_code == 400 and chase.is_order_killed(11)


@pytest.mark.asyncio
async def test_replaced_id_between_two_orders_only_needs_the_chase_stopped():
    call, err = await _cancel(None, _row(broker_order_id=None), chasing=True)
    assert err is None and not call.called and chase.is_order_killed(11)


@pytest.mark.asyncio
async def test_replaced_id_of_a_finished_order_is_refused():
    call, err = await _cancel(None, _row(broker_order_id="NEW2", status="FILLED"))
    assert err.status_code == 409 and not call.called


@pytest.mark.asyncio
async def test_current_id_is_unchanged_and_marks_only_after_success():
    call, err = await _cancel(_row(broker_order_id="OLD1"),
                              broker_error=RuntimeError("rejected"))
    assert call.call_args.args[0] == "OLD1" and err.status_code == 400
    assert not chase.is_order_killed(11)
    call, err = await _cancel(_row(broker_order_id="OLD1"))
    assert err is None and chase.is_order_killed(11)


@pytest.mark.asyncio
async def test_another_accounts_row_is_never_redirected():
    call, err = await _cancel(None, _row(broker_order_id="NEW2", account="OTHER01"))
    assert call.call_args.args[0] == "OLD1" and not chase.is_order_killed(11)


@pytest.mark.asyncio
async def test_replaced_id_with_a_final_row_but_a_running_chase_still_stops_it():
    call, err = await _cancel(None, _row(broker_order_id="NEW2", status="CANCELLED"), chasing=True)
    assert err is None and chase.is_order_killed(11)


@pytest.mark.asyncio
async def test_current_id_under_a_running_chase_is_stopped_even_if_the_cancel_fails():
    call, err = await _cancel(_row(broker_order_id="OLD1"), chasing=True,
                              broker_error=RuntimeError("already cancelled"))
    assert err.status_code == 400 and chase.is_order_killed(11)


@pytest.mark.asyncio
async def test_ticket_and_basket_hand_the_chase_the_same_quantity_and_intent():
    seen = []
    for path in ("ticket", "basket"):
        world, start = _World(_env(net=450)), AsyncMock(return_value="OID1")
        kw = _kwargs(quantity=6, intent="close")
        with patch.object(orders_helpers, "_start_live_chase", start), \
             patch.object(ob, "_start_live_chase", start):
            if path == "ticket":
                await world.ticket(side="SELL", chase=True, **kw)
            else:
                await world.basket([BasketLeg(transaction_type="SELL", chase=True, **kw)])
        sent = start.await_args.kwargs
        seen.append((sent["quantity"], sent["intent"], sent["transaction_type"]))
    assert seen == [(450, "close", "SELL")] * 2
