"""Restart / HALT recovery through the real sweep and recovery functions: an
order cancelled outside the chase is never replaced, and recovery holds the row
while it cancels and relaunches (#212). Only broker calls and the chase loop
itself are stubbed."""
import asyncio
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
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
def _broker(db, status, on_cancel=None, book=None, tag="rq-1", broker_id="zerodha_kite"):
    """`status` is a callable giving the current broker answer for the order;
    `book` the account's other orders, or an error to raise."""
    from backend.api.algo import chase_recovery_guard as guard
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
         patch.object(guard, "_known_broker_id", lambda account: broker_id), \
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


def _other(order_id, state="OPEN", tag="rq-1", quantity=100, filled=0,
           side="BUY", symbol="SYM"):
    return {"order_id": order_id, "status": state, "tag": tag, "tradingsymbol": symbol,
            "transaction_type": side, "quantity": quantity, "filled_quantity": filled}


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


@pytest.mark.parametrize("state", ["REJECTED", "CANCELLED"])
async def test_an_ended_order_that_was_never_superseded_is_still_searched(db, alerts, state):
    await _add(db, _deferred())
    other = _other("B2")

    async def cancelled():
        other["status"] = "CANCELLED"

    with _broker(db, lambda: {**GONE, "status": state}, cancelled, book=[other]) as (launched, cancels):
        assert await _sweep_twice() == 1
    assert cancels == ["B2"] and len(launched) == 1
    assert (await _row(db)).broker_order_id == "B2"


@pytest.mark.parametrize("extra", [[], [_other("B2")]], ids=["alone", "with the live one"])
async def test_an_ended_tagged_order_that_never_filled_is_ignored(db, alerts, extra):
    await _add(db, _superseded())
    old = _other("R0", "REJECTED")

    async def cancelled():
        for o in extra:
            o["status"] = "CANCELLED"

    book = [old, *[dict(o) for o in extra]]
    extra = book[1:]
    with _broker(db, lambda: GONE, cancelled, book=book) as (launched, cancels):
        assert await _sweep_twice() == 1
    assert cancels == [o["order_id"] for o in extra] and len(launched) == 1
    assert (await _row(db)).broker_order_id == ("B2" if extra else "B1")


@pytest.mark.parametrize("own", [None, ""])
async def test_a_row_with_no_id_takes_over_the_order_it_placed(db, alerts, own):
    await _add(db, _deferred(broker_order_id=own))
    other = _other("B2")

    async def cancelled():
        other["status"] = "CANCELLED"

    with _broker(db, lambda: GONE, cancelled, book=[other]) as (launched, cancels):
        assert await _sweep_twice() == 1
    assert cancels == ["B2"] and len(launched) == 1
    assert (await _row(db)).broker_order_id == "B2"


@pytest.mark.parametrize("kw", [
    dict(broker_id="dhan"), dict(broker_id="groww"), dict(book=RuntimeError("down")),
], ids=["dhan", "groww", "book unreadable"])
async def test_a_row_with_no_id_places_nothing_without_proof(db, alerts, kw):
    await _add(db, _deferred(broker_order_id=None))
    with _broker(db, lambda: GONE, **kw) as (launched, cancels):
        assert await _sweep_twice() == 0
    assert launched == [] and cancels == []
    alerts.assert_called_once()


async def test_a_past_day_row_with_no_id_places_nothing(db, alerts):
    await _add(db, _deferred(broker_order_id=None,
                             created_at=datetime(2020, 1, 1, tzinfo=timezone.utc)))
    with _broker(db, lambda: GONE) as (launched, _):
        assert await _sweep_twice() == 0
    assert launched == []
    alerts.assert_called_once()


# ── released hold: the stuck-OPEN retry ──────────────────────────────────────

def _released(**kw):
    return _order(engine="live", broker_order_id="", filled_quantity=0,
                  transaction_type="SELL",
                  **{"intent": "close", "detail": "x · released by auto", **kw})


async def _stuck_pass(db, **kw):
    from backend.api.algo import order_release as rel
    ot._STUCK_OPEN_RETRIED.clear()
    ot._STUCK_OPEN_ALERTED.clear()
    released = AsyncMock()
    before = set(asyncio.all_tasks())
    with _broker(db, lambda: GONE, **kw) as (launched, cancels), \
         patch.object(rel, "_verify_close_still_valid_with_net",
                      AsyncMock(return_value=(True, "", 100))), \
         patch("backend.api.algo.order_release._verify_close_resume_after_fill_reconcile",
               AsyncMock(return_value="ok")), \
         patch.object(rel, "_chase_released", released):
        await ot._recover_stuck_open_agent_close_rows()
        await asyncio.gather(*(asyncio.all_tasks() - before))
        await _chases()
    return released, launched, cancels


@pytest.mark.parametrize("intent", ["close", None], ids=["close", "blank intent"])
async def test_a_released_hold_takes_over_the_order_already_placed(db, alerts, intent):
    await _add(db, _released(intent=intent))
    other = _other("B2", side="SELL")

    async def cancelled():
        other["status"] = "CANCELLED"

    released, launched, cancels = await _stuck_pass(db, on_cancel=cancelled, book=[other])
    released.assert_not_called()
    assert cancels == [] and launched == []          # left to the deferred sweep
    row = await _row(db)
    assert (row.broker_order_id, row.intent) == ("B2", "close") and row.next_attempt_at
    assert ot._HALT_DEFERRED_LIVE_CHASE_ROWS == {1}
    check = AsyncMock(return_value="ok")
    with _broker(db, lambda: GONE, cancelled, book=[other]) as (launched, cancels), \
         patch("backend.api.algo.order_release._verify_close_resume_after_fill_reconcile", check):
        assert await ot._recover_halt_deferred_live_chases_once() == 1
        await _chases()
    check.assert_awaited_once()
    assert cancels == ["B2"] and len(launched) == 1


async def test_a_taken_over_close_waits_while_trading_is_halted(db, alerts):
    await _add(db, _released())
    other = _other("B2", side="SELL")
    await _stuck_pass(db, book=[other])
    with _broker(db, lambda: GONE, book=[other]) as (launched, cancels), \
         patch("backend.shared.helpers.utils.is_prod_branch", return_value=True), \
         patch("backend.shared.helpers.settings.get_bool_fresh", AsyncMock(return_value=True)):
        assert await ot._recover_halt_deferred_live_chases_once() == 0
    assert launched == [] and cancels == []
    assert ot._HALT_DEFERRED_LIVE_CHASE_ROWS == {1}


async def test_a_released_close_that_already_filled_is_finished_not_refused(db, alerts):
    from backend.api.algo import order_release as rel
    await _add(db, _released())
    other = _other("B2", "COMPLETE", filled=100, side="SELL")
    await _stuck_pass(db, book=[other])
    flat = AsyncMock(return_value=(False, "position already flat", 0))
    with _broker(db, lambda: GONE, book=[other]) as (launched, cancels), \
         patch.object(rel, "_verify_close_still_valid_with_net", flat):
        assert await ot._recover_halt_deferred_live_chases_once() == 1
        await _chases()
    assert cancels == [] and [c["already_filled"] for c in launched] == [100]  # finalises only
    alerts.assert_not_called()


async def test_one_failed_book_read_does_not_strand_a_released_close(db, alerts):
    await _add(db, _released())
    released, _, _ = await _stuck_pass(db, book=RuntimeError("down"))
    released.assert_not_called()
    from backend.api.algo import order_release as rel
    before = set(asyncio.all_tasks())
    resumed = AsyncMock()
    with _broker(db, lambda: GONE, tag="rq-9"), \
         patch.object(rel, "_verify_close_still_valid_with_net",
                      AsyncMock(return_value=(True, "", 100))), \
         patch.object(rel, "_chase_released", resumed):
        await ot._recover_stuck_open_agent_close_rows()   # second pass, sets kept
        await asyncio.gather(*(asyncio.all_tasks() - before))
    resumed.assert_awaited_once()
    alerts.assert_called_once()


@pytest.mark.parametrize("kw", [
    dict(broker_id="dhan"), dict(book=RuntimeError("down")),
    dict(book=[_other("B2", side="SELL"), _other("B3", side="SELL")]),
], ids=["dhan", "book unreadable", "two orders"])
async def test_a_released_hold_places_nothing_without_proof(db, alerts, kw):
    await _add(db, _released())
    released, launched, cancels = await _stuck_pass(db, **kw)
    released.assert_not_called()
    assert launched == [] and cancels == []
    alerts.assert_called_once()


async def test_a_released_hold_with_a_proven_empty_book_resumes(db, alerts):
    await _add(db, _released())
    released, _, _ = await _stuck_pass(db, tag="rq-9")
    released.assert_awaited_once()


# ── third review round ───────────────────────────────────────────────────────

@pytest.mark.parametrize("accounts,expected", [
    ([{"account": "TEST001", "broker_id": "zerodha_kite", "conn_cls": "KiteConnection"}], ""),
    # conn_service fills in the Kite default for an untyped account
    ([{"account": "TEST001", "broker_id": "zerodha_kite", "conn_cls": "DhanConnection"}], None),
    ([{"account": "TEST001", "broker_id": "zerodha_kite", "conn_cls": "GrowwConnection"}], None),
    ([{"account": "TEST001", "broker_id": "zerodha_kite"}], None),
    ([{"account": "TEST001", "broker_id": ""}], None),      # type missing: defaults to Kite
    ([{"account": "OTHER", "broker_id": "zerodha_kite"}], None),
    ([{"account": "TEST001", "broker_id": "dhan"}], None),
], ids=["kite", "dhan default-typed", "groww default-typed", "no class",
        "type missing", "not loaded", "dhan"])
async def test_absence_needs_a_known_account_type_in_conn_service_mode(alerts, accounts, expected):
    from backend.api.algo import chase_recovery_guard as guard
    from backend.brokers import registry
    from backend.brokers.client.remote_broker import RemoteBroker
    from backend.brokers.connections import Connections
    row = _deferred(broker_order_id=None)
    with patch("backend.brokers.client.is_cutover_on", return_value=True), \
         patch("backend.brokers.client.remote_broker.list_remote_accounts",
               return_value=accounts), \
         patch.object(Connections(), "conn", {}), \
         patch.object(Connections(), "_broker_id_map", {}, create=True), \
         patch.dict(registry._REMOTE_BROKER_ID_CACHE, {}, clear=True), \
         patch.object(RemoteBroker, "orders", lambda self: []):
        assert await guard.unsaved_order(row, "") == expected


@pytest.mark.parametrize("kw", [dict(side="SELL"), dict(symbol="OTHER")], ids=["side", "symbol"])
async def test_a_tagged_order_for_another_leg_places_nothing_and_alerts(db, alerts, kw):
    await _add(db, _superseded())
    with _broker(db, lambda: GONE, book=[_other("B2", **kw)]) as (launched, cancels):
        assert await _sweep_twice() == 0
    assert launched == [] and cancels == []
    alerts.assert_called_once()
    assert (await _row(db)).broker_order_id == "B1"


async def test_an_order_recovery_cancelled_needs_no_lookup(db, alerts):
    from backend.api.algo import chase_recovery_guard as guard
    await _add(db, _deferred())
    guard.cancel_sent("B1")
    with _broker(db, lambda: GONE, broker_id="dhan", tag="") as (launched, _):
        assert await _sweep_twice() == 1
    assert len(launched) == 1
    alerts.assert_not_called()


@pytest.mark.parametrize("row_kw,handed", [
    (dict(detail="x · released by auto"), True),
    (dict(detail="x · released by op at t (resuming chase)"), True),  # may be an opening order
    (dict(next_attempt_at=1.0), True),
    (dict(), False),                                          # a plain ticket order
], ids=["released hold", "released rejection hold", "chased", "not chased"])
async def test_the_active_chases_route_hands_an_adopted_order_to_recovery(db, row_kw, handed):
    from backend.api.routes import orders, orders_no_id_guard as g
    ot._HALT_DEFERRED_LIVE_CHASE_ROWS.clear()
    await _add(db, _order(engine="live", broker_order_id=None,
                          created_at=datetime(2020, 1, 1, tzinfo=timezone.utc), **row_kw))
    with patch.object(g, "find_order_id_by_tag", AsyncMock(return_value=(True, "B2"))):
        assert await orders._rco_reconcile_no_id_row(await _row(db)) is False
    row = await _row(db)
    assert row.broker_order_id == "B2"
    assert (ot._HALT_DEFERRED_LIVE_CHASE_ROWS == {1}) is handed
    assert bool(row.next_attempt_at) is handed
    assert (row.intent == "close") is (row_kw.get("detail") == "x · released by auto")


async def test_restart_recovery_of_an_expiry_close_keeps_its_tier_and_hold_fields(db, alerts):
    from backend.api.routes.orders_helpers import _live_chase_config
    await _add(db, _deferred(superseded_broker_order_ids_json='["B1"]',
                             detail="Pending: expiry close (held by default) · chase tier LOW"))
    with _broker(db, lambda: GONE) as (launched, _), \
         patch("backend.api.algo.order_release._verify_close_resume_after_fill_reconcile",
               AsyncMock(return_value="ok")):
        assert await _sweep_twice() == 1
    cfg = launched[0]["cfg"]
    low = _live_chase_config("low")
    assert (cfg.interval_seconds, cfg.max_attempts) == (low.interval_seconds, low.max_attempts)
    assert cfg.intent == "close" and cfg.rejection_hold_policy


# ── fourth review round ──────────────────────────────────────────────────────

@pytest.mark.parametrize("conn_cls,expected", [
    ("KiteConnection", (True, None)), ("DhanConnection", (False, None)),
], ids=["kite", "default-typed dhan"])
async def test_a_default_typed_account_never_proves_a_row_rejected(conn_cls, expected):
    from backend.api.routes import orders_no_id_guard as g
    from backend.brokers import registry
    from backend.brokers.connections import Connections
    accounts = [{"account": "TEST001", "broker_id": "zerodha_kite", "conn_cls": conn_cls}]
    row = _deferred(broker_order_id=None)
    with patch("backend.brokers.client.is_cutover_on", return_value=True), \
         patch("backend.brokers.client.remote_broker.list_remote_accounts",
               return_value=accounts), \
         patch.object(Connections(), "conn", {}), \
         patch.object(Connections(), "_broker_id_map", {}, create=True), \
         patch.dict(registry._REMOTE_BROKER_ID_CACHE, {}, clear=True), \
         patch("backend.api.background.is_any_segment_open_cached", return_value=True), \
         patch.object(g, "_fetch_book",
                      AsyncMock(return_value=SimpleNamespace(rows=[], stale_accounts=[]))):
        assert await g.find_order_id_by_tag(row) == expected


@pytest.mark.parametrize("intent,resumed", [(None, False), ("open", False), ("close", True)])
async def test_a_released_rejection_hold_is_never_forced_to_a_close(db, alerts, intent, resumed):
    await _add(db, _released(intent=intent,
                             detail="x · released by op at t (resuming chase)"))
    released, launched, _ = await _stuck_pass(db, tag="rq-9")
    assert released.await_count == (1 if resumed else 0) and launched == []
    assert alerts.call_count == (0 if resumed else 1)
    assert (await _row(db)).intent == intent


async def test_a_chased_row_is_marked_before_its_first_placement(db, alerts):
    """A crash between the first placement and saving its id: a restart finds the row."""
    await _add(db, _order(engine="live", broker_order_id=None, filled_quantity=0,
                          created_at=datetime.now(timezone.utc)))
    marked = []

    async def run(fn, *args):
        if fn is chase._get_depth:
            return {"buy": [{"price": 100.0, "quantity": 100}],
                    "sell": [{"price": 100.05, "quantity": 100}]}
        if fn is chase._place_order:
            marked.append((await _row(db)).next_attempt_at)
            raise asyncio.CancelledError            # the process dies here
        return None

    with patch.object(chase_state._c, "_async_session", db), \
         patch("backend.shared.helpers.utils.is_prod_branch", return_value=True), \
         patch("backend.api.algo.agent_engine._symbol_exchange_open", return_value=True), \
         patch("backend.api.algo.agent_engine._build_now_ctx", return_value={}), \
         patch.object(chase, "_ch_seed_pre_fill_net_qty", AsyncMock()), \
         patch.object(chase, "_get_broker", lambda account: SimpleNamespace()), \
         patch.object(chase, "_run", run), pytest.raises(asyncio.CancelledError):
        await chase.chase_order("TEST001", "SYM", "BUY", 100, algo_order_id=1,
                                cfg=chase.ChaseConfig(exchange="NFO", interval_seconds=0))
    assert marked and marked[0]


async def test_boot_recovery_checks_a_never_placed_close_against_the_position(db, alerts):
    await _add(db, _deferred(broker_order_id=None, intent="close", agent_id=5, source="agent:x",
                             created_at=datetime.now(timezone.utc) - timedelta(minutes=3)))
    check = AsyncMock(return_value="fail")
    with _broker(db, lambda: GONE) as (launched, _), \
         patch("backend.api.algo.order_release._verify_close_resume_after_fill_reconcile", check):
        await ot.recover_live_chases()
        await _chases()
    check.assert_awaited_once()
    assert launched == []


# ── a restart seconds after the crash ────────────────────────────────────────

def _young(**kw):
    return _deferred(broker_order_id=None,
                     created_at=datetime.now(timezone.utc) - timedelta(seconds=5), **kw)


@pytest.mark.parametrize("kw,launches,cancels_expected,alerted,order_id", [
    (dict(book=[_other("B2")]), 1, ["B2"], 0, "B2"),
    (dict(tag="rq-9"), 1, [], 0, None),
    (dict(broker_id="dhan", tag="rq-9"), 0, [], 1, None),
], ids=["tagged order found", "proven absent", "dhan"])
async def test_a_row_seconds_old_at_boot_is_recovered_by_the_sweep(
        db, alerts, kw, launches, cancels_expected, alerted, order_id):
    ot._HALT_DEFERRED_LIVE_CHASE_ROWS.clear()
    await _add(db, _young(intent="close", agent_id=5, source="agent:x"))

    async def cancelled():
        for o in kw.get("book", []):
            o["status"] = "CANCELLED"

    with _broker(db, lambda: GONE, cancelled, **kw) as (launched, cancels), \
         patch("backend.api.algo.order_release._verify_close_resume_after_fill_reconcile",
               AsyncMock(return_value="ok")):
        await ot.recover_live_chases()
        await _chases()
        assert launched == []                       # never resumed at boot
        await ot._recover_halt_deferred_live_chases_once()
        await _chases()
    assert len(launched) == launches and cancels == cancels_expected
    assert alerts.call_count == alerted
    assert (await _row(db)).broker_order_id == order_id


async def test_a_released_close_has_one_owner_at_boot(db, alerts):
    await _add(db, _released(next_attempt_at=1.0,
                             created_at=datetime.now(timezone.utc) - timedelta(minutes=3)))
    ot._HALT_DEFERRED_LIVE_CHASE_ROWS.clear()
    with _broker(db, lambda: GONE, tag="rq-9") as (launched, _):
        await ot.recover_live_chases()
        await _chases()
    assert launched == [] and ot._HALT_DEFERRED_LIVE_CHASE_ROWS == set()
    released, _, _ = await _stuck_pass(db, tag="rq-9")
    released.assert_awaited_once()


@pytest.mark.parametrize("kw", [dict(side="SELL"), dict(symbol="OTHER")], ids=["side", "symbol"])
async def test_a_tagged_order_for_another_leg_never_rejects_the_row(kw):
    from backend.api.routes import orders_no_id_guard as g
    book = SimpleNamespace(rows=[SimpleNamespace(
        order_id="B2", tag="rq-1", tradingsymbol=kw.get("symbol", "SYM"),
        transaction_type=kw.get("side", "BUY"))], stale_accounts=[])
    with patch.object(g, "_fetch_book", AsyncMock(return_value=book)), \
         patch.object(g, "_book_proves_absence", return_value=True):
        assert await g.find_order_id_by_tag(_deferred(broker_order_id=None)) == (False, None)


@pytest.mark.parametrize("error", [None, "read timed out"], ids=["confirm timeout", "error"])
async def test_an_abandoned_ticket_chase_is_never_resumed_after_a_restart(db, alerts, error):
    from backend.api.algo import kill_intent
    from backend.api.routes import orders_helpers as oh
    await _add(db, _deferred(broker_order_id=None))

    async def stalled(**kw):
        if error:
            kw["on_event"]("error", {"error": error})
        await asyncio.sleep(0.2)

    with patch.object(chase, "chase_order", stalled), \
         patch.object(oh, "_LIVE_CHASE_CONFIRM_TIMEOUT_S", 0.05), \
         patch("backend.api.database.async_session", db), \
         pytest.raises(RuntimeError):
        await oh._start_live_chase("TEST001", "SYM", "NFO", "BUY", 100, "low",
                                   algo_order_id=1)
    assert kill_intent.has_kill_intent(await _row(db))
    await asyncio.gather(*list(oh._LIVE_CHASE_TASKS), return_exceptions=True)


# ── a ticket that never reached the broker ───────────────────────────────────

_RESENT = [dict(_other("B9", tag="rq-9"), status="OPEN")]   # the operator's resubmission


def _never_sent(**kw):
    return _deferred(broker_order_id=None, **kw)


@pytest.mark.parametrize("kw", [
    dict(), dict(intent="close", agent_id=1, source="ticket"), dict(agent_id=5, source="agent:x"),
    dict(intent="close", source="basket", basket_tag="rb-bk-aaaaaaaaaaaa"),
    dict(intent="close", agent_id=1, source="agent:x", detail="[LIVE-TICKET] manual BUY"),
], ids=["opening ticket", "close ticket", "agent opening", "basket leg", "forged source"])
async def test_a_row_that_never_had_an_order_is_settled_not_placed(db, alerts, kw):
    await _add(db, _never_sent(**kw))
    with _broker(db, lambda: GONE, book=_RESENT) as (launched, cancels), \
         patch("backend.api.routes.orders_row_notify._adopt_broker_id", new=AsyncMock()):
        assert await _sweep_twice() == 0
    assert launched == [] and cancels == []
    row = await _row(db)
    assert row.status == "REJECTED" and "never reached the broker" in row.detail
    alerts.assert_called_once()
    assert "place it again if still wanted" in alerts.call_args.kwargs["error"]


@pytest.mark.parametrize("kw", [
    dict(agent_id=5, source="agent:x"),
    dict(detail="Pending: expiry close (held by default) · chase tier LOW"),
], ids=["agent close", "expiry close"])
async def test_an_agent_or_expiry_close_that_never_had_an_order_resumes(db, alerts, kw):
    await _add(db, _never_sent(intent="close", **kw))
    check = AsyncMock(return_value="ok")
    with _broker(db, lambda: GONE, tag="rq-9") as (launched, _), \
         patch("backend.api.algo.order_release._verify_close_resume_after_fill_reconcile", check):
        assert await _sweep_twice() == 1
    check.assert_awaited_once()
    assert len(launched) == 1


# ── kill intent ──────────────────────────────────────────────────────────────

async def test_a_killed_row_is_not_resumed_by_the_stuck_open_check(db, alerts):
    from backend.api.algo import order_release as rel
    await _add(db, _released(detail="x · released by auto · [KILL-INTENT]"))
    still_valid = AsyncMock(return_value=(True, "", 100))
    with patch("backend.api.database.async_session", db), \
         patch.object(rel, "_verify_close_still_valid_with_net", still_valid):
        assert await rel._verify_stuck_open_resume(1, actor="auto-release") == "skip"


def _killed(**kw):
    return _deferred(detail="x · [KILL-INTENT]", **{"broker_order_id": None, **kw})


@pytest.mark.parametrize("age_s", [5, 600], ids=["young row", "older row"])
async def test_recovery_cancels_the_late_order_of_a_killed_row(db, alerts, age_s):
    ot._HALT_DEFERRED_LIVE_CHASE_ROWS.clear()
    await _add(db, _killed(created_at=datetime.now(timezone.utc) - timedelta(seconds=age_s)))
    with _broker(db, lambda: GONE, book=[_other("B2")]) as (launched, cancels):
        await ot.recover_live_chases()
        await ot._recover_halt_deferred_live_chases_once()
    assert cancels == ["B2"] and launched == []
    assert (await _row(db)).broker_order_id == "B2"
    alerts.assert_called_once()


@pytest.mark.parametrize("kw", [
    dict(broker_id="dhan", tag="rq-9"), dict(book=RuntimeError("down")),
    dict(book=[_other("B2", side="SELL")]), dict(book=[_other("B2", "COMPLETE", filled=100)]),
], ids=["dhan", "book unreadable", "other leg", "filled"])
async def test_recovery_alerts_when_it_cannot_cancel_for_a_killed_row(db, alerts, kw):
    await _add(db, _killed())
    with _broker(db, lambda: GONE, **kw) as (launched, cancels):
        await ot.recover_live_chases()                # a young row goes to the sweep
        await ot._recover_halt_deferred_live_chases_once()
    assert cancels == [] and launched == []
    alerts.assert_called_once()


async def test_a_killed_row_with_nothing_resting_stays_quiet(db, alerts):
    await _add(db, _killed())
    with _broker(db, lambda: GONE, tag="rq-9") as (launched, cancels):
        await ot.recover_live_chases()                # a young row goes to the sweep
        await ot._recover_halt_deferred_live_chases_once()
    assert cancels == [] and launched == []
    alerts.assert_not_called()


# ── rows as the real writers make them ───────────────────────────────────────

async def _agent_close_row(db):
    from backend.api.algo.actions import _write_live_order
    agent = SimpleNamespace(id=1, slug="expiry-close", name=None)
    with patch("backend.api.database.async_session", db), \
         patch("backend.api.algo.order_events.write_event", AsyncMock()):
        return await _write_live_order(agent, "close_position", {
            "account": "TEST001", "symbol": "SYM", "exchange": "NFO", "side": "BUY",
            "qty": 100}, status="OPEN", intent="close")


async def _ticket_close_row(db):
    from backend.api.routes.orders_place import _ticket_persist_live_algo_order
    data = SimpleNamespace(price=None, exchange="NFO", strategy_id=None, product="NRML",
                           intent="close", source=None, mcp_request_id=None, target_pct=None,
                           chase=False, order_type="LIMIT")
    with patch("backend.api.database.async_session", db), \
         patch("backend.api.algo.agent_engine.get_agent_id_by_slug", AsyncMock(return_value=1)):
        return await _ticket_persist_live_algo_order(
            data, SimpleNamespace(scope={}), "TEST001", "SYM", "BUY", 100)


@pytest.mark.parametrize("writer,resumes", [
    (_agent_close_row, True), (_ticket_close_row, False),
], ids=["agent close", "ticket close with the manual agent id"])
async def test_only_an_agent_written_close_resumes(db, alerts, writer, resumes):
    from backend.api.algo import chase_recovery_guard as guard
    assert await writer(db) == 1
    row = await _row(db)
    assert (row.agent_id, row.intent) == (1, "close")
    assert guard.never_sent(row) is not resumes


async def test_a_young_killed_row_is_cancelled_even_while_halted(db, alerts):
    ot._HALT_DEFERRED_LIVE_CHASE_ROWS.clear()
    await _add(db, _killed(created_at=datetime.now(timezone.utc) - timedelta(seconds=5)))
    with _broker(db, lambda: GONE, book=[_other("B2")]) as (launched, cancels), \
         patch("backend.shared.helpers.utils.is_prod_branch", return_value=True), \
         patch("backend.shared.helpers.settings.get_bool_fresh", AsyncMock(return_value=True)):
        await ot.recover_live_chases()
        await ot._recover_halt_deferred_live_chases_once()
    assert cancels == ["B2"] and launched == []
    alerts.assert_called_once()


async def test_a_replaced_order_of_a_killed_row_raises_no_alert(db, alerts):
    await _add(db, _killed(broker_order_id="B1", superseded_broker_order_ids_json='["B0"]'))
    with _broker(db, lambda: GONE, book=[_other("B0", "CANCELLED", filled=5)]) as (_, cancels):
        await ot.recover_live_chases()
        await ot._recover_halt_deferred_live_chases_once()
    assert cancels == []
    alerts.assert_not_called()
