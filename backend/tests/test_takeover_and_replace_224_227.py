"""#224 takeover of profit-booking orders, #227 modify as cancel plus new order.

Real queries against sqlite; the broker is a fake at the chase seam.
"""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from backend.api.algo import chase, order_inflight, order_replace, order_stop, order_takeover
from backend.api.algo.order_inflight import claim_or_refuse
from backend.api.models import Agent, AlgoOrder
from backend.api.routes import orders_leg_checks

pytestmark = pytest.mark.asyncio


@compiles(JSONB, "sqlite")
def _jsonb_on_sqlite(type_, compiler, **kw):
    return "JSON"

ACCT, SYM = "TEST001", "NIFTY27JAN24000CE"
LOSS, PROFIT, OTHER, LOSS2, EXPIRY = 1, 2, 3, 4, 5


def _a(agent_id, slug):
    return SimpleNamespace(id=agent_id, slug=slug, name=slug, kind="cycle")


@pytest.fixture
async def db():
    engine = create_async_engine("sqlite+aiosqlite://")
    async with engine.begin() as conn:
        await conn.run_sync(Agent.__table__.create)
        await conn.run_sync(AlgoOrder.__table__.create)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    classes = {LOSS: "loss_stop", PROFIT: "profit_booking", OTHER: None,
               LOSS2: "loss_stop", EXPIRY: "expiry_close"}
    async with factory() as s:
        for i, cls in classes.items():
            s.add(Agent(id=i, slug=f"agent-{i}", name=f"a{i}", conditions={}, events=[],
                        actions=[], order_class=cls))
        await s.commit()
    order_inflight._EPISODES.clear()
    order_inflight._LOCKS.clear()
    with patch("backend.api.database.async_session", factory), \
         patch.object(chase, "_async_session", factory):
        yield factory
    await engine.dispose()


class FakeBroker:
    """Order book, cancel and place at the chase seam."""

    def __init__(self):
        self.orders: dict = {}
        self.cancelled: list = []
        self.placed: list = []
        self.net = -50          # short 50: a BUY closes
        self.cancel_works = True
        self.fill_on_cancel = 0
        self.place_error = None

    def add(self, oid, **over):
        self.orders[oid] = dict(
            order_id=oid, status="OPEN", tradingsymbol=SYM, exchange="NFO",
            transaction_type="BUY", quantity=50, filled_quantity=0, price=10.0,
            trigger_price=0, order_type="LIMIT", product="NRML", tag=None, **over)
        return self.orders[oid]

    def status(self, account, order_id):
        return dict(self.orders.get(order_id) or {})

    def cancel(self, account, order_id, variety="regular", exchange=""):
        self.cancelled.append(order_id)
        if self.cancel_works:
            o = self.orders[order_id]
            o["status"] = "CANCELLED"
            o["filled_quantity"] += self.fill_on_cancel
            self.net += self.fill_on_cancel

    def place_order(self, **kw):
        if self.place_error:
            raise self.place_error
        self.placed.append(kw)
        return f"NEW{len(self.placed)}"

    def translate_qty(self, exchange, qty, lot):
        return qty


@pytest.fixture
def broker(db):
    fake = FakeBroker()

    async def _net(row):
        return fake.net

    with patch.object(chase, "_order_status", fake.status), \
         patch.object(chase, "_cancel_order", fake.cancel), \
         patch.object(chase, "_CH_CANCEL_CONFIRM_WAIT_S", 0), \
         patch.object(chase, "_lot_size_sync", lambda *a: 25), \
         patch.object(orders_leg_checks, "_read_net", _net), \
         patch.object(orders_leg_checks, "modify_refusal", AsyncMock(return_value=None)), \
         patch.object(order_takeover, "_cannot_place", lambda *a: None), \
         patch.object(order_takeover, "_audit", MagicMock()) as audit, \
         patch.object(order_inflight, "_log_skip", AsyncMock()), \
         patch.object(order_inflight, "_audit_skip", MagicMock()), \
         patch.object(order_inflight, "_alert_refused", AsyncMock()) as alert, \
         patch("backend.api.algo.order_events.write_event", AsyncMock()), \
         patch("backend.api.routes.orders_partial_fill.settle_ended_orders", AsyncMock()), \
         patch("backend.api.algo.fill_baseline.note_before_order", AsyncMock()), \
         patch("backend.api.algo.actions_preflight.run_preflight",
               AsyncMock(return_value={"ok": True, "blocked": []})) as preflight, \
         patch("backend.api.algo.agent_engine._symbol_exchange_open", return_value=True), \
         patch("backend.brokers.adapters.kite.get_lot_size", AsyncMock(return_value=25)), \
         patch.object(order_replace, "_alert", MagicMock()) as modify_alert:
        fake.alert, fake.audit, fake.preflight, fake.modify_alert = alert, audit, preflight, modify_alert
        yield fake


async def _row(db, **over):
    values = dict(account=ACCT, symbol=SYM, exchange="NFO", transaction_type="BUY",
                  quantity=50, status="OPEN", mode="live", engine="live", product="NRML",
                  agent_id=PROFIT, broker_order_id="TP1")
    values.update(over)
    async with db() as s:
        row = AlgoOrder(**values)
        s.add(row)
        await s.commit()
        return row


async def _get(db, row_id):
    async with db() as s:
        return (await s.execute(select(AlgoOrder).where(AlgoOrder.id == row_id))).scalar_one()


async def _claim(agent=_a(LOSS, "agent-1"), action="close_position", qty=50, **kw):
    return await claim_or_refuse(agent, action, ACCT, "NFO", SYM, "NRML", "BUY", qty, **kw)


# ── takeover ───────────────────────────────────────────────────────────────

@pytest.mark.parametrize("agent", [_a(LOSS, "x"), _a(EXPIRY, "y")])
async def test_clears_a_working_take_profit_then_places_the_remainder(db, broker, agent):
    row = await _row(db, agent_id=None, parent_order_id=999, engine="target")
    broker.add("TP1")
    action = "expiry_close" if agent.id == EXPIRY else "close_position"
    assert await _claim(agent, action) == 50
    assert broker.cancelled == ["TP1"]
    after = await _get(db, row.id)
    assert after.status == "CANCELLED" and order_takeover.TAKEN_MARKER in after.detail
    assert broker.audit.call_count == 1


async def test_partial_fill_during_cancel_shrinks_the_close(db, broker):
    await _row(db)
    broker.add("TP1")
    broker.fill_on_cancel = 25
    assert await _claim() == 25


async def test_fill_not_yet_in_positions_still_shrinks_the_close(db, broker):
    await _row(db)
    broker.add("TP1")

    def cancel(account, order_id, *a, **k):
        broker.orders[order_id].update(status="CANCELLED", filled_quantity=25)
    with patch.object(chase, "_cancel_order", cancel):
        assert await _claim() == 25


async def test_held_profit_close_is_cancelled_in_the_database(db, broker):
    row = await _row(db, status="HELD", broker_order_id="")
    assert await _claim() == 50
    assert (await _get(db, row.id)).status == "CANCELLED" and broker.cancelled == []


async def test_unconfirmed_cancel_places_nothing_and_alerts(db, broker):
    row = await _row(db)
    broker.add("TP1")
    broker.cancel_works = False
    assert await _claim() is False
    assert "not confirmed" in broker.alert.await_args.args[-1]
    assert (await _get(db, row.id)).status == "OPEN"


async def test_unreadable_position_cancels_nothing(db, broker):
    await _row(db)
    broker.add("TP1")
    broker.net = None
    assert await _claim() is False
    assert broker.cancelled == []


@pytest.mark.parametrize("over", [
    {"agent_id": OTHER}, {"agent_id": LOSS2}, {"agent_id": EXPIRY}, {"agent_id": None},
    {"status": "CANCEL_FAILED"}, {"transaction_type": "SELL"},
])
async def test_nothing_else_may_be_taken_over(db, broker, over):
    await _row(db)          # a takeable one beside it: still nothing is cancelled
    await _row(db, **{"broker_order_id": "X1", **over})
    broker.add("TP1")
    broker.add("X1")
    with patch.object(order_inflight, "_exp_verify_cancel_failed_leg",
                      AsyncMock(return_value=True)):
        assert await _claim() is False
    assert broker.cancelled == []


@pytest.mark.parametrize("agent,action", [
    (_a(OTHER, "loss-lookalike"), "close_position"), (_a(LOSS, "a"), "place_order"),
    (_a(PROFIT, "p"), "close_position"),
])
async def test_only_a_classed_agents_close_may_clear(db, broker, agent, action):
    await _row(db, parent_order_id=999, agent_id=None)
    broker.add("TP1")
    assert await _claim(agent, action) is False
    assert broker.cancelled == []


async def test_caller_that_would_not_place_cancels_nothing(db, broker):
    await _row(db)
    broker.add("TP1")
    assert await _claim(proceed=AsyncMock(return_value=False)) is False
    assert broker.cancelled == []


async def test_cleared_profit_close_is_not_staged_again(db, broker):
    await _row(db, status="HELD", broker_order_id="")
    assert await _claim() == 50
    assert await _claim(_a(PROFIT, "p")) is False


async def test_running_chase_is_ended_before_the_cancel(db, broker):
    row = await _row(db)
    broker.add("TP1")
    chase._ch_mark_chase_active(row.id)

    async def _end(row_id):
        assert broker.cancelled == [] and chase.is_order_killed(row_id)
        chase._ch_mark_chase_inactive(row_id)
    with patch.object(order_stop, "_wait_chase_ended", _end):
        assert await _claim() == 50
    assert not chase.is_chase_active(row.id)


async def test_chase_that_does_not_stop_places_nothing(db, broker):
    row = await _row(db)
    broker.add("TP1")
    chase._ch_mark_chase_active(row.id)
    try:
        with patch.object(order_stop, "_chase_stop_wait", lambda: 0):
            assert await _claim() is False
        assert broker.cancelled == []
    finally:
        chase._ch_mark_chase_inactive(row.id)


# ── modify as cancel plus new order ────────────────────────────────────────

async def _modify(broker, changes, order_id="TP1", agent=None):
    return await order_replace.replace_order(broker, ACCT, order_id, changes, agent=agent)


async def test_price_edit_replaces_on_the_same_row_and_tag(db, broker):
    row = await _row(db)
    broker.add("TP1")
    assert await _modify(broker, {"price": 11.0}) == "NEW1"
    assert broker.cancelled == ["TP1"]
    sent = broker.placed[0]
    assert (sent["quantity"], sent["price"], sent["tag"]) == (50, 11.0, f"rq-{row.id}")
    after = await _get(db, row.id)
    assert (after.status, after.broker_order_id) == ("OPEN", "NEW1")
    assert '"TP1"' in after.superseded_broker_order_ids_json
    assert "[KILL-INTENT]" not in after.detail
    assert await order_inflight.position_busy(ACCT, "NFO", SYM, "NRML") is not None


async def test_stop_order_price_edit_stays_a_stop_order(db, broker):
    await _row(db)
    broker.add("TP1").update(order_type="SL", trigger_price=9.5)
    await _modify(broker, {"price": 11.0})
    assert (broker.placed[0]["order_type"], broker.placed[0]["trigger_price"]) == ("SL", 9.5)


async def test_only_the_unfilled_quantity_is_placed(db, broker):
    row = await _row(db, filled_quantity=25)
    broker.add("TP1").update(filled_quantity=25)
    broker.net = -25
    await _modify(broker, {"price": 11.0})
    assert broker.placed[0]["quantity"] == 25
    assert (await _get(db, row.id)).quantity == 50


async def test_closing_quantity_is_capped_at_the_position(db, broker):
    await _row(db, intent="close")
    broker.add("TP1")
    broker.net = -25
    await _modify(broker, {"price": 11.0})
    assert broker.placed[0]["quantity"] == 25 and broker.placed[0]["intent"] == "close"


@pytest.mark.parametrize("case", ["cancel", "filled", "guard", "unreadable"])
async def test_nothing_is_placed_when(db, broker, case):
    await _row(db)
    order = broker.add("TP1")
    if case == "cancel":
        broker.cancel_works = False
    if case == "filled":
        broker.cancel = None

        def cancel(*a, **k):
            order.update(status="COMPLETE", filled_quantity=50)
        patcher = patch.object(chase, "_cancel_order", cancel)
        patcher.start()
    if case == "guard":
        broker.preflight.return_value = {"blocked": [{"code": "QTY_FREEZE", "reason": "frozen"}]}
    if case == "unreadable":
        order["status"] = ""
    try:
        with pytest.raises(order_replace.Refused):
            await _modify(broker, {"price": 11.0})
    finally:
        if case == "filled":
            patcher.stop()
    assert broker.placed == []
    if case in ("guard", "unreadable"):
        assert order["status"] in ("OPEN", "") and not broker.cancelled


async def test_rejected_replacement_says_nothing_is_working(db, broker):
    row = await _row(db)
    broker.add("TP1")
    broker.place_error = RuntimeError("margin")
    with pytest.raises(order_replace.Refused, match="Nothing is working"):
        await _modify(broker, {"price": 11.0})
    assert (await _get(db, row.id)).status == "CANCELLED"
    assert broker.modify_alert.call_count == 1


async def test_timed_out_replacement_keeps_holding_the_contract(db, broker):
    row = await _row(db)
    broker.add("TP1")
    broker.place_error = TimeoutError("slow")
    with pytest.raises(order_replace.Refused, match="may or may not"):
        await _modify(broker, {"price": 11.0})
    assert (await _get(db, row.id)).status == "CANCEL_FAILED"


@pytest.mark.parametrize("agent", [_a(LOSS, "l"), _a(OTHER, "o")])
async def test_agent_may_not_modify_anothers_order(db, broker, agent):
    await _row(db)
    broker.add("TP1")
    with pytest.raises(order_replace.Refused, match="does not belong"):
        await _modify(broker, {"price": 11.0}, agent=agent)
    assert broker.cancelled == [] and broker.placed == []


async def test_order_without_a_row_is_replaced_from_broker_fields(db, broker):
    broker.add("EXT1").update(tag="mine")
    assert await _modify(broker, {"quantity": 25}, order_id="EXT1") == "NEW1"
    assert (broker.placed[0]["quantity"], broker.placed[0]["tag"]) == (25, "mine")


async def test_seeded_agents_carry_their_class():
    from backend.api.algo.agent_engine_specs import BUILTIN_AGENTS
    by = {a["slug"]: a for a in BUILTIN_AGENTS}
    assert by["exit-tp-short-option"]["order_class"] == "profit_booking"
    assert by["loss-pos-total-auto-close"]["order_class"] == "loss_stop"
    assert by["expiry-close-cycles"]["order_class"] == "expiry_close"
    for a in BUILTIN_AGENTS:
        if a.get("order_class") in order_takeover.PRIORITY_CLASSES:
            assert a["run_priority"] < by["exit-tp-short-option"]["run_priority"]


async def test_mcx_quantity_goes_to_the_broker_in_lots_and_non_multiple_is_refused(db, broker):
    broker.add("TP1").update(quantity=2, exchange="MCX", tradingsymbol="CRUDEOIL27JANFUT")
    broker.translate_qty = lambda exchange, qty, lot: qty // lot
    with patch("backend.brokers.adapters.kite.get_lot_size", AsyncMock(return_value=100)), \
         patch.object(chase, "_lot_size_sync", return_value=100), \
         patch.object(chase, "_ch_mcx_lots_broker", return_value=True):
        with pytest.raises(ValueError, match="lot-multiple"):
            await _modify(broker, {"quantity": 150})
        assert broker.cancelled == []
        await _modify(broker, {"quantity": 200})
    assert broker.placed[0]["quantity"] == 2


async def test_agent_replaces_its_own_order_by_either_id_key(db, broker):
    from backend.api.algo import actions_live
    await _row(db)
    broker.add("TP1")
    with patch("backend.brokers.get_broker", return_value=broker):
        await actions_live._action_live_modify_order(
            _a(PROFIT, "p"), {}, {"account": ACCT, "order_id": "TP1", "new_price": 11.0})
    assert broker.placed[0]["price"] == 11.0


@pytest.mark.parametrize("fails", [False, True])
async def test_modify_route_returns_the_new_id_or_400(fails):
    from litestar.exceptions import HTTPException
    from backend.api.routes import orders
    from backend.api.schemas import ModifyOrderRequest
    replace = AsyncMock(return_value="NEW9")
    if fails:
        replace.side_effect = order_replace.Refused("cancel not confirmed")
    request = SimpleNamespace(state=SimpleNamespace(is_demo=False))
    with patch.object(orders, "is_admin_request", return_value=True), \
         patch.object(orders, "_refuse_broker_mutation_on_dev", lambda w: None), \
         patch.object(orders, "_broker_for", return_value=MagicMock()), \
         patch.object(orders, "invalidate"), \
         patch.object(order_replace, "replace_order", replace), \
         patch("backend.api.routes.orders_leg_checks.modify_refusal", AsyncMock(return_value=None)):
        call = orders.OrdersController.modify_order.fn(
            None, "OID1", ModifyOrderRequest(account=ACCT, price=5.0), request)
        if fails:
            with pytest.raises(HTTPException) as e:
                await call
            assert e.value.status_code == 400 and "not confirmed" in e.value.detail
        else:
            assert (await call).order_id == "NEW9"
    assert replace.await_args.args[2:] == ("OID1", {"price": 5.0}, "regular")


async def test_agent_cancel_is_limited_to_its_own_orders(db, broker):
    from backend.api.algo import actions_live
    await _row(db, agent_id=PROFIT)
    await _row(db, agent_id=None, broker_order_id="M1")
    sdk = MagicMock(account=ACCT)
    sdk.orders.return_value = [{"order_id": o, "status": "OPEN"} for o in ("TP1", "M1", "EXT")]
    with patch("backend.brokers.registry.all_brokers", return_value=[sdk]), \
         patch("backend.brokers.get_broker", return_value=sdk):
        with pytest.raises(order_replace.Refused):
            await actions_live._action_live_cancel_order(
                _a(PROFIT, "p"), {}, {"account": ACCT, "order_id": "M1"})
        await actions_live._action_live_cancel_all_orders(
            _a(PROFIT, "p"), {}, {"scope": "account", "account": ACCT})
    assert [c.args[0] for c in sdk.cancel_order.call_args_list] == ["TP1"]


# ── races and ambiguous answers ────────────────────────────────────────────

async def test_fills_during_preflight_shrink_the_replacement(db, broker):
    await _row(db)
    broker.add("TP1")

    async def preflight(*a, **k):
        broker.orders["TP1"]["filled_quantity"] = 25
        return {"blocked": []}
    broker.preflight.side_effect = preflight
    await _modify(broker, {"price": 11.0})
    assert broker.placed[0]["quantity"] == 25


@pytest.mark.parametrize("error,status", [
    (ConnectionError("connection reset"), "CANCEL_FAILED"),
    (RuntimeError("read timed out"), "CANCEL_FAILED"),
    (RuntimeError("Insufficient funds"), "CANCELLED"),
])
async def test_only_a_real_refusal_ends_the_row(db, broker, error, status):
    row = await _row(db)
    broker.add("TP1")
    broker.place_error = error
    with pytest.raises(order_replace.Refused):
        await _modify(broker, {"price": 11.0})
    assert (await _get(db, row.id)).status == status


async def test_halt_deferred_take_profit_is_cancelled_in_the_database(db, broker):
    from backend.api.routes.orders_place import _TP_HALT_DEFER_MARKER
    row = await _row(db, broker_order_id=None, parent_order_id=999, agent_id=None,
                     engine="target", detail=f"tp · {_TP_HALT_DEFER_MARKER}")
    assert await _claim() == 50
    assert (await _get(db, row.id)).status == "CANCELLED" and broker.cancelled == []


async def test_late_terminal_write_for_a_replaced_order_is_ignored(db, broker):
    from backend.api.algo import chase_terminal
    row = await _row(db)
    broker.add("TP1")
    new_id = await _modify(broker, {"price": 11.0})
    await chase_terminal._chase_terminal_update_db(row.id, "TP1", "chase_cancelled", 1, None, "x")
    after = await _get(db, row.id)
    assert (after.status, after.broker_order_id) == ("OPEN", new_id)


async def test_price_edit_on_a_take_profit_is_a_close_capped_at_the_position(db, broker):
    await _row(db, agent_id=None, parent_order_id=999, engine="target")
    broker.add("TP1")
    broker.net = -25
    await _modify(broker, {"price": 11.0})
    assert broker.placed[0]["quantity"] == 25
    assert broker.preflight.await_args.args[1]["intent"] == "close"


async def test_stop_order_in_another_brokers_words_is_recognised(db, broker):
    await _row(db)
    broker.add("TP1").update(order_type="STOP_LOSS", trigger_price=9.0, exchange="")
    await _modify(broker, {"price": 11.0})
    assert broker.placed[0]["order_type"] == "SL" and broker.placed[0]["exchange"] == "NFO"


async def test_a_new_reason_alerts_again_for_the_same_holder(db, broker):
    await _row(db)
    broker.add("TP1")
    broker.cancel_works = False
    with patch.object(order_takeover, "_cannot_place", lambda *a: "NFO is closed"):
        assert await _claim() is False
    assert await _claim() is False
    assert broker.alert.await_count == 2


async def test_chase_stop_wait_outlasts_the_longest_interval():
    with patch("backend.api.algo.chase_tiers.tier_numbers",
               return_value={"interval_seconds": 120}):
        assert order_stop._chase_stop_wait() >= 150


async def _chase_that_stops(db, row_id):
    """A running chase: on the kill it writes CANCELLED and ends."""
    import asyncio
    chase._ch_mark_chase_active(row_id)

    async def run():
        while not chase.is_order_killed(row_id):
            await asyncio.sleep(0.01)
        async with db() as s:
            (await s.get(AlgoOrder, row_id)).status = "CANCELLED"
            await s.commit()
        chase._ch_mark_chase_inactive(row_id)
    return asyncio.create_task(run())


@pytest.mark.parametrize("error,status,new_id", [
    (None, "OPEN", "NEW1"), (ConnectionError("reset"), "CANCEL_FAILED", "")])
async def test_modify_with_a_running_chase_keeps_one_order_and_the_claim(
        db, broker, error, status, new_id):
    row = await _row(db)
    broker.add("TP1")
    broker.place_error = error
    task = await _chase_that_stops(db, row.id)
    try:
        if error:
            with pytest.raises(order_replace.Refused):
                await _modify(broker, {"price": 11.0})
        else:
            await _modify(broker, {"price": 11.0})
    finally:
        await task
    after = await _get(db, row.id)
    assert (after.status, after.broker_order_id) == (status, new_id)
    assert len(broker.placed) == (0 if error else 1)
    assert not chase.is_chase_active(row.id)
    holder = await order_inflight.position_busy(ACCT, "NFO", SYM, "NRML")
    assert holder is not None


async def test_a_fill_recorded_on_the_row_during_preflight_counts_once(db, broker):
    row = await _row(db)
    broker.add("TP1")

    async def preflight(*a, **k):
        broker.orders["TP1"]["filled_quantity"] = 25
        async with db() as s:
            (await s.get(AlgoOrder, row.id)).filled_quantity = 25
            await s.commit()
        return {"blocked": []}
    broker.preflight.side_effect = preflight
    await _modify(broker, {"price": 11.0})
    after = await _get(db, row.id)
    assert (broker.placed[0]["quantity"], after.filled_quantity, after.quantity) == (25, 25, 50)


async def test_a_refused_modify_leaves_a_running_chase_marked(db, broker):
    row = await _row(db)
    broker.add("TP1")
    broker.preflight.return_value = {"blocked": [{"code": "X", "reason": "no"}]}
    chase._ch_mark_chase_active(row.id)
    try:
        with pytest.raises(order_replace.Refused):
            await _modify(broker, {"price": 11.0})
        assert chase.is_chase_active(row.id)
    finally:
        chase._ch_mark_chase_inactive(row.id)


async def test_tag_recovery_skips_the_replaced_order_and_waits_for_the_new_one():
    from datetime import datetime, timedelta, timezone
    from backend.api.routes import orders_no_id_guard as guard
    now = datetime.now(timezone.utc)
    row = SimpleNamespace(
        id=7, symbol=SYM, transaction_type="BUY", basket_tag=None, account=ACCT,
        detail=guard.REPLACEMENT_UNCONFIRMED, created_at=now - timedelta(hours=1),
        updated_at=now, superseded_broker_order_ids_json='["TP1"]')
    assert guard.no_id_row_must_wait(row)

    def entry(oid):
        return SimpleNamespace(order_id=oid, tag="rq-7", tradingsymbol=SYM,
                               transaction_type="BUY")
    book = SimpleNamespace(rows=[entry("TP1"), entry("NEW1")])
    with patch.object(guard, "_fetch_book", AsyncMock(return_value=book)):
        assert await guard.find_order_id_by_tag(row) == (True, "NEW1")


# ── variety, cancelled statuses, alerts ────────────────────────────────────

@pytest.mark.parametrize("old,is_open,new", [
    ("regular", True, "regular"), ("regular", False, None),
    ("amo", True, "regular"), ("amo", False, "amo")])
async def test_replacement_variety_follows_the_market(db, broker, old, is_open, new):
    await _row(db)
    broker.add("TP1").update(variety=old)
    seen = []

    def cancel(account, order_id, variety="regular", exchange=""):
        seen.append(variety)
        broker.cancel(account, order_id, variety, exchange)
    with patch.object(chase, "_cancel_order", cancel), \
         patch("backend.api.algo.agent_engine._symbol_exchange_open", return_value=is_open):
        if new is None:
            with pytest.raises(order_replace.Refused, match="closed"):
                await _modify(broker, {"price": 11.0})
            assert seen == [] and broker.placed == []
            return
        await _modify(broker, {"price": 11.0})
    assert seen == [old] and broker.placed[0]["variety"] == new


@pytest.mark.parametrize("variety", ["co", "iceberg", "auction"])
async def test_other_varieties_are_refused_before_the_cancel(db, broker, variety):
    await _row(db)
    broker.add("TP1").update(variety=variety)
    with pytest.raises(order_replace.Refused, match="nothing was changed"):
        await _modify(broker, {"price": 11.0})
    assert broker.cancelled == [] and broker.placed == []


@pytest.mark.parametrize("status", ["CANCELLED", "CANCELLED AMO", "CANCELED"])
async def test_cancelled_variants_are_terminal(status):
    assert order_stop.is_terminal({"status": status})
    assert not order_stop.is_terminal({"status": "CANCEL PENDING"})


async def test_a_cancel_reported_as_cancelled_amo_confirms(db, broker):
    await _row(db)
    broker.add("TP1").update(variety="amo")

    def cancel(account, order_id, *a, **k):
        broker.orders[order_id]["status"] = "CANCELLED AMO"
    with patch.object(chase, "_cancel_order", cancel):
        await _modify(broker, {"price": 11.0})
    assert len(broker.placed) == 1


@pytest.mark.parametrize("status", ["FILLED", "REJECTED"])
async def test_a_finished_row_cannot_be_modified(db, broker, status):
    await _row(db, status=status)
    broker.add("TP1")
    with pytest.raises(order_replace.Refused, match=status):
        await _modify(broker, {"price": 11.0})
    assert broker.cancelled == [] and broker.placed == []


async def test_an_unconfirmed_modify_alerts(db, broker):
    await _row(db)
    broker.add("TP1")
    broker.cancel_works = False
    with pytest.raises(order_replace.Refused, match="not confirmed"):
        await _modify(broker, {"price": 11.0})
    assert broker.placed == [] and "not confirmed" in broker.modify_alert.call_args.args[-1]


class Died(BaseException):
    """The process going away: no handler runs."""


def _dies_at(target):
    real = chase._run

    async def run(fn, *args):
        if fn is target:
            raise Died()
        return await real(fn, *args)
    return patch.object(chase, "_run", run)


async def test_death_in_the_cancel_is_alerted_at_startup_once(db, broker):
    row = await _row(db)
    broker.add("TP1")
    with _dies_at(chase._cancel_order), pytest.raises(Died):
        await _modify(broker, {"price": 11.0})
    for _ in range(2):
        await order_replace.alert_interrupted_modifies(db)
    assert broker.modify_alert.call_count == 1
    assert "may or may not have been cancelled" in broker.modify_alert.call_args.args[-1]
    assert (await _get(db, row.id)).broker_order_id == "TP1"


async def test_death_after_the_new_order_is_sent_keeps_the_contract_held(db, broker):
    row = await _row(db)
    broker.add("TP1")

    async def die(*a, **k):
        raise Died()
    with patch.object(order_replace, "_write_row", die), pytest.raises(Died):
        await _modify(broker, {"price": 11.0})
    assert len(broker.placed) == 1
    await order_replace.alert_interrupted_modifies(db)
    after = await _get(db, row.id)
    assert (after.status, after.broker_order_id) == ("CANCEL_FAILED", "")
    assert order_replace.REPLACEMENT_UNCONFIRMED in after.detail
    assert order_replace.PENDING_MARKER not in after.detail
    assert await order_inflight.position_busy(ACCT, "NFO", SYM, "NRML") is not None


@pytest.mark.parametrize("ending", ["unconfirmed", "complete", "refused"])
async def test_a_modify_that_ends_leaves_no_marker(db, broker, ending):
    row = await _row(db)
    broker.add("TP1")
    if ending == "unconfirmed":
        broker.cancel_works = False
    if ending == "refused":
        broker.place_error = RuntimeError("Insufficient funds")

    def filled(account, order_id, *a, **k):
        broker.orders[order_id]["status"] = "COMPLETE"
    cancel = filled if ending == "complete" else broker.cancel
    with patch.object(chase, "_cancel_order", cancel), pytest.raises(order_replace.Refused):
        await _modify(broker, {"price": 11.0})
    assert order_replace.PENDING_MARKER not in ((await _get(db, row.id)).detail or "")


async def test_the_marker_survives_a_long_detail_and_a_partial_fill_write(db, broker):
    row = await _row(db, detail="x" * 260)
    await order_replace._set_pending(row.id, True)
    await chase._record_partial_fill(row.id, 25, 10.0, 50)
    assert (await _get(db, row.id)).detail.startswith(order_replace.PENDING_MARKER)
    async with db() as s:
        r = await s.get(AlgoOrder, row.id)
        r.detail = r.detail[:200]
        await s.commit()
    await order_replace.alert_interrupted_modifies(db)
    assert broker.modify_alert.call_count == 1


async def test_an_amo_order_cancelled_later_maps_to_cancelled():
    from backend.shared import order_limits as ol
    assert ol.BROKER_TO_ALGO_STATUS["CANCELLED AMO"] == "CANCELLED"
    assert "CANCELLED AMO" in chase._CH_CONFIRMED_GONE_STATUSES


async def test_a_finished_modify_leaves_no_pending_marker(db, broker):
    row = await _row(db)
    broker.add("TP1")
    await _modify(broker, {"price": 11.0})
    assert order_replace.PENDING_MARKER not in (await _get(db, row.id)).detail


async def test_startup_recovery_checks_for_interrupted_modifies():
    import inspect
    from backend.api.background_tasks import order_tasks
    assert "await alert_interrupted_modifies(async_session)" in inspect.getsource(
        order_tasks.recover_live_chases)


@pytest.mark.parametrize("error,status,new_id", [
    (None, "OPEN", "NEW1"), (ConnectionError("reset"), "CANCEL_FAILED", "")])
async def test_the_recorded_outcome_needs_no_second_write_to_drop_the_marker(
        db, broker, error, status, new_id):
    row = await _row(db)
    broker.add("TP1")
    broker.place_error = error

    async def die(*a, **k):
        raise Died()
    with patch.object(order_replace, "_clear_pending", die), pytest.raises(Died):
        await _modify(broker, {"price": 11.0})
    broker.modify_alert.reset_mock()
    await order_replace.alert_interrupted_modifies(db)
    broker.modify_alert.assert_not_called()
    after = await _get(db, row.id)
    assert (after.status, after.broker_order_id) == (status, new_id)
