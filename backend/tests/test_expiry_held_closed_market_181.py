"""#181: the after-close report lists what the broker book holds after netting,
and no order stays HELD once its market has closed or cycle 2 runs."""
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

from backend.api.algo import chase as _chase  # noqa: F401  (import order)
from backend.api.algo import expiry_cycle_offsets, expiry_cycles as ec, expiry_escalation
from backend.api.algo import expiry_cycle_stage  # noqa: F401  (cycle 2 clearing lives there)
from backend.api.algo import expiry_held_sweep as sweep, expiry_stale_hold as sh, order_release
from backend.api.algo import expiry_terminal_check as tc, expiry_terminal_legs as tl
from backend.api.algo.expiry_close_resume import EXPIRY_HOLD_REASON, staging_detail
from backend.api.algo.expiry_operator_cancel import is_operator_cancelled_hold
from backend.brokers import broker_apis
from backend.tests.expiry_report_helpers import morning, patch_hold_store
from backend.tests.test_expiry_terminal_close_day_157 import INSTRUMENTS, PRICES, _Book, _fut, _resolver

IST = ZoneInfo("Asia/Kolkata")
A1, A2 = "ZG0001", "ZJ0002"
LEG = "GOLD26DEC124000CE"                      # expires 29 Dec, ITM
FUT = "GOLD26DECFUT"
CLOSE = datetime(2026, 12, 29, 23, 55, tzinfo=IST).astimezone(timezone.utc)
DETAIL = staging_detail(EXPIRY_HOLD_REASON, "CHASE_MED")


def _ist(day, hh, mm=0):
    return datetime(2026, 12, day, hh, mm, tzinfo=IST)


def _row(i=1, qty=2, acct=A1, sym=LEG, side="SELL", status="HELD", created=None,
         exchange="MCX", broker="", detail=DETAIL):
    return SimpleNamespace(id=i, account=acct, symbol=sym, exchange=exchange, quantity=qty,
                           filled_quantity=0, transaction_type=side, status=status,
                           broker_order_id=broker, detail=detail,
                           created_at=created or _ist(29, 22, 45))


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    expiry_escalation.reset_episodes()
    patch_hold_store(monkeypatch)
    yield
    expiry_escalation.reset_episodes()


# -- the report: the book after netting ----------------------------------------
def _frames(held, failed=()):
    """The real zero-arg shape of `fetch_positions`: ONE concatenated frame with
    the per-account marks in `_per_account_signal`."""
    frames = []
    for acct, legs in held.items():
        df = pd.DataFrame([{"account": acct, "tradingsymbol": s, "quantity": q, "product": "NRML",
                            "exchange": "MCX"} for s, q in legs.items()])
        if legs:
            df.attrs["account"] = acct
        frames.append(df)      # a flat account: an empty frame with no mark at all
    for acct in failed:
        df = pd.DataFrame()
        df.attrs.update(account=acct, fetch_failed=True)
        frames.append(df)
    with patch.object(broker_apis, "backfill_market_data", lambda df: None):
        return broker_apis._apply_backfill_to_list(frames)


def _own(account, held, failed):
    """The single-account read: its own raw frame, marks on the frame."""
    df = pd.DataFrame([{"account": account, "tradingsymbol": s, "quantity": q}
                       for s, q in held.get(account, {}).items()])
    if account in failed:
        df.attrs["fetch_failed"] = True
    return df


async def _report(rows, held, failed=(), *, broken=False, scan=True):
    """Post-close pass through the real scan, netting and book read."""
    instruments = {**INSTRUMENTS, "MCX": INSTRUMENTS["MCX"] + [_fut(FUT, 29)]}
    prices = {**PRICES, "MCX:GOLD26DECFUT": 130000.0}
    now = _ist(30, 0, 0)
    frames = _frames(held, failed)

    def _fetch(*a, force_refresh=False, account=None, **k):
        if broken and (force_refresh or account):
            raise RuntimeError("down")
        if account:
            return [_own(account, held, failed)]
        return frames

    async def _rows(_now):
        return rows
    book = _Book([], now, instruments=instruments, prices=prices)
    with book, patch.object(broker_apis, "fetch_positions", _fetch), \
            patch("backend.api.algo.expiry._mcx_devolvement_future_symbol", return_value=FUT), \
            patch("backend.shared.helpers.alert_utils._DISPATCH_LOGGER") as lg:
        sent = await tc.expiry_terminal_check_once(
            now.astimezone(timezone.utc), fetch_rows=_rows,
            scan=tl.prod_scan if scan else None, live=tl.prod_live,
            close_resolver=_resolver((23, 55)))
        await morning()
    return sent, "\n".join(str(c.args[0]) for c in lg.critical.call_args_list)


@pytest.mark.asyncio
async def test_an_empty_book_reports_nothing():
    assert await _report([_row()], {A1: {}}) == ([], "")


@pytest.mark.asyncio
async def test_a_partly_closed_leg_is_capped_to_the_held_quantity():
    sent, text = await _report([_row(qty=5)], {A1: {LEG: 2}})
    assert sent and f"SELL 2 of 5 {LEG}" in text and "order #1" in text


@pytest.mark.asyncio
async def test_a_leg_netted_by_a_future_is_not_reported():
    assert await _report([_row(qty=2)], {A1: {LEG: 2, FUT: -2}}) == ([], "")


@pytest.mark.asyncio
async def test_only_the_quantity_netting_leaves_is_reported():
    _, text = await _report([_row(qty=5)], {A1: {LEG: 5, FUT: -3}})
    assert f"SELL 2 of 5 {LEG}" in text


@pytest.mark.asyncio
async def test_two_accounts_one_unread():
    rows = [_row(1), _row(2, acct=A2)]
    _, text = await _report(rows, {A1: {LEG: 2}}, failed=[A2])
    assert "1 close leg(s)" in text and "could not be read" in text
    assert text.count(LEG) == 1 and "ZJ0002" not in text


@pytest.mark.asyncio
async def test_a_failed_book_read_claims_nothing_open():
    sent, text = await _report([_row()], {A1: {LEG: 2}}, broken=True)
    assert sent and "could not be read" in text
    assert LEG not in text and "left open" not in text


@pytest.mark.parametrize("flags,read", [({}, True), ({"interval_skipped": True}, False),
                                        ({"fetch_failed": True}, False)])
def test_a_flat_account_is_read_on_its_own(flags, read):
    def _fetch(*a, account=None, **k):
        if not account:
            return _frames({A1: {LEG: 2}, A2: {}})
        df = pd.DataFrame()
        df.attrs.update(flags)
        return [df]
    with patch.object(broker_apis, "fetch_positions", _fetch):
        qty, fresh = tl._read_book({A1, A2})
    assert qty == {(A1, LEG): 2} and fresh == ({A1, A2} if read else {A1})


OTM = "GOLD26DEC135000CE"


@pytest.mark.asyncio
async def test_an_out_of_the_money_leg_is_not_reported_after_the_close():
    from backend.tests.test_expiry_terminal_close_day_157 import _opt
    with patch.dict(INSTRUMENTS, {"MCX": INSTRUMENTS["MCX"] + [_opt(OTM, "GOLD", 135000, 29)]}):
        assert await _report([_row(sym=OTM)], {A1: {OTM: 2}}) == ([], "")


def test_before_the_close_an_out_of_the_money_leg_stays_listed():
    legs = tl.ScanLegs()
    key = (A1, OTM, "SELL")
    legs.needs, legs.unneeded = {key: 0}, frozenset([key])
    assert tl.report_needs(legs, "urgent") == {} and tl.report_needs(legs, "post") == {key: 0}


def test_a_stale_scan_frame_never_caps_a_leg_to_zero():
    stale = pd.DataFrame()
    stale.attrs.update(account=A1, stale=True)
    leg = SimpleNamespace(account=A1, tradingsymbol=LEG, moneyness="ITM", needs_close=False,
                          residual_qty=0, quantity=2)
    engine = SimpleNamespace(_position_frames=[stale], state=SimpleNamespace(positions=[leg]))
    assert tl._leg_needs(engine) == ({}, frozenset())


@pytest.mark.asyncio
async def test_a_failed_scan_says_netting_was_not_applied():
    async def _boom(exchange, day):
        raise RuntimeError("down")
    with patch.object(tl, "prod_scan", _boom):
        _, text = await _report([_row()], {A1: {LEG: 2}})
    assert "netting could not be applied" in text and f"SELL 2 of 2 {LEG}" in text


# -- no HELD order once the market is closed -----------------------------------
def _close_of(exchange, day):
    hm = (23, 55) if exchange == "MCX" else (17, 0) if exchange == "CDS" else (15, 45)
    return datetime.combine(day, datetime.min.time().replace(hour=hm[0], minute=hm[1]),
                            tzinfo=IST).astimezone(timezone.utc)


async def _sweep(rows, now, *, is_closed=False, wins=True, schedule=True, state=""):
    sweep._KEPT_AT.clear()
    from backend.api.helpers import exchange_clock
    cancel = AsyncMock(return_value=wins)
    with patch("backend.api.algo.order_events.write_event", AsyncMock()) as ev, \
            patch.object(exchange_clock, "refresh", AsyncMock()), \
            patch.object(exchange_clock, "_CACHE", [object()] if schedule else []):
        done = await sweep.sweep_held_rows(
            now, fetch_rows=AsyncMock(return_value=rows), cancel=cancel, close_of=_close_of,
            closed=AsyncMock(return_value=is_closed), state_of=AsyncMock(return_value=state))
    return done, cancel, ev


@pytest.mark.asyncio
@pytest.mark.parametrize("exchange,now,done", [
    ("MCX", _ist(29, 23, 56), [1]), ("MCX", _ist(29, 23, 54), []),
    ("NFO", _ist(29, 15, 46), [1]), ("CDS", _ist(29, 15, 46), []),
])
async def test_rows_are_cleared_at_their_own_exchange_close(exchange, now, done):
    row = _row(exchange=exchange, created=_ist(29, 10))
    assert (await _sweep([row], now))[0] == done


@pytest.mark.asyncio
async def test_a_stranded_row_is_cleared_while_the_market_is_open_again():
    done, cancel, ev = await _sweep([_row(created=_ist(24, 22))], _ist(29, 10))
    row_id, status, note = cancel.await_args.args
    assert done == [1] and (row_id, status) == (1, "HELD")
    assert note.startswith(sweep.CLOSED_MARK) and "24 Dec" in note
    assert ev.await_args.args[1] == "cancelled"
    assert not is_operator_cancelled_hold(_row(status="CANCELLED", detail=f"{DETAIL} · {note}"))


@pytest.mark.asyncio
@pytest.mark.parametrize("detail", [DETAIL, "Pending: require_release agent 'x' close_position"])
async def test_any_hold_staged_after_close_is_cleared_while_closed(detail):
    row = _row(created=_ist(29, 23, 58), detail=detail)
    assert (await _sweep([row], _ist(30, 0, 5), is_closed=True))[0] == [1]


@pytest.mark.asyncio
async def test_a_released_row_and_an_unconfirmed_broker_order_are_never_touched():
    rows = [_row(1, broker="B7"), _row(2, status="OPEN")]
    done, cancel, _ = await _sweep(rows, _ist(31, 10), is_closed=True)
    assert done == [] and not cancel.await_count


@pytest.mark.asyncio
async def test_a_release_that_wins_the_race_keeps_its_row():
    done, _, ev = await _sweep([_row()], _ist(30, 1), wins=False)
    assert done == [] and not ev.await_count


@pytest.mark.asyncio
async def test_without_a_loaded_schedule_nothing_is_cleared():
    done, cancel, _ = await _sweep([_row(created=_ist(24, 22))], _ist(29, 10), is_closed=True,
                                   schedule=False)
    assert done == [] and not cancel.await_count


@pytest.mark.asyncio
@pytest.mark.parametrize("exchange,now,closed", [
    ("MCX", _ist(29, 8, 30), False), ("MCX", _ist(29, 23, 40), False),
    ("NFO", _ist(29, 15, 40), False), ("MCX", _ist(29, 7, 0), True),
    ("NFO", _ist(29, 16, 0), True), ("MCX", _ist(27, 12, 0), True),
])
async def test_a_gate_saying_closed_counts_only_outside_the_session(exchange, now, closed):
    gate = AsyncMock(return_value="closed")
    with patch("backend.api.algo.order_release_gate.closed_exchange_reason", gate):
        assert await sweep.closed_now(exchange, LEG, now.astimezone(timezone.utc),
                                      close_of=_close_of) is closed


def test_a_special_session_close_wins(monkeypatch):
    monkeypatch.setattr(expiry_cycle_offsets, "_special_session_rows",
                        lambda e, d: [SimpleNamespace(close_time=datetime.min.time().replace(hour=19))])
    assert sweep.session_close_utc("MCX", date(2026, 12, 29)) == _ist(29, 19)


@pytest.mark.asyncio
async def test_the_watch_loop_sweeps():
    from backend.api.background_tasks import expiry_watch
    with patch.object(sweep, "sweep_held_rows", AsyncMock()) as run, \
            patch.object(tc, "expiry_terminal_check_once", AsyncMock()):
        await expiry_watch.expiry_watch_once()
    run.assert_awaited_once()


@pytest.mark.asyncio
async def test_a_terminated_row_cannot_be_released():
    row = _row(status="CANCELLED", detail=f"{DETAIL} · {sweep.CLOSED_MARK}")
    res = MagicMock()
    res.scalar_one_or_none.return_value = row
    sess = MagicMock()
    sess.execute, sess.commit = AsyncMock(return_value=res), AsyncMock()
    sess.__aenter__, sess.__aexit__ = AsyncMock(return_value=sess), AsyncMock(return_value=False)
    with patch("backend.api.database.async_session", return_value=sess), \
            patch("backend.shared.helpers.utils.is_prod_branch", return_value=False):
        for release in (order_release.release_held_order,
                        order_release.release_repeated_rejection_hold):
            out = await release(1, actor="operator")
            assert out["ok"] is False and out["status"] == "CANCELLED"
    sess.commit.assert_not_awaited()


# -- cycle 2 clears cycle 1 ----------------------------------------------------
def _cycle_rows():
    return [_row(1, created=_ist(29, 22, 45)),
            _row(2, acct=A2, sym="GOLD26DEC125000CE", created=_ist(29, 22, 46)),  # not restaged
            _row(3, created=_ist(29, 23, 30)),                                    # cycle 2's own
            _row(4, broker="B1", created=_ist(29, 22, 45)),
            _row(5, exchange="NFO", created=_ist(29, 22, 45))]


@pytest.mark.asyncio
@pytest.mark.parametrize("mins", [24, 1])          # 1: too late, nothing is staged
async def test_cycle_2_cancels_every_cycle_1_hold_before_staging(mins):
    order = []
    engine = SimpleNamespace(close_positions=AsyncMock(side_effect=lambda *a, **k: order.append("stage")))

    async def _cancel(row_id, status, note):
        assert note.startswith(sh.SUPERSEDED_MARK)
        order.append(row_id)
        return True
    pos = SimpleNamespace(account=A1, tradingsymbol="GOLD26DEC123000CE", exchange="MCX", residual_qty=2)
    with patch.object(sh, "_system_cancel", _cancel), \
            patch("backend.api.algo.order_events.write_event", AsyncMock()), \
            patch("backend.shared.helpers.alert_utils._DISPATCH_LOGGER"):
        await ec.run_close_cycles(
            SimpleNamespace(id=7, slug="x", name="x"), engine, [pos],
            SimpleNamespace(now=_ist(29, 23, 55) - timedelta(minutes=mins)),
            fetch_rows=AsyncMock(return_value=_cycle_rows()),
            minutes_resolvers={"MCX": lambda ctx, row: mins},
            close_resolver=lambda e, d: CLOSE)
    assert sorted(order[:2]) == [1, 2] and sorted(x for x in order if x != "stage") == [1, 2]
    assert ("stage" in order) is (mins == 24)


@pytest.mark.asyncio
@pytest.mark.parametrize("mins,called", [(25, True), (60, False)])
async def test_the_trigger_clears_cycle_1_even_with_nothing_left_to_stage(mins, called):
    from backend.api.algo import expiry_cycle_trigger as trig
    trig.reset_trigger()
    supersede = AsyncMock()
    agent = SimpleNamespace(id=7, slug="x", status="active", trade_mode="live")
    state = SimpleNamespace(agents={"MCX": agent, "NFO": None}, halt=False, sim_active=False)
    with patch.object(sh, "reconcile_held_closes", AsyncMock()):
        await trig.expiry_cycle_trigger_once(
            CLOSE - timedelta(minutes=mins), is_prod=lambda: True,
            close_resolver=lambda e, d: CLOSE, load_state=AsyncMock(return_value=state),
            make_engine=lambda a: None, scan=AsyncMock(return_value=([], True)),
            alert=AsyncMock(), supersede=supersede)
    trig.reset_trigger()
    if called:
        supersede.assert_awaited_once_with(agent, "MCX", 2, CLOSE)
    else:
        assert not supersede.await_count


@pytest.mark.asyncio
async def test_a_failed_scan_keeps_the_cycle_1_holds():
    from backend.api.algo import expiry_cycle_trigger as trig
    trig.reset_trigger()
    supersede = AsyncMock()
    agent = SimpleNamespace(id=7, slug="x", status="active", trade_mode="live")
    state = SimpleNamespace(agents={"MCX": agent, "NFO": None}, halt=False, sim_active=False)
    with patch.object(sh, "reconcile_held_closes", AsyncMock()):
        await trig.expiry_cycle_trigger_once(
            CLOSE - timedelta(minutes=25), is_prod=lambda: True,
            close_resolver=lambda e, d: CLOSE, load_state=AsyncMock(return_value=state),
            make_engine=lambda a: None, scan=AsyncMock(return_value=(None, True)),
            alert=AsyncMock(), supersede=supersede)
    trig.reset_trigger()
    assert not supersede.await_count


# -- rejection holds: cleared only when the broker order is dead ----------------
@pytest.mark.asyncio
@pytest.mark.parametrize("state,cleared", [
    ("REJECTED", True), ("CANCELLED", True), ("EXPIRED", True),
    ("OPEN", False), ("TRIGGER PENDING", False), ("COMPLETE", False), ("", False),
])
async def test_the_close_sweep_clears_a_rejection_hold_only_when_dead(state, cleared):
    done, cancel, _ = await _sweep([_row(broker="B7")], _ist(30, 1), state=state)
    assert done == ([1] if cleared else [])
    if cleared:
        assert cancel.await_args.args[3] == "B7"       # guarded on the verified order id
    else:
        assert not cancel.await_count


@pytest.mark.asyncio
async def test_an_unreadable_broker_status_is_not_a_dead_order():
    with patch("backend.api.algo.chase._run", AsyncMock(side_effect=TimeoutError("slow"))):
        state = await sh.broker_order_state(_row(broker="B7"))
    assert state == "" and not sh.is_dead_order(state)
    with patch("backend.api.algo.chase._run", AsyncMock(return_value={"status": "rejected"})):
        assert await sh.broker_order_state(_row(broker="B7")) == "REJECTED"


@pytest.mark.asyncio
@pytest.mark.parametrize("state,cleared", [("REJECTED", True), ("OPEN", False), ("", False)])
async def test_cycle_2_clears_a_rejection_hold_only_when_dead(state, cleared):
    cancel = AsyncMock(return_value=True)
    with patch("backend.api.algo.order_events.write_event", AsyncMock()):
        done = await sh.supersede_earlier_cycle_holds(
            SimpleNamespace(id=7), "MCX", 2, CLOSE,
            fetch_rows=AsyncMock(return_value=[_row(1, broker="B7")]), cancel=cancel,
            state_of=AsyncMock(return_value=state))
    assert done == ([1] if cleared else [])
    assert cancel.await_count == int(cleared)


async def _kept(rows, state):
    return await sweep.kept_note("MCX", fetch_rows=AsyncMock(return_value=rows),
                                 state_of=AsyncMock(return_value=state))


@pytest.mark.asyncio
async def test_kept_note_names_only_orders_that_may_be_live():
    rows = [_row(1, broker="B7"), _row(2), _row(3, broker="B8", exchange="NFO")]
    note = await _kept(rows, "OPEN")
    assert "order #1: broker order OPEN" in note and "#2" not in note and "#3" not in note
    assert "ZG0001" not in note
    assert await _kept(rows, "REJECTED") == ""


@pytest.mark.asyncio
async def test_the_post_close_message_reports_a_kept_hold_even_with_no_open_leg():
    async def _none(_now):
        return []
    with patch("backend.shared.helpers.alert_utils._DISPATCH_LOGGER") as lg:
        sent = await tc.expiry_terminal_check_once(
            CLOSE + timedelta(minutes=6), fetch_rows=_none, close_resolver=_resolver((23, 55)),
            held_note=lambda exchange: _kept([_row(9, broker="B7")], ""))
        await morning()
    text = "\n".join(str(c.args[0]) for c in lg.critical.call_args_list)
    assert sent == ["terminal:post:MCX"]
    assert "held order(s) not cleared" in text and "order #9: broker order state not readable" in text
