"""#212, follow-ups to #211: a filled order books what traded, a repeat kill
and a manual / cancel-all cancel settle the part fill, an unreadable broker book
alerts, a cold MCX lot size is never read as contracts by the chase, and the
tail sweep reads replaced orders before calling one missing."""
from contextlib import ExitStack, contextmanager
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.api.algo import chase
from backend.api.models import AlgoOrder
from backend.api.routes import orders_partial_fill as pf
from backend.tests.test_lot_booking_exactly_once_211 import (  # noqa: F401  (fixtures)
    _add, _chased, _lots, _open_qty, _order, _postback_for, _reconcile, _row, _sweep,
    _terminal, _truth, alerts, db)

pytestmark = pytest.mark.asyncio

BOOK = "backend.api.routes.orders_helpers._broker_order_snapshot"


def _entry(filled, status="COMPLETE", price=10.0, **kw):
    return {"status": status, "filled_quantity": filled, "average_price": price,
            "tag": "rq-1", **kw}


@contextmanager
def _book(**entries):
    """The broker's order book, cached and fresh reads alike."""
    with patch(BOOK, AsyncMock(return_value=entries)), \
         patch.object(pf, "_fresh_book", AsyncMock(return_value=entries)):
        yield


def _modified(**kw):
    """Modified up to 200 while a chase of 100 replaced B1 with B2."""
    d = dict(quantity=200, filled_quantity=0, fill_price=None)
    d.update(kw)
    return _chased(**d)


def _traded_100(status_b2="COMPLETE", **b2):
    return dict(B1=_entry(0, "CANCELLED"), B2=_entry(100, status_b2, 13.0, **b2))


# ── FILLED books what traded ─────────────────────────────────────────────────

async def _fill_by(path):
    if path == "postback":
        await _postback_for("B2", price=13.0)
    elif path == "terminal":
        from backend.api.algo.chase_terminal import _chase_terminal_update_db
        await _chase_terminal_update_db(1, "B2", "chase_fill", 2, 13.0, None)
    else:
        from backend.api.routes.orders_helpers import get_broker_order_truth
        await _reconcile(await get_broker_order_truth("B2", _traded_100()))


@pytest.mark.parametrize("path", ["postback", "terminal", "reconcile"])
async def test_filled_books_the_traded_quantity_not_the_row_quantity(db, alerts, path):
    await _add(db, _modified())
    with _book(**_traded_100()):
        await _fill_by(path)
        assert await _sweep() == 0 and await _sweep() == 0 and await _sweep() == 0
    assert [lot.qty for lot in await _lots(db)] == [100]
    row = await _row(db)
    assert (row.status, row.quantity, row.filled_quantity) == ("FILLED", 100, 100)
    alerts.assert_called_once()


@pytest.mark.parametrize("book", [
    dict(B2=_entry(100)),                                          # B1 not in the book
    dict(B1=_entry(0, "CANCELLED"), B2=_entry(40, "OPEN")),        # stale, still moving
    dict(B1=_entry(0, "CANCELLED"), B2=_entry(1, unverified_fill=True)),  # still in lots
    dict(B1=_entry(0, "CANCELLED"), B2=_entry(0)),                 # fill not reported
    {},
])
async def test_filled_keeps_the_row_quantity_unless_the_broker_confirms_less(db, alerts, book):
    await _add(db, _modified())
    with _book(**book):
        await _postback_for("B2", price=13.0)
    assert await _open_qty(db) == 200 and (await _row(db)).quantity == 200


@pytest.mark.parametrize("path", ["postback", "terminal", "reconcile"])
async def test_a_recorded_fill_above_the_broker_sum_keeps_the_row_quantity(db, alerts, path):
    # An order the chase replaced without recording its id: the sum misses it.
    await _add(db, _modified(filled_quantity=150, fill_price=12))
    with _book(**_traded_100()):
        await _fill_by(path)
    assert (await _row(db)).quantity == 200 and await _open_qty(db) == 200
    alerts.assert_called_once()


async def test_a_ledger_already_above_the_broker_sum_keeps_the_row_quantity(db, alerts):
    await _add(db, _modified(status="CANCELLED", filled_quantity=150, fill_price=12,
                             ledger_booked_qty=150, ledger_booked_value=1800))
    with _book(**_traded_100()):
        await _fill_by("postback")
    assert (await _row(db)).quantity == 200
    alerts.assert_called_once()


async def test_the_book_is_invalidated_before_it_is_read():
    seen = []
    with patch("backend.api.cache.invalidate", lambda key: seen.append(key)), \
         patch(BOOK, AsyncMock(side_effect=lambda: seen.append("read") or {})):
        await pf._fresh_book()
    assert seen == ["orders", "read"]


async def test_the_sweep_reads_the_book_once_and_not_for_unpriced_rows(db, alerts):
    rows = [_modified(id=i, status="FILLED", broker_order_id="B2",
                      fill_price=None if i == 3 else 10) for i in (1, 2, 3)]
    await _add(db, *rows)
    fresh = AsyncMock(return_value={})
    with patch.object(pf, "_fresh_book", fresh):
        await _sweep()
        assert fresh.await_count == 1
        await _sweep()
    assert fresh.await_count == 1


async def test_more_traded_than_the_row_alerts(db, alerts):
    await _add(db, _modified(quantity=50))
    with _book(**_traded_100()):
        await _postback_for("B2", price=13.0)
    assert await _open_qty(db) == 50
    alerts.assert_called_once()


async def test_an_expired_order_joins_the_chain_before_it_is_replaced(db):
    await _add(db, _order(broker_order_id="B1"))
    with patch.object(chase, "_run", AsyncMock(return_value={
            "status": "EXPIRED", "filled_quantity": 0, "average_price": 0})):
        out = await chase._chase_poll_status(
            "TEST001", "B1", chase.ChaseConfig(exchange="NFO"), "SYM", "BUY", 100,
            chase.ChaseResult(status=chase.ChaseStatus.PARTIAL), 1, 100, 1, lambda *a: None)
    assert out[0] == "cancelled_continue"
    assert pf._superseded_ids(await _row(db)) == ["B1"]


# ── second kill of a CANCEL_FAILED row ───────────────────────────────────────

async def test_repeat_kill_books_the_part_fill(db):
    from backend.api.routes.orders import _rco_kill_finish_resolved
    await _add(db, _order(status="CANCEL_FAILED"))
    with _book(B1=_entry(30, "CANCELLED")), \
         patch("backend.api.algo.order_events.write_event", AsyncMock()):
        async with db() as s:
            out = await _rco_kill_finish_resolved(s, await s.get(AlgoOrder, 1), "CANCELLED")
    assert out["ok"] is True
    assert [lot.qty for lot in await _lots(db)] == [30]


# ── unreadable broker book after a cancel ────────────────────────────────────

async def test_unreadable_book_after_a_cancel_alerts_and_books_the_record(db, alerts):
    await _add(db, _order(status="CANCELLED", filled_quantity=10, fill_price=10))
    with _book():
        await pf.settle_ended_orders([1])
        await pf.settle_ended_orders([1])
    assert await _open_qty(db) == 10
    alerts.assert_called_once()


async def test_a_never_placed_row_raises_no_unreadable_alert(db, alerts):
    await _add(db, _order(status="CANCELLED", broker_order_id=None))
    with _book():
        await pf.settle_ended_orders([1])
    alerts.assert_not_called()


# ── manual cancel and cancel-all ─────────────────────────────────────────────

@pytest.fixture
def cancel_env():
    with ExitStack() as stack:
        for target, new in (
                ("backend.api.routes.orders.is_admin_request", MagicMock(return_value=True)),
                ("backend.api.routes.orders._refuse_broker_mutation_on_dev", MagicMock()),
                ("backend.api.algo.order_events.write_event", AsyncMock())):
            stack.enter_context(patch(target, new))
        yield


async def _manual_cancel(broker_order_id, before_settle=None):
    from backend.api.routes.orders import OrdersController
    pending = []
    with patch("backend.api.routes.orders._broker_for", return_value=MagicMock()), \
         patch("backend.api.routes.orders.spawn_retained", pending.append):
        out = await OrdersController.cancel_order.fn(
            OrdersController(owner=None), order_id=broker_order_id,
            request=SimpleNamespace(state=SimpleNamespace(is_demo=False)),
            account="TEST001", variety="regular")
    if before_settle:
        await before_settle()
    for job in pending:
        await job
    return out


async def test_manual_cancel_of_an_open_row_books_the_part_fill(db, cancel_env):
    await _add(db, _order(broker_order_id="M1"))
    with _book(M1=_entry(30, "CANCELLED")):
        await _manual_cancel("M1")
    assert (await _row(db)).status == "CANCELLED"
    assert [lot.qty for lot in await _lots(db)] == [30]


async def test_manual_cancel_leaves_an_order_still_showing_open(db, cancel_env, alerts):
    await _add(db, _order(broker_order_id="M2"))
    with _book(M2=_entry(30, "OPEN")):
        await _manual_cancel("M2")
    assert (await _row(db)).status == "OPEN" and await _lots(db) == []
    alerts.assert_not_called()


async def test_manual_cancel_with_an_unreadable_book_alerts(db, cancel_env, alerts):
    await _add(db, _order(broker_order_id="M3"))
    with _book():
        assert (await _manual_cancel("M3")).order_id == "M3"
    alerts.assert_called_once()


async def test_cancel_all_cancels_every_account_before_settling_any(db):
    from backend.api.algo import actions_live
    await _add(db, _order(broker_order_id="C1"),
               _order(id=2, account="TEST002", broker_order_id="C2"))
    calls = []

    def _broker(account, oid):
        b = MagicMock(account=account)
        b.orders = MagicMock(return_value=[{"order_id": oid, "status": "OPEN"}])
        b.cancel_order = MagicMock(side_effect=lambda *a, **k: calls.append(oid))
        return b

    book = {k: _entry(30, "CANCELLED") for k in ("C1", "C2")}
    pending = []
    with patch("backend.brokers.registry.all_brokers",
               return_value=[_broker("TEST001", "C1"), _broker("TEST002", "C2")]), \
         patch.object(pf, "_fresh_book",
                      AsyncMock(side_effect=lambda: calls.append("read") or book)), \
         patch.object(actions_live, "spawn_retained", pending.append), \
         patch(BOOK, AsyncMock(return_value=book)):
        assert await actions_live.cancel_all_orders_scoped() == (2, 0)
        assert calls == ["C1", "C2"]          # returned before any book read
        for job in pending:
            await job
    assert calls == ["C1", "C2", "read"]
    assert [lot.qty for lot in await _lots(db)] == [30, 30]


# ── cold MCX lot size in the chase readers ───────────────────────────────────

@pytest.fixture
def cold_mcx():
    """MCX order on a lots broker, lot size not loaded and not loadable."""
    with patch.object(chase, "_lot_size_sync", return_value=0), \
         patch.object(chase, "_ch_mcx_lots_broker", return_value=True), \
         patch("backend.brokers.adapters.kite.ensure_lot_index", AsyncMock()), \
         patch.object(chase, "_record_partial_fill", AsyncMock()) as record, \
         patch.object(chase, "_emit_chase_terminal", AsyncMock()) as terminal, \
         patch("backend.shared.helpers.alert_utils.send_order_failure_alert") as sent:
        yield SimpleNamespace(record=record, terminal=terminal, alert=sent)


async def _poll(status, filled=1):
    result = chase.ChaseResult(status=chase.ChaseStatus.PARTIAL)
    with patch.object(chase, "_run", AsyncMock(return_value={
            "status": status, "filled_quantity": filled, "average_price": 10.0})):
        out = await chase._chase_poll_status(
            "TEST001", "B1", chase.ChaseConfig(exchange="MCX"), "CRUDEOIL27JANFUT", "BUY",
            200, result, 1, 200, 1, lambda *a: None)
    return out, result


async def test_cold_mcx_poll_of_a_live_order_counts_nothing(cold_mcx):
    out, _ = await _poll("OPEN")
    assert out == (None, 200, 0, 0)
    cold_mcx.record.assert_not_awaited()


async def test_cold_mcx_complete_is_still_a_full_fill(cold_mcx):
    out, result = await _poll("COMPLETE")
    assert out[0] == "filled" and result.status == chase.ChaseStatus.FILLED
    assert result.fill_price == 10.0


@pytest.mark.parametrize("status", ["CANCELLED", "EXPIRED", "REJECTED"])
async def test_cold_mcx_ended_order_is_never_replaced(cold_mcx, status):
    out, result = await _poll(status)
    assert out[0] == "rejected" and result.status == chase.ChaseStatus.FAILED
    assert cold_mcx.terminal.call_args.args[1] == "chase_cancel_failed"
    cold_mcx.alert.assert_called_once()


async def test_cold_mcx_late_fill_leaves_the_cancel_unconfirmed(cold_mcx):
    with patch.object(chase, "_run", AsyncMock(return_value={
            "status": "CANCELLED", "filled_quantity": 1, "average_price": 10.0})):
        out = await chase._ch_capture_late_fill(
            "TEST001", "B1", chase.ChaseConfig(exchange="MCX"), "CRUDEOIL27JANFUT",
            200, 0, 0, 1)
    assert out[:3] == (0, 0, 200) and out[4] is False
    cold_mcx.record.assert_not_awaited()


async def test_a_lot_size_that_loads_on_retry_is_converted(cold_mcx):
    from backend.api.algo.chase_poll import _ch_read_filled
    with patch.object(chase, "_lot_size_sync", side_effect=[0, 100, 100]):
        got = await _ch_read_filled(chase.ChaseConfig(exchange="MCX"), "CRUDEOIL27JANFUT",
                                    "TEST001", 2)
    assert got == 200


# ── tail sweep reads replaced orders ─────────────────────────────────────────

async def _tail(replies):
    from backend.api.algo import order_tail_sweep as ts
    ts._LAST_CHECK.clear()
    row = SimpleNamespace(id=5, account="TEST001", symbol="SYM", exchange="NFO",
                          broker_order_id="B2", status="OPEN",
                          superseded_broker_order_ids_json='["B1"]')
    recon = AsyncMock(return_value=object())
    with patch.object(ts, "_past_session_rows", AsyncMock(return_value=[row])), \
         patch.object(chase, "_run", AsyncMock(side_effect=lambda fn, acct, oid: replies(oid))), \
         patch("backend.api.algo.order_poll.reconcile_row_and_followup", recon):
        await ts.tail_sweep_once()
    return recon.call_args.args[1]


async def test_tail_sweep_reads_every_replaced_order():
    snap = await _tail(lambda oid: {"status": "CANCELLED", "filled_quantity": 30
                                    if oid == "B1" else 20, "average_price": 10.0})
    assert {k: v["filled_quantity"] for k, v in snap.items()} == {"B1": 30, "B2": 20}


async def test_tail_sweep_omits_only_a_replaced_order_it_cannot_read():
    def replies(oid):
        if oid == "B1":
            raise RuntimeError("no history")
        return {"status": "CANCELLED", "filled_quantity": 20}

    assert set(await _tail(replies)) == {"B2"}


# ── review: lowering needs proof the broker book holds the whole chain ───────

def _restarted(**kw):
    """BUY 100: R0 replaced, R1 filled 40, restart, R2 filled the other 60."""
    d = dict(quantity=100, filled_quantity=0, fill_price=None, broker_order_id="R2",
             superseded_broker_order_ids_json='["R0"]')
    d.update(kw)
    return _order(**d)


def _restart_book(**over):
    book = dict(R0=_entry(0, "CANCELLED"), R1=_entry(40, "CANCELLED"), R2=_entry(60))
    book.update(over)
    return book


@pytest.mark.parametrize("path", ["postback", "reconcile"])
async def test_an_order_missing_from_the_chain_is_never_trimmed_away(db, alerts, path):
    from backend.api.routes.orders_helpers import get_broker_order_truth
    await _add(db, _restarted())
    with _book(**_restart_book()):
        if path == "postback":
            await _postback_for("R2", price=13.0)
        else:
            await _reconcile(await get_broker_order_truth("R2", _restart_book()))
    assert (await _row(db)).quantity == 100 and await _open_qty(db) == 100
    alerts.assert_called_once()


async def test_recovery_records_the_cancelled_order_before_relaunching(db, alerts):
    from backend.api.background_tasks.order_tasks import _recover_one_live_chase_row
    await _add(db, _restarted(broker_order_id="R1"))
    with patch("backend.api.background._recover_chase_already_filled",
               AsyncMock(return_value=(40, 10.0))), \
         patch("backend.api.background_tasks.order_tasks.async_session", db), \
         patch.object(chase, "chase_order", AsyncMock()):
        assert await _recover_one_live_chase_row(await _row(db)) == "launched"
    assert pf._superseded_ids(await _row(db)) == ["R0", "R1"]
    async with db() as s:                       # the recovered chase places R2
        (await s.get(AlgoOrder, 1)).broker_order_id = "R2"
        await s.commit()
    with _book(**_restart_book()):
        await _postback_for("R2", price=13.0)
    assert (await _row(db)).quantity == 100 and await _open_qty(db) == 100
    alerts.assert_not_called()


@pytest.mark.parametrize("over,row_kw", [
    (dict(B2=_entry(100, "CANCELLED")), {}),                   # current not COMPLETE
    (dict(B2=_entry(100, tag="")), {}),                        # book does not show tags
    (dict(B9=_entry(0, "OPEN")), {}),                          # another order still working
    ({}, dict(created_at=datetime(2020, 1, 1, tzinfo=timezone.utc))),  # not today's book
])
async def test_no_proof_of_a_complete_chain_keeps_the_row_quantity(db, alerts, over, row_kw):
    await _add(db, _modified(**row_kw))
    with _book(**{**_traded_100(), **over}):
        await _postback_for("B2", price=13.0)
    assert (await _row(db)).quantity == 200
    alerts.assert_called_once()


async def test_a_rejected_order_with_no_fill_does_not_block_the_proof(db, alerts):
    await _add(db, _modified())
    with _book(**_traded_100(), B9=_entry(0, "REJECTED")):
        await _postback_for("B2", price=13.0)
    assert (await _row(db)).quantity == 100


async def test_the_broker_snapshot_carries_the_order_tag():
    assert pf.snapshot_entry(SimpleNamespace(status="COMPLETE", tag="rq-7"))["tag"] == "rq-7"


# ── review: manual cancel, recovery on a cold lot, product insert, tail cap ──

async def test_manual_cancel_persists_the_kill_marker_before_settling(db, cancel_env):
    await _add(db, _order(broker_order_id="M4"))
    seen = []

    async def _before_settle():
        seen.append(("persisted", (await _row(db)).status, len(await _lots(db))))

    with _book(M4=_entry(30, "CANCELLED")), \
         patch.object(chase, "is_chase_active", side_effect=[True] + [False] * 20), \
         patch("backend.api.algo.kill_intent.persist_kill_intent",
               AsyncMock(side_effect=lambda i: seen.append("marker"))):
        await _manual_cancel("M4", _before_settle)
    assert seen == ["marker", ("persisted", "OPEN", 0)]
    assert await _open_qty(db) == 30


async def test_recovery_skips_a_row_whose_cold_mcx_fill_cannot_be_counted(cold_mcx):
    from backend.api.background_tasks import order_tasks as ot
    row = SimpleNamespace(id=1, account="TEST001", symbol="CRUDEOIL27JANFUT", quantity=200,
                          filled_quantity=0, fill_price=None, broker_order_id="B1")
    with patch.object(ot, "_recover_query_and_cancel_resting", AsyncMock(return_value={
            "status": "CANCELLED", "quantity": 2, "filled_quantity": 1, "average_price": 10})), \
         patch("backend.api.background._recover_query_and_cancel_resting", create=True,
               new=AsyncMock(return_value={"status": "CANCELLED", "quantity": 2,
                                           "filled_quantity": 1, "average_price": 10})):
        assert await ot._recover_chase_already_filled(row, chase.ChaseConfig(exchange="MCX")) is None


async def test_the_expiry_close_insert_carries_its_product():
    from backend.api.algo.actions import _write_live_order
    session = AsyncMock()
    session.__aenter__.return_value = session
    session.add = MagicMock()
    with patch("backend.api.database.async_session", return_value=session), \
         patch("backend.api.algo.order_events.write_event", AsyncMock()):
        await _write_live_order(SimpleNamespace(id=1, slug="x"), "expiry_close", {
            "account": "TEST001", "symbol": "SYM", "exchange": "MCX", "side": "BUY",
            "qty": 100}, product="MIS")
    assert session.add.call_args.args[0].product == "MIS"


async def test_tail_sweep_caps_replaced_reads_and_stops_at_the_first_failure():
    from backend.api.algo import order_tail_sweep as ts
    row = SimpleNamespace(id=6, account="TEST001", symbol="SYM", exchange="NFO",
                          superseded_broker_order_ids_json='["a","b","c","d","e","f","g","h"]')
    ok = AsyncMock(return_value={"status": "CANCELLED", "filled_quantity": 0})
    with patch.object(chase, "_run", ok):
        assert list(await ts._replaced_entries(row)) == ["h", "g", "f", "e", "d"]
    down = AsyncMock(side_effect=RuntimeError("no history"))
    with patch.object(chase, "_run", down):
        assert await ts._replaced_entries(row) == {}
    assert down.await_count == 1


async def test_cold_mcx_recovery_leaves_the_resting_order_alone_and_alerts_once(cold_mcx):
    from backend.api.background_tasks import order_tasks as ot
    pf._ALERTED.clear()
    row = SimpleNamespace(id=9, account="TEST001", symbol="CRUDEOIL27JANFUT", quantity=200,
                          filled_quantity=0, fill_price=None, broker_order_id="B1",
                          transaction_type="BUY", agent_id=None)
    cancel = MagicMock()
    with patch.object(chase, "_order_status", return_value={
            "status": "OPEN", "quantity": 2, "filled_quantity": 0}), \
         patch.object(chase, "_cancel_order", cancel):
        for _ in range(2):
            assert await ot._recover_chase_already_filled(
                row, chase.ChaseConfig(exchange="MCX")) is None
    cancel.assert_not_called()
    cold_mcx.alert.assert_called_once()


# ── second review round ──────────────────────────────────────────────────────

@pytest.mark.parametrize("book", [
    dict(B2=_entry(100)),                                          # B1 not in the book
    dict(B1=_entry(0, "OPEN"), B2=_entry(100)),                    # B1 still live
    {},
])
async def test_a_chain_that_cannot_be_checked_alerts_once(db, alerts, book):
    await _add(db, _modified())
    with _book(**book):
        await _postback_for("B2", price=13.0)
        await _sweep()
    assert (await _row(db)).quantity == 200
    alerts.assert_called_once()
    assert "cannot be checked" in alerts.call_args.kwargs["error"]


async def test_a_past_day_chain_missing_from_todays_book_stays_quiet(db, alerts):
    await _add(db, _modified(created_at=datetime(2020, 1, 1, tzinfo=timezone.utc)))
    with _book():
        await _postback_for("B2", price=13.0)
    alerts.assert_not_called()


async def test_a_cold_lot_row_skipped_at_boot_is_retried_by_the_deferred_sweep(db, cold_mcx):
    from backend.api.background_tasks import order_tasks as ot
    pf._ALERTED.clear()
    ot._HALT_DEFERRED_LIVE_CHASE_ROWS.clear()
    await _add(db, _order(exchange="MCX", symbol="CRUDEOIL27JANFUT", engine="live",
                          next_attempt_at=1.0,
                          created_at=datetime(2020, 1, 1, tzinfo=timezone.utc)))
    recover = AsyncMock(return_value="launched")
    with patch.object(ot, "async_session", db), \
         patch("backend.shared.helpers.utils.is_prod_branch", return_value=False):
        await ot.recover_live_chases()
        assert ot._HALT_DEFERRED_LIVE_CHASE_ROWS == {1}
        with patch.object(ot, "_recover_one_live_chase_row", recover):
            assert await ot._recover_halt_deferred_live_chases_once() == 1
    assert ot._HALT_DEFERRED_LIVE_CHASE_ROWS == set()


async def test_a_lagging_current_order_raises_no_alert(db, alerts):
    await _add(db, _modified())
    with _book(B1=_entry(100, "CANCELLED"), B2=_entry(0, "OPEN")):
        await _postback_for("B2", price=13.0)
    alerts.assert_not_called()


def _cancel_all_marks(ot, chase):
    chase.mark_killed("B1")


def _persisted(ot, chase):
    pass


@pytest.mark.parametrize("detail,mark", [
    ("", _cancel_all_marks),
    ("", lambda ot, chase: chase.mark_order_killed(1)),
    ("x · [KILL-INTENT]", _persisted),
])
async def test_the_deferred_sweep_never_resumes_a_cancelled_order(db, detail, mark):
    from backend.api.algo import chase
    from backend.api.background_tasks import order_tasks as ot
    ot._HALT_DEFERRED_LIVE_CHASE_ROWS.clear()
    ot._HALT_DEFERRED_LIVE_CHASE_ROWS.add(1)
    await _add(db, _order(engine="live", detail=detail))
    chase._KILLED_ORDER_IDS.clear()
    chase._KILLED_ALGO_ORDER_IDS.clear()
    mark(ot, chase)
    recover = AsyncMock(return_value="launched")
    try:
        with patch.object(ot, "async_session", db), \
             patch("backend.shared.helpers.utils.is_prod_branch", return_value=False), \
             patch.object(ot, "_recover_one_live_chase_row", recover):
            assert await ot._recover_halt_deferred_live_chases_once() == 0
    finally:
        chase._KILLED_ORDER_IDS.clear()
        chase._KILLED_ALGO_ORDER_IDS.clear()
    recover.assert_not_called()
    assert ot._HALT_DEFERRED_LIVE_CHASE_ROWS == set()


@pytest.mark.parametrize("cancel", ["account", "order", "manual"])
async def test_cancelling_a_deferred_row_marks_it_for_good(cancel):
    from types import SimpleNamespace as NS
    from backend.api.algo import actions_live_chase_stop as stop, chase
    from backend.api.background_tasks import order_tasks as ot
    row = NS(id=901, symbol="X", transaction_type="BUY", broker_order_id="B1")
    ot._HALT_DEFERRED_LIVE_CHASE_ROWS.add(901)
    try:
        with patch.object(stop, "_rows", AsyncMock(return_value=[row])):
            if cancel == "account":
                assert await stop.stop_account_chases("AC1") == [901]
            elif cancel == "order":
                assert await stop.stop_chase_for_order("B1") == [901]
            else:
                assert stop.stop_running_chase(901) is True
        assert chase.is_order_killed(901)
    finally:
        ot._HALT_DEFERRED_LIVE_CHASE_ROWS.discard(901)
        chase._KILLED_ALGO_ORDER_IDS.pop(901, None)
