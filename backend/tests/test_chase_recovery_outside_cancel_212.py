"""Restart / HALT recovery through the real sweep and recovery functions: an
order cancelled outside the chase is never replaced, and recovery holds the row
while it cancels and relaunches (#212). Only broker calls and the chase loop
itself are stubbed."""
import asyncio
from contextlib import contextmanager
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from backend.api.algo import chase, chase_state
from backend.api.background_tasks import order_tasks as ot
from backend.tests.test_lot_booking_exactly_once_211 import (  # noqa: F401
    _add, _order, _row, alerts, db,
)

pytestmark = pytest.mark.asyncio

OPEN = {"status": "OPEN", "quantity": 100, "filled_quantity": 0}
GONE = {"status": "CANCELLED", "quantity": 100, "filled_quantity": 0}


@pytest.fixture(autouse=True)
def _clean():
    from backend.api.algo import chase_recovery_guard as guard

    def clear():
        ot._HALT_DEFERRED_LIVE_CHASE_ROWS.clear()
        chase._KILLED_ORDER_IDS.clear()
        chase._KILLED_ALGO_ORDER_IDS.clear()
        chase._ACTIVE_CHASE_REFCOUNT.clear()
        chase_state._HELD.clear()
        guard._ALERTED.clear()
        guard._CANCEL_SENT.clear()
    clear()
    yield
    clear()


@contextmanager
def _broker(db, status, on_cancel=None, book=None, tag="rq-1"):
    """`status` is a callable giving the current broker answer for the order;
    `book` the account's other orders, or an error to raise."""
    launched, cancels = [], []

    def orders():
        if isinstance(book, Exception):
            raise book
        return [{"order_id": "B1", "tag": tag, **status()}, *(book or [])]

    async def run(fn, *args):
        if fn is chase._cancel_order:
            cancels.append(args[1])
            if on_cancel:
                await on_cancel()
            return None
        if fn is orders:
            return orders()
        if args[1:] and args[1] != "B1":
            return next(o for o in book if o["order_id"] == args[1])
        return status()

    async def loop_stub(**kw):
        launched.append({**kw, "held": chase.is_chase_active(kw["algo_order_id"]),
                         "row": (await _row(db)).status})

    async def snapshot():
        return {"B1": {**status(), "order_id": "B1", "average_price": 0}}

    with patch.object(ot, "async_session", db), \
         patch.object(chase_state._c, "_async_session", db), \
         patch("backend.shared.helpers.utils.is_prod_branch", return_value=False), \
         patch("backend.api.routes.orders_helpers._broker_order_snapshot", snapshot), \
         patch.object(chase, "_run", run), \
         patch.object(chase, "_get_broker", lambda account: SimpleNamespace(orders=orders)), \
         patch.object(chase, "_CH_CANCEL_CONFIRM_WAIT_S", 0), \
         patch.object(chase, "chase_order", loop_stub):
        yield launched, cancels


def _deferred(**kw):
    return _order(engine="live", filled_quantity=0, next_attempt_at=1.0,
                  created_at=kw.pop("created_at", datetime.now(timezone.utc)), **kw)


async def _sweep_twice():
    ot._HALT_DEFERRED_LIVE_CHASE_ROWS.add(1)
    n = 0
    for _ in range(2):
        n += await ot._recover_halt_deferred_live_chases_once()
        await _chases()
    return n


async def _chases():
    from backend.api.routes.orders_helpers import _LIVE_CHASE_TASKS
    await asyncio.gather(*list(_LIVE_CHASE_TASKS))
    await asyncio.sleep(0)                       # done callbacks


async def test_an_order_cancelled_at_the_broker_is_settled_not_replaced(db, alerts):
    await _add(db, _deferred())
    with _broker(db, lambda: GONE) as (launched, cancels):
        assert await _sweep_twice() == 0
    assert launched == [] and cancels == []
    assert (await _row(db)).status == "CANCELLED"
    assert ot._HALT_DEFERRED_LIVE_CHASE_ROWS == set()
    alerts.assert_called_once()
    assert not chase.is_chase_active(1)


async def test_boot_recovery_does_not_replace_an_outside_cancel(db, alerts):
    await _add(db, _deferred(created_at=datetime(2020, 1, 1, tzinfo=timezone.utc)))
    with _broker(db, lambda: GONE) as (launched, _):
        await ot.recover_live_chases()
        await _chases()
    assert launched == []
    assert (await _row(db)).status == "CANCELLED"


async def test_an_id_the_chase_cancelled_is_replaced(db, alerts):
    await _add(db, _deferred(superseded_broker_order_ids_json='["B1"]'))
    with _broker(db, lambda: GONE) as (launched, _):
        assert await _sweep_twice() == 1
    assert len(launched) == 1
    alerts.assert_not_called()


async def test_recovery_holds_the_row_through_its_own_cancel(db, alerts):
    from backend.api.routes.orders_postback import _pb_event_kite
    await _add(db, _deferred())
    state = dict(OPEN)

    async def postback():
        state.update(GONE)
        await _pb_event_kite(order_id="B1", tradingsymbol="X", txn="BUY", qty=100, price=0,
                             status="CANCELLED", status_msg="", account="TEST001")

    with _broker(db, lambda: state, postback) as (launched, cancels):
        assert await _sweep_twice() == 1
    assert cancels == ["B1"]
    assert [(c["held"], c["row"]) for c in launched] == [(True, "OPEN")]
    assert '"B1"' in (await _row(db)).superseded_broker_order_ids_json
    assert not chase.is_chase_active(1)          # released when the chase ended


@pytest.mark.parametrize("how", ["killed", "ended"])
async def test_a_row_stopped_during_recovery_is_not_relaunched(db, alerts, how):
    await _add(db, _deferred())
    state = dict(OPEN)

    async def operator():
        state.update(GONE)
        if how == "killed":
            chase.mark_order_killed(1)
        else:
            async with db() as s:
                from backend.api.models import AlgoOrder
                (await s.get(AlgoOrder, 1)).status = "CANCELLED"
                await s.commit()

    with _broker(db, lambda: state, operator) as (launched, _):
        assert await _sweep_twice() == 0
    assert launched == [] and not chase.is_chase_active(1)
    assert ot._HALT_DEFERRED_LIVE_CHASE_ROWS == set()


@pytest.mark.parametrize("answer", [{}, OPEN], ids=["unreadable", "cancel unconfirmed"])
async def test_an_unclear_state_places_nothing_and_alerts_once(db, alerts, answer):
    await _add(db, _deferred())
    with _broker(db, lambda: answer) as (launched, _):
        assert await _sweep_twice() == 0
    assert launched == [] and not chase.is_chase_active(1)
    assert ot._HALT_DEFERRED_LIVE_CHASE_ROWS == {1}
    alerts.assert_called_once()
    assert '"B1"' not in ((await _row(db)).superseded_broker_order_ids_json or "")


async def test_a_cancel_that_lands_late_is_still_recovery_s_own(db, alerts):
    await _add(db, _deferred())
    state = dict(OPEN)
    with _broker(db, lambda: state) as (launched, _):
        ot._HALT_DEFERRED_LIVE_CHASE_ROWS.add(1)
        assert await ot._recover_halt_deferred_live_chases_once() == 0
        state.update(GONE)
        assert await ot._recover_halt_deferred_live_chases_once() == 1
        await _chases()
    assert len(launched) == 1


async def test_a_cold_lot_row_is_left_alone_until_the_lot_loads(db, alerts):
    await _add(db, _deferred(exchange="MCX", symbol="CRUDEOIL27JANFUT",
                             created_at=datetime(2020, 1, 1, tzinfo=timezone.utc)))
    state, warm = dict(OPEN), {"on": False}

    async def read(cfg, symbol, account, raw):
        return raw if warm["on"] else None

    async def gone():
        state.update(GONE)

    with _broker(db, lambda: state, gone) as (launched, cancels), \
         patch("backend.api.algo.chase_poll._ch_read_filled", read):
        await ot.recover_live_chases()
        assert await ot._recover_halt_deferred_live_chases_once() == 0
        assert cancels == [] and launched == []
        assert ot._HALT_DEFERRED_LIVE_CHASE_ROWS == {1}
        warm["on"] = True
        assert await ot._recover_halt_deferred_live_chases_once() == 1
        await _chases()
    assert cancels == ["B1"] and len(launched) == 1


def _other(order_id, state="OPEN", tag="rq-1", quantity=100, filled=0):
    return {"order_id": order_id, "status": state, "tag": tag,
            "quantity": quantity, "filled_quantity": filled}


def _superseded():
    return _deferred(superseded_broker_order_ids_json='["B1"]')


async def test_an_unsaved_replacement_is_recovered_not_doubled(db, alerts):
    """Restart after the replacement was placed but before its id was saved."""
    await _add(db, _superseded())
    unsaved = _other("B2", quantity=100, filled=0)

    async def cancelled():
        unsaved["status"] = "CANCELLED"

    with _broker(db, lambda: GONE, cancelled, book=[unsaved]) as (launched, cancels):
        assert await _sweep_twice() == 1
    assert cancels == ["B2"] and len(launched) == 1
    row = await _row(db)
    assert row.broker_order_id == "B2"
    assert '"B2"' in row.superseded_broker_order_ids_json


async def test_an_unsaved_replacement_that_filled_places_nothing_more(db, alerts):
    await _add(db, _superseded())
    with _broker(db, lambda: GONE, book=[_other("B2", "COMPLETE", filled=100)]) as (launched, cancels):
        await _sweep_twice()
    assert cancels == [] and [c["already_filled"] for c in launched] == [100]


@pytest.mark.parametrize("book,tag", [
    (RuntimeError("book down"), "rq-1"),
    ([_other("B2"), _other("B3")], "rq-1"),
    ([], ""),                                       # Dhan / Groww books carry no tag
], ids=["book unreadable", "two unknown orders", "no tags"])
async def test_no_certain_book_places_nothing_and_alerts_once(db, alerts, book, tag):
    await _add(db, _superseded())
    with _broker(db, lambda: GONE, book=book, tag=tag) as (launched, cancels):
        assert await _sweep_twice() == 0
    assert launched == [] and cancels == []
    assert ot._HALT_DEFERRED_LIVE_CHASE_ROWS == {1}
    alerts.assert_called_once()


async def test_another_row_s_order_is_not_taken_over(db, alerts):
    await _add(db, _superseded())
    with _broker(db, lambda: GONE, book=[_other("B9", tag="rq-9")]) as (launched, cancels):
        assert await _sweep_twice() == 1
    assert cancels == [] and len(launched) == 1
    assert (await _row(db)).broker_order_id == "B1"


async def test_the_recovery_hold_passes_to_the_chase_without_doubling():
    chase_state.hold_chase_active(7)
    chase_state._ch_mark_chase_active(7)          # what chase_order does first
    chase_state.release_chase_hold(7)             # already handed over: no-op
    assert chase.is_chase_active(7)
    chase_state._ch_mark_chase_inactive(7)
    assert not chase.is_chase_active(7)
