"""#192: basket, agent modify and agent cancel follow the ticket path's guards."""
from contextlib import ExitStack
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pandas as pd
import pytest
from litestar.exceptions import HTTPException

from backend.api.algo import chase
from backend.api.routes import orders_helpers
from backend.api.schemas import BasketGroup, BasketLeg, BasketOrderRequest

ACCT, SYM, LOT = "TEST001", "NIFTY25APRFUT", 75


@pytest.fixture(autouse=True)
def _size_cap_passes():
    """#192: the modify size check reads the row itself; covered in test_order_path_gaps_192."""
    with patch("backend.api.routes.orders_leg_checks.modify_refusal",
               AsyncMock(return_value=None)):
        yield


@pytest.fixture(autouse=True)
def _clean_registries():
    for reg in (orders_helpers._REJECTION_TRACKER, orders_helpers._BREAKER_LAST_ALERT,
                chase._KILLED_ALGO_ORDER_IDS, chase._KILLED_ORDER_IDS,
                chase._ACTIVE_CHASE_REFCOUNT):
        reg.clear()
    yield
    chase._KILLED_ALGO_ORDER_IDS.clear()
    chase._ACTIVE_CHASE_REFCOUNT.clear()


def _leg(**kw):
    d = dict(tradingsymbol=SYM, exchange="NFO", transaction_type="SELL", quantity=1,
             order_type="LIMIT", price=22000.0, chase=False)
    d.update(kw)
    return BasketLeg(**d)


class _Basket:
    """basket_order_handler with the broker, database and positions faked."""

    def __init__(self, net=0, preflight=None):
        self.rows: list = []
        self.broker = MagicMock()
        self.broker.place_order = MagicMock(return_value="OID1")
        self.broker.translate_qty = MagicMock(side_effect=lambda e, q, ls: q)
        self.broker.basket_order_margins = MagicMock(return_value=[])
        self.net = net
        self.preflight = preflight or {"ok": True, "blocked": []}

    def _session(self):
        s = AsyncMock()
        s.__aenter__.return_value = s
        s.__aexit__.return_value = False

        def _add(obj):
            obj.id = 5000 + len(self.rows)
            self.rows.append(obj)
        s.add = MagicMock(side_effect=_add)
        return s

    async def run(self, *groups, confirm=None):
        from backend.api.routes.orders_basket import basket_order_handler
        df = pd.DataFrame([{"tradingsymbol": SYM, "quantity": self.net,
                            "exchange": "NFO", "account": ACCT}])
        req = MagicMock()
        req.state = SimpleNamespace(is_demo=False)
        data = BasketOrderRequest(groups=[BasketGroup(account=ACCT, legs=g) for g in groups])
        mod = "backend.api.routes.orders_basket."
        with ExitStack() as st:
            for target, kw in (
                (mod + "_broker_for", dict(return_value=self.broker)),
                (mod + "_resolve_target_pct", dict(return_value=0.0)),
                (mod + "confirm_basket", dict(new=confirm or AsyncMock())),
                ("backend.api.algo.fill_baseline.note_before_order", dict(new=AsyncMock())),
                ("backend.brokers.registry._loaded_accounts", dict(return_value=[ACCT])),
                ("backend.brokers.adapters.kite.get_lot_size", dict(new=AsyncMock(return_value=LOT))),
                ("backend.brokers.adapters.kite.instrument_listing_status",
                 dict(new=AsyncMock(return_value="listed"))),
                ("backend.brokers.broker_apis.fetch_positions", dict(return_value=[df])),
                ("backend.api.algo.actions.run_preflight",
                 dict(new=AsyncMock(return_value=self.preflight))),
                ("backend.api.algo.agent_engine._symbol_exchange_open", dict(return_value=True)),
                ("backend.api.algo.agent_engine._build_now_ctx", dict(return_value=MagicMock())),
                ("backend.shared.helpers.utils.is_prod_branch", dict(return_value=True)),
                ("backend.shared.helpers.settings.get_bool", dict(return_value=False)),
                ("backend.shared.helpers.settings.get_bool_fresh",
                 dict(new=AsyncMock(return_value=False))),
                ("backend.api.database.async_session", dict(return_value=self._session())),
                ("backend.api.routes.orders_helpers._maybe_send_breaker_alert", dict()),
            ):
                st.enter_context(patch(target, **kw))
            res = await basket_order_handler(data, req)
        return [r for g in res.groups for r in g.results]


@pytest.mark.asyncio
async def test_basket_row_keeps_the_verified_close_intent():
    b = _Basket(net=LOT)
    await b.run([_leg(intent="close")])
    await b.run([_leg(intent="close", tradingsymbol="NIFTY25MAYFUT")])  # no row: unverified
    assert [r.intent for r in b.rows] == ["close", None]


@pytest.mark.asyncio
async def test_basket_breaker_trips_on_rejections_like_the_ticket():
    b = _Basket()
    b.broker.place_order.side_effect = RuntimeError("margin required")
    for _ in range(3):
        await b.run([_leg()])
    [res] = await b.run([_leg()])
    assert res.status == "error" and "Circuit breaker" in res.error
    assert b.broker.place_order.call_count == 3
    key = orders_helpers._rejection_key(ACCT, SYM, "SELL", LOT)
    assert orders_helpers._rejection_count(key) == 3


@pytest.mark.asyncio
async def test_basket_preflight_block_counts_and_success_clears():
    key = orders_helpers._rejection_key(ACCT, SYM, "SELL", LOT)
    await _Basket(preflight={"ok": False, "blocked": [{"code": "X"}]}).run([_leg()])
    assert orders_helpers._rejection_count(key) == 1
    await _Basket().run([_leg()])
    assert orders_helpers._rejection_count(key) == 0


@pytest.mark.asyncio
async def test_confirm_timeout_is_not_a_rejection():
    b = _Basket()
    b.broker.place_order.side_effect = orders_helpers.ChaseConfirmTimeout("slow")
    await b.run([_leg()])
    assert orders_helpers._REJECTION_TRACKER == {} or not any(
        orders_helpers._REJECTION_TRACKER.values())


@pytest.mark.asyncio
async def test_basket_enforces_the_strategy_capacity_cap():
    b = _Basket()
    cap = AsyncMock(side_effect=HTTPException(status_code=403, detail="Capacity cap breach"))
    with patch("backend.api.routes.orders_place._enforce_capacity_guard", cap):
        [res] = await b.run([_leg(strategy_id=7)])
    assert res.status == "error" and "Capacity cap" in res.error
    b.broker.place_order.assert_not_called()
    assert cap.await_args.kwargs["quantity"] == LOT


@pytest.mark.asyncio
@pytest.mark.parametrize("groups", [1, 2])
async def test_two_closes_of_one_position_are_checked_together(groups):
    b = _Basket(net=LOT)
    legs = [_leg(intent="close"), _leg(intent="close")]
    out = await (b.run(legs) if groups == 1 else b.run([legs[0]], [legs[1]]))
    assert sorted(r.status for r in out) == ["OPEN", "error"]
    assert b.broker.place_order.call_count == 1


@pytest.mark.asyncio
async def test_two_closes_that_fit_both_go():
    b = _Basket(net=2 * LOT)
    out = await b.run([_leg(intent="close"), _leg(intent="close")])
    assert [r.status for r in out] == ["OPEN", "OPEN"]


# ── agent modify / cancel ────────────────────────────────────────────────

def _db(rows):
    res = MagicMock()
    res.all.return_value = rows
    res.scalars.return_value.all.return_value = []
    s = AsyncMock()
    s.__aenter__.return_value = s
    s.__aexit__.return_value = False
    s.execute = AsyncMock(return_value=res)
    return MagicMock(return_value=s)


def _row(i, oid="B1", sym=SYM, side="SELL"):
    return SimpleNamespace(id=i, broker_order_id=oid, symbol=sym, transaction_type=side)


@pytest.mark.asyncio
async def test_agent_modify_syncs_the_row_in_contracts():
    from backend.api.algo import actions_live
    broker = MagicMock()
    broker.translate_qty = MagicMock(return_value=2)  # MCX: lots on the wire
    sync = AsyncMock(return_value=True)
    with patch("backend.brokers.get_broker", return_value=broker), \
         patch.object(actions_live, "_al_modify_fetch_order_meta",
                      AsyncMock(return_value=("MCX", "CRUDEOIL26JANFUT"))), \
         patch("backend.brokers.adapters.kite.get_lot_size", AsyncMock(return_value=100)), \
         patch("backend.api.routes.orders_modify_sync.sync_row_after_modify", sync):
        await actions_live._action_live_modify_order(
            MagicMock(), {}, {"account": ACCT, "order_id": "B1",
                              "new_qty": 200, "new_price": 5.0})
    assert broker.modify_order.call_args.kwargs["quantity"] == 2
    sync.assert_awaited_once_with("B1", quantity=200, price=5.0)


@pytest.mark.asyncio
async def test_agent_cancel_stops_the_whole_chase_before_the_broker_call():
    from backend.api.algo.actions_live import _action_live_cancel_order
    seen = []
    broker = MagicMock()
    broker.cancel_order = MagicMock(
        side_effect=lambda *a, **k: seen.append(chase.is_order_killed(11)))
    with patch("backend.brokers.get_broker", return_value=broker), \
         patch("backend.api.database.async_session", _db([_row(11)])):
        await _action_live_cancel_order(MagicMock(), {}, {"account": ACCT, "order_id": "B1"})
    assert seen == [True]


@pytest.mark.asyncio
async def test_agent_cancel_still_reaches_the_broker_when_the_database_is_down():
    from backend.api.algo.actions_live import _action_live_cancel_order
    broker = MagicMock()
    with patch("backend.brokers.get_broker", return_value=broker), \
         patch("backend.api.database.async_session", side_effect=RuntimeError("db")):
        await _action_live_cancel_order(MagicMock(), {}, {"account": ACCT, "order_id": "B1"})
    broker.cancel_order.assert_called_once()


@pytest.mark.asyncio
async def test_cancel_all_stops_a_chase_that_is_between_orders():
    from backend.api.algo.actions_live import cancel_all_orders_scoped
    broker = MagicMock()
    broker.account = ACCT
    broker.orders = MagicMock(return_value=[])  # cancelled, replacement not yet placed
    rows = [_row(21), _row(22, sym="OTHER"), _row(23)]
    chase._ACTIVE_CHASE_REFCOUNT.update({21: 1, 22: 1})  # 23 is not being chased
    with patch("backend.brokers.registry.all_brokers", return_value=[broker]), \
         patch("backend.api.database.async_session", _db(rows)):
        await cancel_all_orders_scoped(account=ACCT, symbol=SYM)
    assert [chase.is_order_killed(i) for i in (21, 22, 23)] == [True, False, False]


@pytest.mark.asyncio
async def test_agent_cancel_finds_the_chase_by_a_replaced_order_id():
    """The chase already swapped B1 for B2: only the superseded list still names B1."""
    from backend.api.algo.actions_live import _action_live_cancel_order

    async def _execute(stmt, *a, **k):
        compiled = stmt.compile()
        hit = ("superseded_broker_order_ids_json" in str(compiled)
               and '"B1"' in compiled.params.values())
        res = MagicMock()
        res.all.return_value = [_row(31, oid="B2")] if hit else []
        res.scalars.return_value.all.return_value = []
        return res

    s = AsyncMock()
    s.__aenter__.return_value = s
    s.__aexit__.return_value = False
    s.execute = _execute
    with patch("backend.brokers.get_broker", return_value=MagicMock()), \
         patch("backend.api.database.async_session", MagicMock(return_value=s)):
        await _action_live_cancel_order(MagicMock(), {}, {"account": ACCT, "order_id": "B1"})
    assert chase.is_order_killed(31)


@pytest.mark.asyncio
async def test_unbacked_close_claim_is_confirmed_like_an_opening_order():
    """The ticket asks for the wide-spread confirmation after verifying; so does the basket."""
    b = _Basket()
    asked = AsyncMock()
    with patch("backend.api.routes.orders_confirm.require_confirmation", asked):
        from backend.api.routes.orders_confirm import confirm_basket
        await b.run([_leg(tradingsymbol="NIFTY25APR22000CE", intent="close"),
                     _leg(intent="close")], confirm=confirm_basket)
    assert [leg[4] for leg in asked.await_args.args[0]] == [None, "close"]
