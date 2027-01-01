"""#211: a part-filled order that ends without a full fill gets its lot booked,
and every filled quantity is booked exactly once. Real rows on sqlite."""
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from backend.api.algo import chase
from backend.api.models import AlgoOrder, Strategy, StrategyLot


@pytest.fixture
async def db(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/lots.db")
    async with engine.begin() as conn:
        for model in (Strategy, AlgoOrder, StrategyLot):
            await conn.run_sync(model.__table__.create)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    with patch("backend.api.database.async_session", maker), \
         patch.object(chase, "_async_session", maker), \
         patch("backend.api.algo.fill_notify.notify_fills", AsyncMock()), \
         patch("backend.api.algo.entry_baseline.schedule_entry_baseline_capture"), \
         patch("backend.api.routes.orders._subscribe_filled_pairs", AsyncMock()), \
         patch("backend.api.routes.orders_close_guard.announce_fill"), \
         patch.object(chase, "notify_row_closed", create=True):
        yield maker
    await engine.dispose()


def _order(**kw):
    d = dict(id=1, account="TEST001", symbol="SYM", exchange="NFO", transaction_type="BUY",
             quantity=100, filled_quantity=0, mode="live", engine="live", status="OPEN",
             strategy_id=7, broker_order_id="B1")
    d.update(kw)
    return AlgoOrder(**d)


async def _add(db, *rows):
    async with db() as s:
        s.add_all(rows)
        await s.commit()


async def _lots(db):
    async with db() as s:
        return list((await s.execute(select(StrategyLot).order_by(StrategyLot.id))).scalars())


async def _terminal(outcome="chase_cancelled", price=None):
    from backend.api.algo.chase_terminal import _chase_terminal_update_db
    await _chase_terminal_update_db(1, "B1", outcome, 1, price, None)


async def _partial(cum, price=10.0, total=100):
    await chase._record_partial_fill(1, cum, price, total)


def _truth(status="CANCELLED", filled=30, price=10.0, **kw):
    from backend.api.routes.orders_helpers import OrderTruth
    return OrderTruth(available=True, algo_status=status, average_price=price,
                      filled_quantity=filled, **kw)


async def _reconcile(truth):
    from backend.api.routes.orders_helpers import apply_order_truth
    await apply_order_truth(1, truth)


async def _set_status(db, status):
    async with db() as s:
        row = await s.get(AlgoOrder, 1)
        row.status = status
        await s.commit()


# ── the defect ───────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_part_filled_chase_then_cancelled_books_the_lot(db):
    await _add(db, _order())
    await _partial(30)
    await _terminal()
    assert [lot.qty for lot in await _lots(db)] == [30]


@pytest.mark.asyncio
async def test_part_filled_then_cancelled_by_reconcile_books_the_lot(db):
    await _add(db, _order())
    await _partial(30)
    await _reconcile(_truth())
    assert [lot.qty for lot in await _lots(db)] == [30]


@pytest.mark.asyncio
async def test_agent_cancel_written_first_is_still_booked(db):
    await _add(db, _order())
    await _partial(30)
    await _set_status(db, "CANCELLED")
    await _terminal()
    await _reconcile(_truth())
    assert [lot.qty for lot in await _lots(db)] == [30]


# ── exactly once ─────────────────────────────────────────────────────────────

def _postback(status="CANCELLED"):
    from backend.api.routes.orders_postback import _sync_algo_order_rows
    return _sync_algo_order_rows(broker_id="dhan", order_id="B1", status=status,
                                 price=10.0, status_message="", qty=100)


async def _sweep():
    from backend.api.routes.orders_partial_fill import sweep_unbooked_fills
    return await sweep_unbooked_fills()


async def _open_qty(db, side="B"):
    return sum(lot.remaining_qty for lot in await _lots(db) if lot.side == side)


@pytest.mark.asyncio
async def test_terminal_postback_reconcile_and_sweep_book_once(db):
    await _add(db, _order())
    await _partial(30)
    await _terminal()
    await _terminal()
    await _postback()
    await _reconcile(_truth())
    await _reconcile(_truth())
    assert await _sweep() == 0
    assert [lot.qty for lot in await _lots(db)] == [30]


@pytest.mark.asyncio
async def test_late_fill_after_the_cancel_books_only_the_difference(db):
    await _add(db, _order())
    await _partial(30, price=10.0)
    await _set_status(db, "CANCELLED")
    await _terminal()
    await _partial(50, price=12.0)          # chase saw 20 more after the cancel
    await _terminal()
    lots = await _lots(db)
    assert [lot.qty for lot in lots] == [30, 20]
    assert [float(lot.open_price) for lot in lots] == [10.0, 15.0]


@pytest.mark.asyncio
async def test_partial_cancel_then_late_filled_totals_the_order_quantity(db):
    await _add(db, _order())
    await _partial(30, price=10.0)
    await _terminal()
    await _reconcile(_truth(status="FILLED", filled=100, price=13.0))
    await _sweep()
    lots = await _lots(db)
    assert [lot.qty for lot in lots] == [30, 70]
    total = sum(lot.qty * float(lot.open_price) for lot in lots)
    assert total == pytest.approx(1300.0)


@pytest.mark.asyncio
async def test_replaced_order_total_counts_both_orders(db):
    # 30 filled on the first order; the replacement for 70 fills 20, unseen.
    await _add(db, _order(filled_quantity=30, fill_price=10, broker_order_id="B2",
                          superseded_broker_order_ids_json='["B1"]'))
    await _reconcile(_truth(filled=20, order_quantity=70))
    await _reconcile(_truth(filled=20, order_quantity=70))
    assert await _open_qty(db) == 50


@pytest.mark.asyncio
async def test_restart_with_a_partial_open_then_completion(db):
    await _add(db, _order())
    await _partial(30)
    assert await _sweep() == 0 and await _lots(db) == []   # still resting
    await _partial(30)                                      # recovery re-reads it
    await _terminal("chase_fill", price=11.0)
    await _postback("TRADED")
    await _sweep()
    assert await _open_qty(db) == 100 and len(await _lots(db)) == 1


@pytest.mark.asyncio
async def test_part_filled_close_is_consumed_once_and_never_opens(db):
    now = datetime.now(timezone.utc)
    await _add(db, _order(transaction_type="SELL"), StrategyLot(
        strategy_id=7, account="TEST001", symbol="SYM", exchange="NFO", side="B",
        qty=30, remaining_qty=30, open_price=8, realized_pnl=0, opened_at=now))
    await _partial(30)
    await _terminal()
    await _reconcile(_truth())
    assert await _open_qty(db) == 0
    await _partial(40)                       # the close traded more than the lot held
    await _sweep()
    assert await _open_qty(db, "S") == 0 and len(await _lots(db)) == 1


@pytest.mark.asyncio
async def test_failed_ledger_write_leaves_nothing_and_is_retried(db):
    from backend.api.algo import lot_ledger
    real = lot_ledger.record_fill

    async def _write_then_fail(session, **kw):
        await real(session, **kw)
        raise RuntimeError("db gone")

    await _add(db, _order())
    await _partial(30)
    with patch.object(lot_ledger, "record_fill", _write_then_fail):
        await _terminal()
    assert await _lots(db) == []
    assert await _sweep() == 1
    assert await _sweep() == 0
    assert [lot.qty for lot in await _lots(db)] == [30]


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["OPEN", "HELD", "CANCEL_FAILED"])
async def test_a_row_that_can_still_fill_is_not_booked(db, status):
    await _add(db, _order(status=status, filled_quantity=30, fill_price=10))
    assert await _sweep() == 0 and await _lots(db) == []


@pytest.mark.asyncio
async def test_paper_rows_never_reach_the_live_ledger(db):
    await _add(db, _order(mode="paper", status="CANCELLED", filled_quantity=30, fill_price=10))
    assert await _sweep() == 0 and await _lots(db) == []


# ── operator and agent cancel ────────────────────────────────────────────────

def _snapshot(filled=30, status="OPEN"):
    return AsyncMock(return_value={"B1": {"status": status, "average_price": 10.0,
                                          "filled_quantity": filled, "quantity": 100}})


@pytest.mark.asyncio
async def test_agent_cancel_books_a_fill_nothing_had_recorded(db):
    from backend.api.algo import actions_live
    await _add(db, _order())
    with patch("backend.brokers.get_broker"), \
         patch.object(actions_live, "stop_chase_for_order", AsyncMock(return_value=[])), \
         patch("backend.api.routes.orders_helpers._broker_order_snapshot", _snapshot()):
        await actions_live._action_live_cancel_order(
            SimpleNamespace(slug="a"), {},
            {"account": "TEST001", "broker_order_id": "B1"})
    assert [lot.qty for lot in await _lots(db)] == [30]
    await _reconcile(_truth())
    assert await _sweep() == 0 and len(await _lots(db)) == 1


# ── rows older than the counter ──────────────────────────────────────────────

@pytest.mark.asyncio
async def test_backfill_marks_old_rows_once_and_leaves_new_rows(db):
    from sqlalchemy import text
    from backend.api.database_migrations import LEDGER_BOOKED_BACKFILL_SQL
    await _add(db,
               _order(id=1, status="FILLED", filled_quantity=100, fill_price=10),
               _order(id=2, status="OPEN", filled_quantity=30, fill_price=10),
               _order(id=3, status="CANCELLED", filled_quantity=30, fill_price=10))
    async with db() as s:
        await s.execute(text("UPDATE algo_orders SET ledger_booked_qty=NULL, "
                             "ledger_booked_value=NULL"))
        await s.commit()
    await _add(db, _order(id=4, status="CANCELLED", filled_quantity=30, fill_price=10))
    for _ in range(2):
        async with db() as s:
            await s.execute(text(LEDGER_BOOKED_BACKFILL_SQL))
            await s.commit()
    async with db() as s:
        booked = {i: (await s.get(AlgoOrder, i)).ledger_booked_qty for i in (1, 2, 3, 4)}
    assert booked == {1: 100, 2: 0, 3: 30, 4: 0}
    assert await _sweep() == 1                     # only the new ended row


@pytest.mark.asyncio
async def test_operator_kill_settle_books_a_fill_nothing_had_recorded(db):
    from backend.api.routes.orders_partial_fill import settle_ended_orders
    await _add(db, _order(status="CANCELLED"))
    with patch("backend.api.routes.orders_helpers._broker_order_snapshot", _snapshot()):
        await settle_ended_orders([1])
        await settle_ended_orders([1])
    assert [lot.qty for lot in await _lots(db)] == [30]


@pytest.mark.asyncio
async def test_sweep_never_raises_into_the_order_poll():
    from backend.api.routes.orders_partial_fill import sweep_unbooked_fills
    with patch("backend.api.database.async_session", side_effect=RuntimeError("db down")):
        assert await sweep_unbooked_fills() == 0


@pytest.mark.asyncio
async def test_settle_by_row_id_leaves_rows_without_a_broker_id_alone(db):
    from backend.api.routes.orders_partial_fill import settle_ended_orders
    await _add(db, _order(status="CANCELLED"),
               _order(id=2, status="CANCELLED", broker_order_id=None,
                      filled_quantity=40, fill_price=10))
    with patch("backend.api.routes.orders_helpers._broker_order_snapshot", _snapshot()):
        await settle_ended_orders([1])
    assert [(lot.open_order_id, lot.qty) for lot in await _lots(db)] == [(1, 30)]


@pytest.mark.asyncio
@pytest.mark.parametrize("lot_size,booked", [(0, 0), (100, 0), (10, 90)])
async def test_replaced_mcx_order_total_needs_the_size_in_contracts(db, lot_size, booked):
    """One replacement lot, nothing filled on it. Cold lot size: the size is
    still in lots, so nothing is derived. Lot 100 of 100: nothing filled before.
    Lot 10: the replacement covered 10, so 90 filled earlier."""
    from backend.api.routes import orders_helpers as oh
    from backend.brokers.adapters.kite import _LOT_INDEX
    await _add(db, _order(exchange="MCX", broker_order_id="B2", fill_price=10,
                          superseded_broker_order_ids_json='["B1"]'))
    index = {("MCX", "SYM"): lot_size} if lot_size else {}
    with patch.dict(_LOT_INDEX, index, clear=True):
        row = oh._row_from_dict({"order_id": "B2", "exchange": "MCX", "tradingsymbol": "SYM",
                                 "quantity": 1, "filled_quantity": 0, "status": "CANCELLED"},
                                "TEST001", "kite")
        with patch("backend.api.cache.get_or_fetch", AsyncMock(
                return_value=SimpleNamespace(rows=[row]))), \
             patch("backend.brokers.adapters.kite.ensure_lot_index", AsyncMock()):
            snapshot = await oh._broker_order_snapshot()
    await _reconcile(await oh.get_broker_order_truth("B2", snapshot))
    assert sum(lot.qty for lot in await _lots(db)) == booked


@pytest.mark.parametrize("lot_size,contracts", [(0, 0), (100, 100)])
def test_tail_sweep_passes_no_order_size_it_cannot_convert(lot_size, contracts):
    from backend.api.algo import order_tail_sweep as tail
    from backend.brokers.adapters.kite import _LOT_INDEX
    row = SimpleNamespace(exchange="MCX", symbol="SYM", account="TEST001")
    index = {("MCX", "SYM"): lot_size} if lot_size else {}
    with patch.dict(_LOT_INDEX, index, clear=True), \
         patch.object(chase, "_ch_mcx_lots_broker", return_value=True), \
         patch.object(chase, "_lot_size_sync", return_value=lot_size):
        assert tail._order_contracts(row, 1) == contracts
