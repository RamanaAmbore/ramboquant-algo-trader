"""#224 step 2a: prerequisites for one live order per contract and product,
and the #228 items that go with it. sqlite and fakes only; no broker."""
from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from backend.api.algo import (
    cancel_failed_reconciler as rec, order_inflight, order_replace, order_tail_sweep as ts,
)
from backend.api.models import AlgoOrder
from backend.api.routes import orders_helpers

pytestmark = pytest.mark.asyncio

ACCT, SYM = "TEST001", "NIFTY27JAN24000CE"


@pytest.fixture
async def db():
    engine = create_async_engine("sqlite+aiosqlite://")
    async with engine.begin() as conn:
        await conn.run_sync(AlgoOrder.__table__.create)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    for state in (order_inflight._EPISODES, order_inflight._LOCKS, order_inflight._CANCEL_FAILED_ALERTED,
                  rec._BACKOFF, rec._CHECKED, ts._LAST_CHECK, ts._ALERTED):
        state.clear()
    with patch("backend.api.database.async_session", factory), \
         patch("backend.api.algo.chase._async_session", factory):
        yield factory
    await engine.dispose()


@pytest.fixture
def alerts():
    with patch("backend.shared.helpers.alert_utils.send_order_failure_alert", MagicMock()) as a:
        yield a


async def _row(factory, **over):
    values = dict(account=ACCT, symbol=SYM, exchange="NFO", transaction_type="BUY",
                  quantity=50, status="OPEN", mode="live", engine="live", product="NRML",
                  agent_id=99, source="ticket", broker_order_id="B1")
    values.update(over)
    async with factory() as s:
        row = AlgoOrder(**values)
        s.add(row)
        await s.commit()
        return row


async def _get(factory, row_id=1):
    async with factory() as s:
        return (await s.execute(select(AlgoOrder).where(AlgoOrder.id == row_id))).scalar_one()


def _book(**orders):
    return {k: {"status": v, "filled_quantity": 0, "average_price": 0} for k, v in orders.items()}


# ── 1. the resume marker is on the insert ───────────────────────────────────

@pytest.mark.parametrize("chased", [True, False])
async def test_agent_writer_marks_only_a_chased_row_on_insert(db, chased):
    from backend.api.algo.actions import _write_live_order
    with patch("backend.api.algo.order_events.write_event", AsyncMock()):
        await _write_live_order(SimpleNamespace(id=1, slug="a", name=None), "close_position", {
            "account": ACCT, "symbol": SYM, "exchange": "NFO", "side": "BUY", "qty": 50},
            chased=chased)
    assert bool((await _get(db)).next_attempt_at) is chased


@pytest.mark.parametrize("chase,price,marked", [(True, 10.0, True), (False, 10.0, False),
                                                (True, None, False)])
async def test_ticket_row_is_marked_only_when_it_will_be_chased(db, chase, price, marked):
    from backend.api.routes.orders_place import _ticket_persist_live_algo_order
    data = SimpleNamespace(price=price, chase=chase, order_type="LIMIT", exchange="NFO",
                           strategy_id=None, product="NRML", intent=None, source=None,
                           mcp_request_id=None, target_pct=None)
    with patch("backend.api.algo.agent_engine.get_agent_id_by_slug", AsyncMock(return_value=1)):
        await _ticket_persist_live_algo_order(data, SimpleNamespace(scope={}), ACCT, SYM, "BUY", 50)
    assert bool((await _get(db)).next_attempt_at) is marked


async def test_a_refused_chase_ends_the_row_it_was_created_for(db):
    from backend.api.algo.chase_state import _ch_reject_unstarted
    marked = await _row(db, broker_order_id="", next_attempt_at=time.time())
    released = await _row(db, broker_order_id="", next_attempt_at=time.time(),
                          detail="released by operator")
    placed = await _row(db, next_attempt_at=time.time())
    for r in (marked, released, placed):
        await _ch_reject_unstarted(r.id)
    assert [(await _get(db, r.id)).status for r in (marked, released, placed)] == [
        "REJECTED", "OPEN", "OPEN"]


# ── 2. the gate reads the database only; a reconciler settles ───────────────

async def test_position_check_never_asks_the_broker(db):
    await _row(db, status="CANCEL_FAILED")
    with patch.object(orders_helpers, "get_broker_order_truth") as truth:
        assert (await order_inflight.position_busy(ACCT, "NFO", SYM, "NRML")).status == "CANCEL_FAILED"
    truth.assert_not_called()


async def test_reconciler_frees_only_a_confirmed_end(db, alerts):
    await _row(db, status="CANCEL_FAILED")
    with patch.object(orders_helpers, "_broker_order_snapshot",
                      AsyncMock(return_value=_book(B1="CANCELLED"))):
        await rec.reconcile_once()
    assert (await _get(db)).status == "CANCELLED"
    alerts.assert_not_called()


async def test_outage_holds_backs_off_and_alerts_on_the_second_miss(db, alerts):
    row = await _row(db, status="CANCEL_FAILED")
    snapshot = AsyncMock(return_value={})
    with patch.object(orders_helpers, "_broker_order_snapshot", snapshot):
        await rec.reconcile_once()
        await rec.reconcile_once()                  # still waiting: no broker read
        assert snapshot.await_count == 1
        alerts.assert_not_called()
        first = rec._BACKOFF[row.id][0]
        for _ in range(2):
            rec._BACKOFF[row.id] = (rec._BACKOFF[row.id][0], 0)
            await rec.reconcile_once()
    assert rec._BACKOFF[row.id][0] == 4 * first
    assert (await _get(db)).status == "CANCEL_FAILED"
    alerts.assert_called_once()


async def test_a_stuck_row_does_not_delay_another_on_the_same_account(db, alerts):
    await _row(db, status="CANCEL_FAILED", broker_order_id="GONE")
    with patch.object(orders_helpers, "_broker_order_snapshot",
                      AsyncMock(return_value=_book(B1="CANCELLED"))):
        await rec.reconcile_once()
        await _row(db, status="CANCEL_FAILED")
        await rec.reconcile_once()
    assert (await _get(db, 2)).status == "CANCELLED"


async def test_a_fill_found_by_the_reconciler_raises_the_correction_alert(db, alerts):
    await _row(db, status="CANCEL_FAILED")
    from backend.api.algo import order_poll
    with patch.object(orders_helpers, "_broker_order_snapshot",
                      AsyncMock(return_value=_book(B1="COMPLETE"))), \
         patch.object(order_poll, "_opo_postprocess", AsyncMock()) as follow:
        await rec.reconcile_once()
    assert (await _get(db)).status == "FILLED"
    assert follow.await_args.kwargs["source"] == "cancel-failed"
    assert follow.await_args.kwargs["fire_alert"] is True


async def test_a_row_a_chase_takes_after_the_read_is_not_ended(db, alerts):
    from backend.api.algo.chase_state import hold_chase_active, release_chase_hold
    row = await _row(db, status="CANCEL_FAILED")

    async def snapshot():
        hold_chase_active(row.id)
        return _book(B1="CANCELLED")

    try:
        with patch.object(orders_helpers, "_broker_order_snapshot", snapshot):
            await rec.reconcile_once()
    finally:
        release_chase_hold(row.id)
    assert (await _get(db)).status == "CANCEL_FAILED"


async def test_a_fresh_unconfirmed_replacement_on_an_old_row_is_not_rejected(db, alerts):
    """A cached book from before the placement must not read as proof of absence."""
    from backend.api.routes import orders_no_id_guard as guard
    await _row(db, status="CANCEL_FAILED", broker_order_id="",
               created_at=datetime.now(timezone.utc) - timedelta(hours=1))
    async with db() as s:
        row = await s.get(AlgoOrder, 1)
        await s.commit()
    await order_replace._write_row(1, status="CANCEL_FAILED", note=order_replace.REPLACEMENT_UNCONFIRMED,
                                   ended_at=datetime.now(timezone.utc))
    assert guard.no_id_row_must_wait(await _get(db))
    with patch.object(guard, "find_order_id_by_tag", AsyncMock(return_value=(True, None))) as find:
        await rec.reconcile_once()
    find.assert_not_awaited()
    assert (await _get(db, row.id)).status == "CANCEL_FAILED"


async def test_reconciler_makes_no_broker_read_without_such_rows(db):
    await _row(db)
    with patch.object(orders_helpers, "_broker_order_snapshot", AsyncMock()) as snapshot:
        await rec.reconcile_once()
    snapshot.assert_not_called()


async def test_truth_about_an_id_the_row_no_longer_has_is_ignored(db):
    row = await _row(db)
    truth = await orders_helpers.get_broker_order_truth("B1", _book(B1="CANCELLED"))
    async with db() as s:   # a modify or chase moved the row to a new order
        (await s.get(AlgoOrder, row.id)).broker_order_id = "B2"
        await s.commit()
    assert await orders_helpers.apply_order_truth(row.id, truth) is False
    assert (await _get(db)).status == "OPEN"


# ── 3. chase-close reads held contracts once ────────────────────────────────

async def test_a_held_contract_costs_no_preflight(db, alerts):
    from backend.api.algo import actions_live as al
    await _row(db)
    rows = [{"account": ACCT, "tradingsymbol": SYM, "exchange": "NFO", "quantity": -50,
             "product": "NRML"}] * 3
    preflight, reads = AsyncMock(), []
    real = order_inflight._select_rows

    async def count(filters):
        reads.append(1)
        return await real(filters)

    with patch.object(al, "run_preflight", preflight), \
         patch.object(order_inflight, "_select_rows", count), \
         patch.object(order_inflight, "_log_skip", AsyncMock()), \
         patch.object(order_inflight, "_alert_refused", AsyncMock()) as alert, \
         patch.object(order_inflight, "_audit_skip", MagicMock()):
        tasks, _, _ = await al._chase_build_tasks(SimpleNamespace(id=1, slug="a"), rows)
    assert tasks == [] and len(reads) == 1
    preflight.assert_not_called()
    alert.assert_awaited_once()


async def test_a_loss_stop_is_not_skipped_so_it_can_still_take_over(db):
    from backend.api.algo import actions_live as al, order_takeover
    await _row(db)
    with patch.object(order_takeover, "order_class", AsyncMock(return_value="loss_stop")):
        assert await al._al_held_for_batch(SimpleNamespace(id=1), [{"account": ACCT}], None) == {}


# ── 5. session-end sweep ────────────────────────────────────────────────────

async def _sweep(statuses, **kw):
    async def run(fn, account, order_id):
        return statuses[order_id]
    with patch("backend.api.algo.chase._run", run), \
         patch("backend.api.algo.order_poll.reconcile_row_and_followup",
               AsyncMock(return_value=None)) as recon:
        await ts.tail_sweep_once(**kw)
    return recon


async def test_sweep_takes_todays_rows_and_keeps_quiet_about_them(db, alerts):
    await _row(db, created_at=datetime.now(timezone.utc) - timedelta(minutes=10))
    await _row(db, broker_order_id="NEW")            # too young: still being placed
    with patch.object(ts, "_past_session", return_value=False):
        recon = await _sweep({"B1": {"status": "OPEN"}})
    assert recon.await_count == 1
    alerts.assert_not_called()


async def test_sweep_never_settles_or_alerts_a_queued_after_market_order(db, alerts):
    await _row(db, created_at=datetime.now(timezone.utc) - timedelta(days=2))
    await _sweep({"B1": {"status": "AMO REQ RECEIVED"}})
    assert (await _get(db)).status == "OPEN"
    alerts.assert_not_called()


@pytest.mark.parametrize("over", [
    {"broker_order_id": ""}, {"superseded_broker_order_ids_json": '["B1"]'}])
async def test_sweep_does_not_settle_what_cannot_be_confirmed(db, alerts, over):
    await _row(db, created_at=datetime.now(timezone.utc) - timedelta(days=2), **over)
    recon = await _sweep({"B1": {"status": "CANCELLED"}})
    recon.assert_not_awaited()
    assert (await _get(db)).status == "OPEN"
    alerts.assert_called_once()


async def test_unreadable_old_rows_do_not_starve_newer_ones(db, alerts):
    old = datetime.now(timezone.utc) - timedelta(days=2)
    await _row(db, broker_order_id="B1", created_at=old)
    await _row(db, broker_order_id="B2", created_at=old)
    first = await _sweep({"B1": {}}, limit=1)
    second = await _sweep({"B2": {"status": "CANCELLED"}}, limit=1)
    first.assert_not_awaited()
    assert second.await_args.args[0].broker_order_id == "B2"


# ── 6. #228 item 1: a replacement whose row write fails keeps the hold ──────

def _new():
    return SimpleNamespace(symbol=SYM, exchange="NFO", side="BUY", product="NRML",
                           order_type="LIMIT", price=10.0, trigger=None, tag=None,
                           validity="DAY", old_price=10.0)


async def _modify(db, row, place):
    """`_replace` from the cancel on, with the row write failing."""
    live = {"status": "OPEN", "quantity": 50, "filled_quantity": 0, "variety": "regular"}
    stopped = SimpleNamespace(newly=0, filled=0, order_id="B1", status="CANCELLED")
    with patch.object(order_replace, "_write_row", AsyncMock(side_effect=RuntimeError("db"))) as w, \
         patch.object(order_replace, "_WRITE_WAIT_S", 0), \
         patch.object(order_replace.order_stop, "fetch_row", AsyncMock(return_value=row)), \
         patch.object(order_replace.order_stop, "broker_order", AsyncMock(return_value=live)), \
         patch.object(order_replace.order_stop, "stop_row", AsyncMock(return_value=stopped)), \
         patch.object(order_replace.order_stop, "contracts", lambda e, s, a, raw: int(raw)), \
         patch.object(order_replace, "_merge", return_value=_new()), \
         patch.object(order_replace, "_close_size", AsyncMock(return_value=(50, False))), \
         patch.object(order_replace, "_check_new_order", AsyncMock()), \
         patch.object(order_replace, "_new_variety", return_value="regular"), \
         patch.object(order_replace, "_place", place), \
         patch("backend.api.algo.chase._run", AsyncMock(side_effect=lambda fn, *a: fn(*a))), \
         patch("backend.api.algo.actions_live._al_modify_resolve_qty", AsyncMock(return_value=50)), \
         patch("backend.api.algo.fill_baseline.note_before_order", AsyncMock()):
        try:
            await order_replace._replace(MagicMock(), ACCT, "B1", row, {}, "regular", None)
        except order_replace.Refused:
            pass
    return w


@pytest.mark.parametrize("place", [
    MagicMock(return_value="B2"), MagicMock(side_effect=TimeoutError("reply lost"))],
    ids=["placed", "reply lost"])
async def test_failed_write_keeps_the_marker_and_no_old_answer_ends_the_row(db, alerts, place):
    row = await _row(db)
    writes = await _modify(db, row, place)
    assert writes.await_count == 3
    after = await _get(db)
    assert order_replace.PENDING_MARKER in after.detail and after.status == "OPEN"
    truth = await orders_helpers.get_broker_order_truth("B1", _book(B1="CANCELLED"))
    assert await orders_helpers.apply_order_truth(row.id, truth) is False
    from backend.api.routes.orders_postback import _pb_apply_status_to_row
    assert _pb_apply_status_to_row(after, new_status="CANCELLED", price=None) is False
    assert (await order_inflight.position_busy(ACCT, "NFO", SYM, "NRML")).order_id == row.id


# ── 6. #228 item 4: "CANCELLED AMO" stops a chase; EXPIRED re-places ────────

@pytest.mark.parametrize("status,signal", [("CANCELLED AMO", "killed"), ("CANCELLED", "killed"),
                                           ("EXPIRED", "cancelled_continue")])
async def test_chase_poll_reads_cancelled_amo_as_cancelled(status, signal):
    from backend.api.algo import chase, chase_poll
    result = chase.ChaseResult(account=ACCT, symbol=SYM, transaction_type="BUY", quantity=50)
    with patch.object(chase, "_run", AsyncMock(return_value={"status": status})), \
         patch.object(chase, "_emit_chase_terminal", AsyncMock()):
        out = await chase_poll._chase_poll_status(
            ACCT, "B1", chase.ChaseConfig(), SYM, "BUY", 50, result, 1, 50, None, lambda *a: None)
    assert out[0] == signal


async def test_replaced_id_and_marker_are_written_together_and_a_failure_raises(db):
    await _row(db)
    await order_replace._mark_replacing(1, "B1")
    assert order_replace.replacement_unwritten(await _get(db))
    with patch("backend.api.database.async_session", side_effect=RuntimeError("down")):
        with pytest.raises(RuntimeError):
            await order_replace._mark_replacing(1, "B1")


async def test_place_timeout_on_an_old_row_gets_the_full_grace(db, alerts):
    """The real chase path: the place call times out on a row created long ago.
    The no-id grace runs from that moment, so an older book cannot reject it."""
    from backend.api.algo import chase
    from backend.api.routes import orders_no_id_guard as guard
    await _row(db, broker_order_id="", next_attempt_at=time.time(),
               created_at=datetime.now(timezone.utc) - timedelta(hours=1))
    with patch("backend.shared.helpers.utils.is_prod_branch", return_value=True), \
         patch("backend.api.algo.agent_engine._symbol_exchange_open", return_value=True), \
         patch.object(chase, "_ch_seed_pre_fill_net_qty", AsyncMock()), \
         patch.object(chase, "_get_depth", MagicMock(return_value={
             "buy": [{"price": 10.0}], "sell": [{"price": 10.1}]})), \
         patch.object(chase, "_place_order", MagicMock(side_effect=TimeoutError("lost"))):
        await chase.chase_order(ACCT, SYM, "BUY", 50, cfg=chase.ChaseConfig(exchange="NFO"),
                                algo_order_id=1)
    after = await _get(db)
    assert (after.status, after.broker_order_id) == ("CANCEL_FAILED", None)
    assert guard.no_id_row_must_wait(after)
    with patch.object(guard, "find_order_id_by_tag", AsyncMock(return_value=(True, None))) as find:
        await rec.reconcile_once()
    find.assert_not_awaited()
    assert (await _get(db)).status == "CANCEL_FAILED"


async def test_absence_is_proven_only_on_a_freshly_read_book(db):
    from backend.api import cache
    from backend.api.routes import orders_no_id_guard as guard
    row = SimpleNamespace(id=1, symbol=SYM, transaction_type="BUY", basket_tag=None,
                          account=ACCT, detail="", created_at=datetime.now(timezone.utc),
                          superseded_broker_order_ids_json=None)
    landed = SimpleNamespace(order_id="NEW1", tag="rq-1", tradingsymbol=SYM,
                             transaction_type="BUY")
    books = [SimpleNamespace(rows=[]), SimpleNamespace(rows=[landed])]
    with patch.object(guard, "_fetch_book", AsyncMock(side_effect=books)), \
         patch.object(guard, "_book_proves_absence", return_value=True), \
         patch.object(cache, "invalidate", MagicMock()) as drop:
        assert await guard.find_order_id_by_tag(row) == (True, "NEW1")
    drop.assert_called_once_with("orders")
