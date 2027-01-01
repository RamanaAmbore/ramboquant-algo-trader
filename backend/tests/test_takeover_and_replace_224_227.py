"""#224 takeover of profit-booking orders.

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

from backend.api.algo import chase, order_inflight, order_stop, order_takeover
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
         patch("backend.brokers.adapters.kite.get_lot_size", AsyncMock(return_value=25)):
        fake.alert, fake.audit, fake.preflight = alert, audit, preflight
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


async def test_seeded_agents_carry_their_class():
    from backend.api.algo.agent_engine_specs import BUILTIN_AGENTS
    by = {a["slug"]: a for a in BUILTIN_AGENTS}
    assert by["exit-tp-short-option"]["order_class"] == "profit_booking"
    assert by["loss-pos-total-auto-close"]["order_class"] == "loss_stop"
    assert by["expiry-close-cycles"]["order_class"] == "expiry_close"
    for a in BUILTIN_AGENTS:
        if a.get("order_class") in order_takeover.PRIORITY_CLASSES:
            assert a["run_priority"] < by["exit-tp-short-option"]["run_priority"]


async def test_halt_deferred_take_profit_is_cancelled_in_the_database(db, broker):
    from backend.api.routes.orders_place import _TP_HALT_DEFER_MARKER
    row = await _row(db, broker_order_id=None, parent_order_id=999, agent_id=None,
                     engine="target", detail=f"tp · {_TP_HALT_DEFER_MARKER}")
    assert await _claim() == 50
    assert (await _get(db, row.id)).status == "CANCELLED" and broker.cancelled == []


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
