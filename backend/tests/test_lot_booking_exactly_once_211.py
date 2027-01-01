"""#211: a part-filled order that ends without a full fill gets its lot booked,
and every filled quantity is booked exactly once. Real rows on sqlite."""
import os
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from sqlalchemy import select, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from backend.api.algo import chase
from backend.api.database import Base
from backend.api.models import AlgoOrder, Strategy, StrategyLot

@pytest.fixture(autouse=True)
def _agent_owns_every_order():
    """#224 ownership is covered in test_takeover_and_replace_224_227."""
    class _All(set):
        def __contains__(self, item):
            return True
    with patch("backend.api.algo.order_replace.require_owner", AsyncMock()), \
         patch("backend.api.algo.actions_live.own_order_ids", AsyncMock(return_value=_All())):
        yield


def _parents(tables):
    """Tables the three under test point at (Postgres enforces foreign keys)."""
    found, todo = [], list(tables)
    while todo:
        for fk in todo.pop().foreign_keys:
            parent = fk.column.table
            if parent not in tables and parent not in found:
                found.append(parent)
                todo.append(parent)
    return found


def _refuse_a_real_database(url: str) -> None:
    """The fixture drops the schema, so a Postgres URL must be a throwaway."""
    u = make_url(url)
    if u.drivername.startswith("sqlite"):
        return
    if u.host not in ("127.0.0.1", "localhost") or not (u.database or "").startswith("lots211"):
        raise RuntimeError("LOT_TEST_DB_URL must be a local throwaway database named lots211*")


@pytest.fixture
async def db(tmp_path):
    url = os.environ.get("LOT_TEST_DB_URL") or f"sqlite+aiosqlite:///{tmp_path}/lots.db"
    _refuse_a_real_database(url)
    engine = create_async_engine(url)
    tables = [m.__table__ for m in (Strategy, AlgoOrder, StrategyLot)]
    async with engine.begin() as conn:
        if engine.dialect.name == "postgresql":
            await conn.execute(text("DROP SCHEMA public CASCADE"))
            await conn.execute(text("CREATE SCHEMA public"))
        if engine.dialect.name == "postgresql":
            tables = tables + _parents(tables)
        await conn.run_sync(Base.metadata.create_all, tables=tables)
    async with engine.begin() as conn:
        await conn.execute(Strategy.__table__.insert().values(id=7, slug="s7", name="s7"))
    maker = async_sessionmaker(engine, expire_on_commit=False)
    from backend.api.routes import orders_partial_fill as pf
    pf._ALERTED.clear()
    pf._SWEEP_MISSES.clear()
    pf._SWEEP_AFTER = 0
    with patch("backend.api.database.async_session", maker), \
         patch.object(chase, "_async_session", maker), \
         patch("backend.api.algo.fill_notify.notify_fills", AsyncMock()), \
         patch("backend.api.algo.entry_baseline.schedule_entry_baseline_capture"), \
         patch("backend.api.routes.orders._subscribe_filled_pairs", AsyncMock()), \
         patch("backend.api.routes.orders_close_guard.announce_fill"), \
         patch("backend.api.routes.orders_partial_fill._fresh_book", AsyncMock(return_value={})), \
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
    await _add(db, _chased())
    truth = await _read("B2", B1=(30, 10), B2=(20, 13))
    await _reconcile(truth)
    await _reconcile(truth)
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


# ── review follow-ups ────────────────────────────────────────────────────────

def _chased(**kw):
    d = dict(filled_quantity=30, fill_price=10, broker_order_id="B2",
             superseded_broker_order_ids_json='["B1"]')
    d.update(kw)
    return _order(**d)


async def _read(order_id, status="CANCELLED", **fills):
    from backend.api.routes.orders_helpers import get_broker_order_truth
    book = {k: {"status": status, "filled_quantity": f, "average_price": px}
            for k, (f, px) in fills.items()}
    return await get_broker_order_truth(order_id, book)


async def _row(db, row_id=1):
    async with db() as s:
        return await s.get(AlgoOrder, row_id)


@pytest.fixture
def alerts():
    with patch("backend.shared.helpers.alert_utils.send_order_failure_alert") as sent:
        yield sent


@pytest.mark.asyncio
async def test_a_resized_replacement_is_not_counted_as_filled(db, alerts):
    # 100 ordered, 30 traded, then the replacement was re-sized to 20, unfilled.
    await _add(db, _chased())
    await _reconcile(await _read("B2", B1=(30, 10), B2=(0, 0)))
    assert await _open_qty(db) == 30


@pytest.mark.asyncio
async def test_a_missing_order_under_counts_and_alerts(db, alerts):
    await _add(db, _chased(filled_quantity=0, fill_price=None))
    await _reconcile(await _read("B2", B2=(20, 13)))         # B1 is gone
    assert await _open_qty(db) == 20
    alerts.assert_called_once()


@pytest.mark.asyncio
async def test_fills_adding_to_more_than_the_order_are_not_booked(db, alerts):
    await _add(db, _chased())
    await _reconcile(await _read("B2", B1=(80, 10), B2=(60, 13)))
    assert await _open_qty(db) == 60                         # largest single figure
    alerts.assert_called_once()


@pytest.mark.asyncio
async def test_settle_never_lowers_a_fill_recorded_while_it_read_the_broker(db):
    from backend.api.routes.orders_partial_fill import settle_ended_orders
    await _add(db, _order(status="CANCELLED", filled_quantity=10, fill_price=10))

    async def _slow():
        async with db() as s:
            row = await s.get(AlgoOrder, 1)
            row.filled_quantity, row.fill_price = 60, 11
            await s.commit()
        return {"B1": {"status": "OPEN", "filled_quantity": 30, "average_price": 10.0}}

    with patch("backend.api.routes.orders_helpers._broker_order_snapshot", _slow):
        await settle_ended_orders([1])
    row = await _row(db)
    assert row.filled_quantity == 60 and float(row.fill_price) == 11
    assert await _open_qty(db) == 60


@pytest.mark.asyncio
async def test_settle_leaves_a_row_that_filled_while_it_read_the_broker(db):
    from backend.api.routes.orders_partial_fill import settle_ended_orders
    await _add(db, _order(status="CANCELLED"))

    async def _slow():
        async with db() as s:
            row = await s.get(AlgoOrder, 1)
            row.status, row.filled_quantity, row.fill_price = "FILLED", 100, 12
            await s.commit()
        return {"B1": {"status": "OPEN", "filled_quantity": 30, "average_price": 10.0}}

    with patch("backend.api.routes.orders_helpers._broker_order_snapshot", _slow):
        await settle_ended_orders([1])
    row = await _row(db)
    assert row.filled_quantity == 100 and float(row.fill_price) == 12


@pytest.mark.asyncio
async def test_a_close_order_never_opens_a_lot_from_its_first_booking(db):
    # No opposite lot in the ledger: detection would call this an opening SELL.
    await _add(db, _order(transaction_type="SELL", intent="close"))
    await _partial(30)
    await _terminal()
    assert await _lots(db) == []


@pytest.mark.asyncio
async def test_chased_late_fill_is_priced_as_a_weighted_average(db):
    await _add(db, _chased(status="CANCELLED"))
    await _sweep()                                           # 30 @ 10 booked
    await _postback_for("B2", price=13.0)
    lots = await _lots(db)
    assert [(lot.qty, float(lot.open_price)) for lot in lots] == [(30, 10.0), (70, 13.0)]


async def _postback_for(order_id, price):
    from backend.api.routes.orders_postback import _sync_algo_order_rows
    return await _sync_algo_order_rows(broker_id="dhan", order_id=order_id, status="TRADED",
                                       price=price, status_message="", qty=70)


@pytest.mark.asyncio
async def test_reconcile_prices_a_chased_fill_from_every_order(db):
    await _add(db, _chased(status="OPEN"))
    await _reconcile(await _read("B2", status="COMPLETE", B1=(30, 10), B2=(70, 13)))
    row = await _row(db)
    assert float(row.fill_price) == pytest.approx(12.1)


@pytest.mark.asyncio
@pytest.mark.parametrize("lot_size,booked", [(0, None), (10, 10)])
async def test_cold_mcx_fill_is_unavailable_not_lots(db, lot_size, booked):
    from backend.api.routes import orders_helpers as oh
    from backend.brokers.adapters.kite import _LOT_INDEX
    await _add(db, _order(exchange="MCX"))
    index = {("MCX", "SYM"): lot_size} if lot_size else {}
    with patch.dict(_LOT_INDEX, index, clear=True):
        row = oh._row_from_dict({"order_id": "B1", "exchange": "MCX", "tradingsymbol": "SYM",
                                 "quantity": 10, "filled_quantity": 1, "average_price": 10,
                                 "status": "CANCELLED"}, "TEST001", "kite")
        with patch("backend.api.cache.get_or_fetch", AsyncMock(
                return_value=SimpleNamespace(rows=[row]))), \
             patch("backend.brokers.adapters.kite.ensure_lot_index", AsyncMock()):
            snapshot = await oh._broker_order_snapshot()
    await _reconcile(await oh.get_broker_order_truth("B1", snapshot))
    if booked is None:       # left alone, so a later read with the lot size books it
        assert (await _row(db)).status == "OPEN" and await _lots(db) == []
    else:
        assert await _open_qty(db) == booked


@pytest.mark.parametrize("lot_size,unverified", [(0, True), (100, False)])
def test_tail_sweep_marks_a_fill_it_cannot_convert(lot_size, unverified):
    from backend.api.algo import order_tail_sweep as tail
    from backend.brokers.adapters.kite import _LOT_INDEX
    row = SimpleNamespace(exchange="MCX", symbol="SYM", account="TEST001")
    index = {("MCX", "SYM"): lot_size} if lot_size else {}
    with patch.dict(_LOT_INDEX, index, clear=True), \
         patch.object(chase, "_ch_mcx_lots_broker", return_value=True):
        assert tail._unverified_fill(row, 1) is unverified


@pytest.mark.asyncio
@pytest.mark.parametrize("side", ["BUY", "SELL"])
async def test_backfilled_row_that_later_fills_is_not_assumed_a_close(db, side):
    # Marked booked by the backfill, but no lot was ever written for it.
    await _add(db, _order(transaction_type=side, status="CANCELLED", filled_quantity=30,
                          fill_price=10, ledger_booked_qty=30, ledger_booked_value=300))
    await _reconcile(_truth(status="FILLED", filled=100))
    assert [(lot.side, lot.qty) for lot in await _lots(db)] == [(side[0], 70)]


@pytest.mark.asyncio
async def test_ledger_locks_the_lots_it_closes_in_a_fixed_order():
    from sqlalchemy.dialects import postgresql
    from backend.api.algo.lot_ledger import close_lot_fifo
    seen = []

    class _Session:
        async def execute(self, stmt):
            seen.append(str(stmt.compile(dialect=postgresql.dialect())))
            return SimpleNamespace(scalars=lambda: SimpleNamespace(all=lambda: []))

    await close_lot_fifo(_Session(), strategy_id=7, algo_order_id=1, account="A",
                         symbol="S", side_kite="SELL", qty=1, close_price=1.0)
    assert "FOR UPDATE" in seen[0]
    assert "ORDER BY strategy_lots.opened_at ASC, strategy_lots.id ASC" in seen[0]


@pytest.mark.asyncio
async def test_priceless_complete_does_not_keep_the_partial_price(db):
    from backend.api.routes.orders_postback import _pb_event_kite
    await _add(db, _order(filled_quantity=30, fill_price=10))
    with patch("backend.api.routes.orders_helpers._broker_order_snapshot", AsyncMock(
            return_value={"B1": {"status": "COMPLETE", "average_price": 13.0,
                                 "filled_quantity": 100}})), \
         patch("backend.api.routes.orders_postback._pb_write_timeline_events", AsyncMock()), \
         patch("backend.api.routes.orders_postback._pb_dispatch_take_profit_and_template"), \
         patch("backend.api.routes.orders_postback.spawn_retained", lambda c: c.close()):
        await _pb_event_kite(order_id="B1", tradingsymbol="SYM", txn="BUY", qty=100,
                             price=None, status="COMPLETE", status_msg="", account="TEST001")
    row = await _row(db)
    assert float(row.fill_price) == 13.0 and "[est-fill-price]" in row.detail
    assert await _open_qty(db) == 100


@pytest.mark.asyncio
async def test_rows_that_cannot_book_do_not_starve_the_sweep_and_are_alerted(db, alerts):
    from backend.api.routes import orders_partial_fill as pf
    stuck = [_order(id=i, status="FILLED", broker_order_id=f"X{i}", fill_price=None)
             for i in (1, 2)]
    await _add(db, *stuck, _order(id=3, status="CANCELLED", broker_order_id="B3",
                                  filled_quantity=30, fill_price=10))
    for _ in range(8):
        await pf.sweep_unbooked_fills(limit=2)
    assert [lot.open_order_id for lot in await _lots(db)] == [3]
    assert alerts.call_count == 2                            # once per stuck row


@pytest.mark.parametrize("url", [
    "postgresql+asyncpg://u@db.example.com/lots211",
    "postgresql+asyncpg://u@127.0.0.1:5432/ramboq_dev",
    "postgresql+asyncpg://u@localhost/ramboq",
])
def test_the_schema_dropping_fixture_refuses_a_real_database(url):
    with pytest.raises(RuntimeError):
        _refuse_a_real_database(url)


# ── the chase panel's own broker snapshot ────────────────────────────────────

async def _panel_reconcile(db, **fills):
    """`/chases/active`: cached broker orders, through its snapshot, into the row."""
    from backend.api.routes import orders
    rows = [SimpleNamespace(order_id=oid, status="CANCELLED", average_price=px,
                            filled_quantity=f, tradingsymbol="SYM", qty_unverified=False)
            for oid, (f, px) in fills.items()]
    with patch.object(orders, "ensure_lot_index", AsyncMock()), \
         patch.object(orders, "get_or_fetch", AsyncMock(return_value=SimpleNamespace(rows=rows))):
        snapshot = await orders._chase_snapshot_broker_status_by_id()
    await orders._rco_reconcile_live_row(await _row(db), snapshot)


@pytest.mark.asyncio
async def test_chase_panel_reconcile_books_the_broker_fill(db):
    await _add(db, _order())
    await _panel_reconcile(db, B1=(30, 10))
    assert (await _row(db)).status == "CANCELLED"
    assert [lot.qty for lot in await _lots(db)] == [30]


@pytest.mark.asyncio
async def test_chase_panel_reconcile_counts_a_replaced_order(db):
    await _add(db, _chased(filled_quantity=0, fill_price=None))
    await _panel_reconcile(db, B1=(30, 10), B2=(20, 13))
    assert await _open_qty(db) == 50


# ── MCX contracts whose lot really is 1 ──────────────────────────────────────

@pytest.mark.parametrize("symbol,filled_in_lots", [
    ("GOLDPETAL27JANFUT", False), ("SILVERMIC27FEBFUT", False), ("SILVER10027JANFUT", False),
    ("GOLDM27JANFUT", True), ("ALUMINIUM27JANFUT", True),
])
def test_only_a_contract_with_a_larger_lot_needs_it_loaded(symbol, filled_in_lots):
    from backend.api.routes.orders_partial_fill import snapshot_entry
    entry = snapshot_entry(SimpleNamespace(status="CANCELLED", average_price=10, filled_quantity=3,
                                           tradingsymbol=symbol, qty_unverified=True))
    assert entry["unverified_fill"] is filled_in_lots


def test_tail_sweep_reads_a_lot_one_contract_without_the_index():
    from backend.api.algo import order_tail_sweep as tail
    from backend.brokers.adapters.kite import _LOT_INDEX
    row = SimpleNamespace(exchange="MCX", symbol="GOLDPETAL27JANFUT", account="TEST001")
    with patch.dict(_LOT_INDEX, {}, clear=True), \
         patch.object(chase, "_ch_mcx_lots_broker", return_value=True):
        assert tail._unverified_fill(row, 3) is False
