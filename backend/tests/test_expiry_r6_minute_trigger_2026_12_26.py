"""#110 R6: the close cycles stage from a one-minute trigger with firm rules.

Characterised first: staging happened only when the auto-close agent fired on
the 5-minute tick behind its cooldown; a cycle 2 hold could release after
T-8; cycle 1 staged with a zero hold even when its chase ran into cycle 2; a
cycle 2 chase that ended without a fill was never staged again; and "fits
before the close" counted the chase only.
"""
import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock
from zoneinfo import ZoneInfo

import pytest

from backend.api.algo import chase as _chase  # noqa: F401  (import order)
from backend.api.algo import expiry_cycle_rules as rules, expiry_cycle_trigger as trig
from backend.api.algo import expiry_cycles as ec, expiry_escalation
from backend.api.algo.expiry_operator_cancel import OPERATOR_CANCEL_MARK

IST = ZoneInfo("Asia/Kolkata")
SYM = "GOLDM26DEC130000CE"
CLOSES = {"mcx_winter": ("MCX", 23, 55), "mcx_dst": ("MCX", 23, 30), "nfo": ("NFO", 15, 30)}
CLOSE = datetime(2026, 12, 29, 23, 55, tzinfo=IST).astimezone(timezone.utc)
FAR = CLOSE + timedelta(hours=9)
AGENT = SimpleNamespace(id=7, slug="expiry-day-mcx-itm-auto-close", name="x", status="active",
                        trade_mode="live")


def _pos(exchange="MCX"):
    return SimpleNamespace(account="ZG0790", tradingsymbol=SYM, exchange=exchange, residual_qty=2)


def _row(mins, status="UNFILLED", detail="", i=1, close=CLOSE):
    return SimpleNamespace(id=i, account="ZG0790", symbol=SYM, transaction_type="SELL",
                           exchange="MCX", created_at=close - timedelta(minutes=mins),
                           status=status, detail=detail, broker_order_id="B1")


@pytest.fixture(autouse=True)
def _fresh():
    expiry_escalation.reset_episodes(); trig.reset_trigger()
    yield
    expiry_escalation.reset_episodes(); trig.reset_trigger()


def _state(agent=AGENT, halt=False, sim=False):
    return AsyncMock(return_value=SimpleNamespace(agents={"MCX": agent, "NFO": agent},
                                                  halt=halt, sim_active=sim))


async def _trigger(now, *, exchange="MCX", close=CLOSE, legs=None, expiring=True, state=None,
                   run=None, prod=True):
    scan = AsyncMock(return_value=([_pos(exchange)] if legs is None else legs, expiring))
    run = run or AsyncMock(return_value={exchange: 1})
    out = await trig.expiry_cycle_trigger_once(
        now, is_prod=lambda: prod, load_state=state or _state(), scan=scan, run=run,
        make_engine=lambda a: SimpleNamespace(agent=a),
        close_resolver=lambda x, d: close if x == exchange else FAR)
    return out, scan, run


# ── the trigger ────────────────────────────────────────────────────────────
@pytest.mark.asyncio
@pytest.mark.parametrize("name", list(CLOSES))
async def test_trigger_stages_at_instants_derived_from_the_resolved_close(name):
    exchange, h, m = CLOSES[name]
    close = datetime(2026, 12, 29, h, m, tzinfo=IST).astimezone(timezone.utc)
    out, scan, run = await _trigger(close - timedelta(minutes=70, seconds=1), exchange=exchange,
                                    close=close)
    assert out == {} and scan.await_count == 0          # one second before T-70: nothing
    out, scan, run = await _trigger(close - timedelta(minutes=70), exchange=exchange, close=close)
    assert out == {exchange: 1} and run.await_count == 1
    kw = run.await_args.kwargs
    assert kw["minutes_resolvers"][exchange](None, None) == pytest.approx(70.0)
    assert kw["close_resolver"](exchange, None) == close
    assert run.await_args.args[0] is AGENT              # rows land under the close agent


@pytest.mark.asyncio
async def test_trigger_runs_once_a_minute_not_on_every_30s_pass():
    t0 = CLOSE - timedelta(minutes=60)
    _, scan, _ = await _trigger(t0)
    assert scan.await_count == 1
    assert (await _trigger(t0 + timedelta(seconds=30)))[1].await_count == 0
    assert (await _trigger(t0 + timedelta(seconds=60)))[1].await_count == 1


@pytest.mark.asyncio
async def test_nothing_expiring_backs_off_five_minutes():
    t0 = CLOSE - timedelta(minutes=60)
    out, scan, run = await _trigger(t0, legs=[], expiring=False)
    assert out == {"MCX": None} and run.await_count == 0
    assert (await _trigger(t0 + timedelta(minutes=2)))[1].await_count == 0
    assert (await _trigger(t0 + timedelta(minutes=5)))[1].await_count == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("state,prod", [
    (_state(halt=True), True), (_state(sim=True), True),
    (_state(agent=SimpleNamespace(**{**vars(AGENT), "status": "inactive"})), True),
    (_state(agent=SimpleNamespace(**{**vars(AGENT), "trade_mode": "paper"})), True),
    (_state(agent=None), True), (_state(), False),
])
async def test_trigger_never_stages_when_the_agent_could_not_fire_live(state, prod):
    out, scan, run = await _trigger(CLOSE - timedelta(minutes=60), state=state, prod=prod)
    assert out == {} and scan.await_count == 0 and run.await_count == 0


@pytest.mark.asyncio
async def test_a_failed_scan_is_retried_on_the_next_minute():
    t0 = CLOSE - timedelta(minutes=60)
    scan = AsyncMock(return_value=(None, True))
    run = AsyncMock()
    kw = dict(is_prod=lambda: True, load_state=_state(), scan=scan, run=run,
              make_engine=lambda a: None, close_resolver=lambda x, d: CLOSE if x == "MCX" else FAR)
    assert await trig.expiry_cycle_trigger_once(t0, **kw) == {"MCX": None}
    assert await trig.expiry_cycle_trigger_once(t0 + timedelta(minutes=1), **kw) == {"MCX": None}
    assert scan.await_count == 2 and run.await_count == 0


def test_the_watch_loop_runs_the_trigger():
    import inspect
    from backend.api.background_tasks import expiry_watch
    assert "await expiry_cycle_trigger_once()" in inspect.getsource(expiry_watch.expiry_watch_once)


# ── the rules ──────────────────────────────────────────────────────────────
def test_cycle_2_release_is_never_later_than_t_minus_8():
    assert rules.decide(2, 25) == ("stage", 10.0)             # on time: T-15
    assert rules.decide(2, 12) == ("stage", 4.0)              # late: release at T-8
    assert rules.decide(2, 8) == ("stage", 0.0) and rules.decide(2, 5) == ("stage", 0.0)
    policy = ec.cycle_release_policy(2, CLOSE, CLOSE - timedelta(minutes=12))
    assert policy["after_min"] == 4.0 and policy["floor_tier"] == "high"


def test_fits_before_close_counts_hold_sweep_and_chase():
    need = rules.SWEEP_LATENCY_MIN + 100 / 60               # zero hold + sweep + HIGH chase
    assert rules.decide(2, need + 0.01)[0] == "stage" and rules.decide(2, need - 0.01)[0] == "late"
    assert ec.fits_before_close(2, 3) and not ec.fits_before_close(2, 2)


def test_cycle_1_is_skipped_when_its_chase_would_run_into_cycle_2():
    need = 25 + 400 / 60 + rules.SWEEP_LATENCY_MIN          # T-32.67
    assert rules.decide(1, need + 0.1) == ("stage", pytest.approx(0.1))
    assert rules.decide(1, need - 0.1) == ("skip", 0.0)
    assert rules.decide(1, 70) == ("stage", 30.0)


async def _fire(mins, rows):
    engine = SimpleNamespace(close_positions=AsyncMock())
    ran = await ec.run_close_cycles(
        AGENT, engine, [_pos()], SimpleNamespace(now=CLOSE - timedelta(minutes=mins)),
        fetch_rows=AsyncMock(return_value=list(rows)),
        minutes_resolvers={"MCX": lambda ctx, row: float(mins)},
        close_resolver=lambda e, d: CLOSE)
    return ran["MCX"], engine.close_positions


@pytest.mark.asyncio
async def test_cycle_1_with_no_room_stages_nothing_and_sends_no_alert():
    cycle, call = await _fire(30, [])
    assert cycle is None and call.await_count == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["UNFILLED", "REJECTED"])
async def test_cycle_2_restages_a_terminal_non_fill_with_zero_hold(status):
    cycle, call = await _fire(12, [_row(25, status)])
    assert cycle == 2 and call.await_count == 1
    policy = call.call_args.kwargs["release_policy"]
    assert policy["after_min"] == 0.0 and policy["floor_tier"] == "high" and policy["cycle"] == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("rows", [
    [_row(25, "OPEN")], [_row(25, "HELD")],   # FILLED with a residual left: R11 slice test
    [_row(25, "CANCELLED", detail=f"x · {OPERATOR_CANCEL_MARK}")],
    [_row(25, "UNFILLED", detail="chase #1 · killed by operator")],
    [_row(25, "UNFILLED", i=1), _row(20, "OPEN", i=2)],                         # newest decides
    [_row(25 - i, "UNFILLED", i=i + 1) for i in range(rules.MAX_RESTAGES + 1)],  # bounded
])
async def test_cycle_2_does_not_restage(rows):
    assert (await _fire(12, rows))[1].await_count == 0


@pytest.mark.asyncio
async def test_no_restage_once_a_chase_no_longer_fits_and_never_in_cycle_1():
    assert (await _fire(2.5, [_row(25, "UNFILLED")]))[1].await_count == 0
    assert (await _fire(50, [_row(70, "UNFILLED")]))[1].await_count == 0


@pytest.mark.asyncio
async def test_trigger_and_agent_action_cannot_stage_the_same_leg_twice():
    """Both paths call run_close_cycles; the lock makes the second one see the
    first one's row."""
    rows, staged = [], []

    async def fetch_rows(agent_id, since):
        await asyncio.sleep(0)
        return list(rows)

    async def close_positions(legs, release_policy=None):
        await asyncio.sleep(0.01)
        staged.append(len(legs))
        rows.append(_row(60, "HELD", i=len(rows) + 1))
    engine = SimpleNamespace(close_positions=close_positions)

    def call():
        return ec.run_close_cycles(
            AGENT, engine, [_pos()], SimpleNamespace(now=CLOSE - timedelta(minutes=60)),
            fetch_rows=fetch_rows, minutes_resolvers={"MCX": lambda c, r: 60.0},
            close_resolver=lambda e, d: CLOSE)
    assert await asyncio.gather(call(), call()) == [{"MCX": 1}, {"MCX": 1}]
    assert staged == [1]


@pytest.mark.asyncio
async def test_unknown_minutes_to_close_stages_cycle_1_and_alerts():
    from unittest.mock import patch
    out = []
    engine = SimpleNamespace(close_positions=AsyncMock())
    with patch("backend.shared.helpers.alert_utils._DISPATCH_LOGGER") as lg:
        lg.critical.side_effect = lambda msg, extra=None: out.append(extra)
        ran = await ec.run_close_cycles(AGENT, engine, [_pos()], SimpleNamespace(now=CLOSE),
                                        minutes_resolvers={"MCX": lambda c, r: None})
    assert ran == {"MCX": 1} and engine.close_positions.await_count == 1
    assert len(out) == 1 and "minutes to close unknown" in out[0]["title"]
