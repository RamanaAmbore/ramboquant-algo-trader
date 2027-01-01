"""#192 remainder: the ticket does not cap a verified close, an agent cancel
persists the kill intent, and fills of a still-open order count in the cap."""
from contextlib import ExitStack
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from litestar.exceptions import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from backend.api.algo import actions_live, actions_live_chase_stop as stop, chase
from backend.api.algo.strategy_open_fills import unbooked_fill_notional
from backend.api.models import AlgoOrder, Strategy, StrategyLot
from backend.api.routes import orders_place as op
from backend.tests.test_order_path_gaps_192 import (
    _env, _kwargs, _World,
    _clean_registries,  # noqa: F401 - autouse fixture
)

@pytest.fixture(autouse=True)
def _agent_owns_every_order():
    """#224 ownership is covered in test_takeover_and_replace_224_227."""
    class _All(set):
        def __contains__(self, item):
            return True
    with patch("backend.api.algo.order_replace.require_owner", AsyncMock()), \
         patch("backend.api.algo.actions_live.own_order_ids", AsyncMock(return_value=_All())):
        yield

ACCT = "TEST001"


# ── ticket: strategy cap on a close ──────────────────────────────────────────

async def _full(*_a):
    return (1000.0, 0.0)                       # no room for any opening order


def _strategy_order(**kw):
    return _kwargs(strategy_id=7, **kw)


def _close_order(**kw):
    return _strategy_order(intent="close", side="SELL", **kw)


@pytest.mark.asyncio
async def test_verified_close_ticket_is_not_capped():
    world = _World(_env(strategy_cap=_full, net=75))
    await world.ticket(**_close_order())
    assert world.broker.place_order.call_count == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("env,order", [
    ({"unreadable": True}, _close_order()),        # claim could not be verified
    ({"net": 75}, _close_order(exchange="NSE", tradingsymbol="INFY",
                               quantity=20)),      # equity claim, never verified
    ({"net": 0}, _strategy_order(side="BUY")),     # opening order
])
async def test_unverified_or_opening_ticket_is_still_capped(env, order):
    world = _World(_env(strategy_cap=_full, **env))
    with pytest.raises(HTTPException) as err:
        await world.ticket(**order)
    assert "Capacity cap" in str(err.value.detail)
    assert world.broker.place_order.call_count == 0


# ── fills of a still-open order ──────────────────────────────────────────────

def _order(oid, **kw):
    d = dict(id=oid, account=ACCT, symbol="SYM", exchange="NFO", transaction_type="BUY",
             quantity=100, filled_quantity=40, fill_price=10, mode="live",
             engine="live", status="OPEN", strategy_id=7)
    d.update(kw)
    return AlgoOrder(**d)


def _lot(order_id, qty, **kw):
    d = dict(strategy_id=7, open_order_id=order_id, account=ACCT, symbol="OTHER",
             exchange="NFO", side="B", qty=qty, remaining_qty=qty, open_price=10,
             opened_at=datetime.now(timezone.utc))
    d.update(kw)
    return StrategyLot(**d)


async def _in_db(rows, fn):
    engine = create_async_engine("sqlite+aiosqlite://")
    tables = [m.__table__ for m in (Strategy, AlgoOrder, StrategyLot)]
    async with engine.begin() as conn:
        for table in tables:
            await conn.run_sync(table.create)
    try:
        async with AsyncSession(engine) as s:
            s.add_all(rows)
            await s.flush()
            return await fn(s)
    finally:
        await engine.dispose()


async def _unbooked(*rows):
    return await _in_db(list(rows), lambda s: unbooked_fill_notional(s, 7))


@pytest.mark.asyncio
async def test_filled_part_of_an_open_order_counts():
    assert await _unbooked(_order(1)) == 400.0
    assert await _unbooked(_order(1, status="CANCEL_FAILED")) == 400.0
    assert await _unbooked(_order(1, fill_price=None, current_limit=11)) == 440.0


@pytest.mark.asyncio
@pytest.mark.parametrize("change", [
    {"status": "FILLED"}, {"status": "CANCELLED"}, {"status": "UNFILLED"}, {"mode": "paper"},
    {"filled_quantity": 0}, {"intent": "close"}, {"strategy_id": 8},
])
async def test_ended_paper_unfilled_and_closing_orders_do_not_count(change):
    assert await _unbooked(_order(1, **change)) == 0.0


@pytest.mark.asyncio
async def test_a_booked_quantity_is_not_counted_twice():
    assert await _unbooked(_order(1), _lot(1, 30)) == 100.0


@pytest.mark.asyncio
async def test_an_order_against_an_open_lot_is_a_close():
    held = _lot(None, 40, symbol="SYM", side="B")
    assert await _unbooked(_order(1, transaction_type="SELL"), held) == 0.0


@pytest.mark.asyncio
async def test_cap_open_notional_includes_the_open_fill():
    strategy = Strategy(id=7, slug="s", name="s", capacity_cap_inr=10000)
    got = await _in_db([strategy, _order(1), _lot(None, 5)],
                       lambda s: op._opp_load_strategy_cap(s, 7, ACCT, "SYM", "BUY"))
    assert got == (10000.0, 450.0)


@pytest.mark.asyncio
@pytest.mark.parametrize("filled,refused", [(0, False), (40, True)])
async def test_modify_counts_the_orders_own_fill_once(filled, refused):
    from backend.api.routes import orders_leg_checks as lc
    strategy = Strategy(id=7, slug="s", name="s", capacity_cap_inr=900)
    row = _order(1, filled_quantity=filled)

    async def check(s):
        session = AsyncMock()
        session.__aenter__.return_value = s
        with patch("backend.api.database.async_session", return_value=session):
            # 60 unfilled at 10 = 600 fits 900; with the 400 already filled it does not.
            return await lc._modify_capacity(row, "BUY", 60, 10.0)
    why = await _in_db([strategy, row], check)
    assert ("Capacity cap" in (why or "")) is refused


# ── agent cancel persists the kill ───────────────────────────────────────────

class _Agent:
    id, slug = 1, "a"


def _stop_env(st, rows, persisted, active=True):
    async def persist(row_id):
        persisted.append(row_id)
        return True
    session = AsyncMock()
    session.__aenter__.return_value = session
    session.execute.return_value = MagicMock()
    for target, name, kw in (
        (stop, "_rows", dict(new=AsyncMock(return_value=rows))),
        (chase, "is_chase_active", dict(return_value=active)),
        (chase, "mark_order_killed", dict()),
        (chase, "mark_killed", dict()),
    ):
        st.enter_context(patch.object(target, name, **kw))
    st.enter_context(patch("backend.api.algo.kill_intent.persist_kill_intent", persist))
    st.enter_context(patch("backend.api.database.async_session", return_value=session))


def _row(broker_order_id="OID1"):
    return SimpleNamespace(id=5, symbol="SYM", transaction_type="BUY",
                           broker_order_id=broker_order_id)


@pytest.mark.asyncio
@pytest.mark.parametrize("row,active,fails,expected", [
    (_row(), True, False, [5]),
    (_row(), True, True, [5]),            # broker cancel failed: still persisted
    (_row("NEW2"), False, True, [5]),     # id already replaced by the chase
    (_row(), False, False, []),           # no chase to resume
])
async def test_agent_cancel_persists_kill_intent(row, active, fails, expected):
    persisted: list = []
    broker = MagicMock()
    if fails:
        broker.cancel_order.side_effect = RuntimeError("down")
    with ExitStack() as st:
        _stop_env(st, [row], persisted, active)
        st.enter_context(patch("backend.brokers.get_broker", return_value=broker))
        call = actions_live._action_live_cancel_order(
            _Agent(), {}, {"account": ACCT, "broker_order_id": "OID1"})
        if fails:
            with pytest.raises(RuntimeError):
                await call
        else:
            await call
    assert persisted == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("listing_fails", [False, True])
async def test_agent_cancel_all_persists_kill_intent(listing_fails):
    import asyncio
    persisted: list = []
    broker = MagicMock(account=ACCT)
    broker.orders.return_value = []
    if listing_fails:
        broker.orders.side_effect = RuntimeError("down")
    with ExitStack() as st:
        _stop_env(st, [_row()], persisted)
        await actions_live._al_cancel_broker_orders(
            broker, "", asyncio.get_running_loop())
    assert persisted == [5]
