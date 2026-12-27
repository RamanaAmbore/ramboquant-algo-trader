"""#112: the expiry close runs as two cycles keyed to the resolved close.

Cycle 1 places at T-70 (hold 30 min, MED tier, passive); cycle 2 places at
T-25 from a fresh scan (hold 10 min, HIGH tier, marketable final attempts).
Admin schedule of 2026-12-26.
The same assertions run for a 23:55, a 23:30 and a 15:30 close.
"""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from zoneinfo import ZoneInfo

import pytest

from backend.api.algo import chase as _chase  # noqa: F401  (import order)
from backend.api.algo import chase_close_pricing as ccp
from backend.api.algo import expiry_cycles as ec, expiry_escalation
from backend.api.algo import expiry_terminal_check as tc
from backend.api.algo.expiry_operator_cancel import OPERATOR_CANCEL_MARK, cancelled_in_window
from backend.api.algo.order_hold import _resolve_hold_auto_release_at
from backend.api.algo.order_release import _chase_level_from_price_policy

IST = ZoneInfo("Asia/Kolkata")
CLOSES = [("MCX", 23, 55), ("MCX", 23, 30), ("NFO", 15, 30)]
SYM = "GOLD26DEC130000CE"


def _close(h, m):
    return datetime(2026, 12, 31, h, m, tzinfo=IST)


def _pos(sym=SYM, exchange="MCX", residual=2, acct="ZG0790"):
    return SimpleNamespace(account=acct, tradingsymbol=sym, exchange=exchange, residual_qty=residual)


def _row(created, status="UNFILLED", sym=SYM, side="SELL", detail="", broker="1", i=1):
    return SimpleNamespace(id=i, account="ZG0790", symbol=sym, transaction_type=side, exchange="MCX",
                           created_at=created, status=status, detail=detail, broker_order_id=broker,
                           quantity=2, filled_quantity=0)


@pytest.fixture(autouse=True)
def _fresh():
    expiry_escalation.reset_episodes()
    yield
    expiry_escalation.reset_episodes()


async def _fire(exchange, close, mins, rows=(), legs=None):
    now = close - timedelta(minutes=mins)
    engine = SimpleNamespace(close_positions=AsyncMock())
    ran = await ec.run_close_cycles(
        SimpleNamespace(id=7, slug="x", name="x"), engine,
        legs if legs is not None else [_pos(exchange=exchange)],
        SimpleNamespace(now=now), fetch_rows=AsyncMock(return_value=list(rows)),
        minutes_resolvers={exchange: lambda ctx, row: float(mins)},
        close_resolver=lambda e, d: close)
    return ran[exchange], engine.close_positions


def test_cycle_is_decided_by_minutes_to_close():
    assert [ec.current_cycle(m) for m in (71, 70, 55, 25.5, 25, 10, 1, 0, None)] == \
        [None, 1, 1, 1, 2, 2, 2, None, None]


def test_tiers_holds_and_worst_case_defaults():
    assert (ec.cycle_tier(1), ec.cycle_tier(2)) == ("med", "high")
    assert (ec.cycle_hold_minutes(1), ec.cycle_hold_minutes(2)) == (30.0, 10.0)
    assert ec.chase_worst_case_minutes("med") == pytest.approx(400 / 60)
    assert ec.chase_worst_case_minutes("high") == pytest.approx(100 / 60)
    with patch("backend.shared.helpers.settings.get_string", return_value="bogus"):
        assert ec.cycle_tier(1) == "med"


@pytest.mark.asyncio
@pytest.mark.parametrize("exchange,h,m", CLOSES)
async def test_both_cycles_stage_with_their_own_hold_and_tier(exchange, h, m):
    close = _close(h, m)
    c1, call1 = await _fire(exchange, close, 70)
    p1 = call1.call_args.kwargs["release_policy"]
    assert c1 == 1 and (p1["after_min"], p1["floor_tier"], p1["cycle"]) == (30.0, "med", 1)
    assert p1["cycle_start"] == (close - timedelta(minutes=71)).astimezone(timezone.utc)  # D1 slack
    c2, call2 = await _fire(exchange, close, 25)
    p2 = call2.call_args.kwargs["release_policy"]
    assert c2 == 2 and (p2["after_min"], p2["floor_tier"], p2["cycle"]) == (10.0, "high", 2)
    assert p2["cycle_start"] == (close - timedelta(minutes=26)).astimezone(timezone.utc)
    # release instants: T-40 and T-15, from the real hold deadline resolver
    # (the before-close clamp does not shorten either hold)
    close_utc = close.astimezone(timezone.utc)
    for policy, mins, expect in ((p1, 70, 40), (p2, 25, 15)):
        held = close_utc - timedelta(minutes=mins)
        at = _resolve_hold_auto_release_at(policy, held, close_utc, held, default_chase_tier="high")
        assert at == close_utc - timedelta(minutes=expect)


@pytest.mark.asyncio
@pytest.mark.parametrize("exchange,h,m", CLOSES)
async def test_refires_inside_a_cycle_are_no_ops_for_a_staged_leg(exchange, h, m):
    close = _close(h, m)
    staged_c1 = [_row(close - timedelta(minutes=70))]
    for mins in (55, 40):                                                         # T-55, T-40
        assert (await _fire(exchange, close, mins, staged_c1))[1].await_count == 0
    cycle, call = await _fire(exchange, close, 25, staged_c1)                     # cycle 2 re-stages
    assert cycle == 2 and call.await_count == 1
    staged_c2 = staged_c1 + [_row(close - timedelta(minutes=25), status="OPEN", i=2)]  # R6: being worked
    assert (await _fire(exchange, close, 10, staged_c2))[1].await_count == 0      # T-10


@pytest.mark.asyncio
async def test_missed_fire_is_made_up_inside_the_same_cycle():
    close = _close(23, 55)
    cycle, call = await _fire("MCX", close, 55)          # T-70 fire never happened
    assert cycle == 1 and call.await_count == 1
    # staged 15 min late: the hold is cut so hold + sweep + MED chase end by cycle 2's scan (T-25)
    assert call.call_args.kwargs["release_policy"]["after_min"] == pytest.approx(55 - 25 - 400 / 60 - 1)
    late_c1 = [_row(close - timedelta(minutes=28), status="OPEN")]
    assert (await _fire("MCX", close, 25, late_c1))[1].await_count == 1   # guard in close_positions skips OPEN
    cycle, call = await _fire("MCX", close, 10, late_c1)                  # still gets its high cycle
    assert cycle == 2 and call.await_count == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("mins,expect", [(70, 30.0), (60, 60 - 25 - 400 / 60 - 1), (33, 0.33333)])
async def test_late_cycle_1_hold_never_runs_into_cycle_2(mins, expect):
    _c, call = await _fire("MCX", _close(23, 55), mins)   # R6: the cut includes 1 min of sweep latency
    assert call.call_args.kwargs["release_policy"]["after_min"] == pytest.approx(expect, abs=1e-3)


def test_schedule_fits_and_bad_settings_are_named():
    assert ec.schedule_problems() == []
    starts = ec.cycle_starts()
    end1 = starts[1] - ec.cycle_hold_minutes(1) - ec.chase_worst_case_minutes("med")
    end2 = starts[2] - ec.cycle_hold_minutes(2) - ec.chase_worst_case_minutes("high")
    assert end1 == pytest.approx(70 - 30 - 400 / 60) and end1 >= starts[2]   # ~T-33 before T-25
    assert end2 == pytest.approx(25 - 10 - 100 / 60) and end2 > 10           # ~T-13 before the T-10 alert
    bad = {"expiry.close_hold_minutes": 45.0}
    with patch("backend.shared.helpers.settings.get_float",
               side_effect=lambda k, d: bad.get(k, d)):
        assert any("cycle 1" in p and "after cycle 2" in p for p in ec.schedule_problems())
    bad = {"expiry.cycle2_hold_minutes": 30.0}
    with patch("backend.shared.helpers.settings.get_float",
               side_effect=lambda k, d: bad.get(k, d)):
        assert any("cycle 2" in p and "before the close" in p for p in ec.schedule_problems())
    bad = {"expiry.preclose_alert_before_close_min": 60.0}
    with patch("backend.shared.helpers.settings.get_float",
               side_effect=lambda k, d: bad.get(k, d)):
        assert any("pre-close alert" in p for p in ec.schedule_problems())


@pytest.mark.asyncio
async def test_a_new_leg_in_a_cycle_is_staged_while_the_staged_one_is_skipped():
    close = _close(23, 55)
    legs = [_pos(), _pos(sym="GOLDM26DEC130000PE", residual=-1)]
    _c, call = await _fire("MCX", close, 55, [_row(close - timedelta(minutes=70))], legs)
    assert [p.tradingsymbol for p in call.call_args.args[0]] == ["GOLDM26DEC130000PE"]


@pytest.mark.asyncio
async def test_cycle_does_not_start_when_its_chase_cannot_finish():
    close = _close(23, 55)
    out = []
    with patch("backend.shared.helpers.alert_utils._DISPATCH_LOGGER") as lg:
        lg.critical.side_effect = lambda msg, extra=None: out.append(extra)
        cycle, call = await _fire("MCX", close, 1)        # high needs 100 s
        assert cycle is None and call.await_count == 0
        await _fire("MCX", close, 1)
    assert len(out) == 1 and "too late" in out[0]["title"]
    assert (await _fire("MCX", close, 2))[0] is None       # R6: sweep latency + chase need 2.67 min
    assert (await _fire("MCX", close, 3))[0] == 2
    assert (await _fire("MCX", close, 71))[0] is None      # before the window: nothing


@pytest.mark.asyncio
async def test_lookup_failure_fails_toward_staging():
    close = _close(23, 55)
    engine = SimpleNamespace(close_positions=AsyncMock())
    await ec.run_close_cycles(SimpleNamespace(id=7, slug="x"), engine, [_pos()],
                              SimpleNamespace(now=close - timedelta(minutes=70)),
                              fetch_rows=AsyncMock(side_effect=RuntimeError("db")),
                              minutes_resolvers={"MCX": lambda c, r: 70.0})
    assert engine.close_positions.await_count == 1


def test_tier_reaches_the_chase_and_only_high_crosses():
    assert _chase_level_from_price_policy("CHASE_MED") == "med"
    assert _chase_level_from_price_policy("CHASE_HIGH") == "high"

    def cfg(level):
        return SimpleNamespace(intent="close", level=level, rejection_hold_policy={"x": 1},
                               rejection_hold_close_time_utc=None)
    assert ccp.is_deadline_close(cfg("high")) is True
    assert ccp.is_deadline_close(cfg(None)) is True          # unchanged for callers with no level
    assert ccp.is_deadline_close(cfg("med")) is False        # cycle 1 stays passive
    assert ccp.is_deadline_close(cfg("low")) is False


def test_close_positions_passes_the_policy_tier_into_the_held_row():
    import inspect
    from backend.api.algo.expiry import ExpiryEngine
    src = inspect.getsource(ExpiryEngine.close_positions)
    terms = inspect.getsource(ExpiryEngine._staged_hold_terms)
    assert "release_policy.get('floor_tier')" in terms and 'f"CHASE_{' in terms
    assert 'price_policy=price_policy' in src
    assert '(release_policy or {}).get("cycle_start")' in src


# ---- operator cancel is scoped to its cycle ----------------------------------

def test_operator_cancel_in_cycle_1_does_not_block_cycle_2():
    close = _close(23, 55).astimezone(timezone.utc)
    cancelled = _row(close - timedelta(minutes=70), status="CANCELLED", broker="",
                     detail=f"x · {OPERATOR_CANCEL_MARK} at t")
    c1_start, _ = ec.cycle_window_utc(1, close)
    c2_start, _ = ec.cycle_window_utc(2, close)
    assert cancelled_in_window(cancelled, c1_start) is True      # same cycle: suppressed
    assert cancelled_in_window(cancelled, c2_start) is False     # cycle 2 stages again
    late = _row(close - timedelta(minutes=24), status="CANCELLED", broker="",
                detail=f"x · {OPERATOR_CANCEL_MARK} at t")
    assert cancelled_in_window(late, c2_start) is True           # cancel in cycle 2 sticks
    assert cancelled_in_window(cancelled, None) is True          # no cycle: session scope
    naive = _row((close - timedelta(minutes=70)).replace(tzinfo=None), status="CANCELLED")
    assert cancelled_in_window(naive, c1_start) is True


@pytest.mark.asyncio
async def test_cancelled_row_blocks_restage_in_its_cycle_only():
    close = _close(23, 55)
    cancelled = [_row(close - timedelta(minutes=70), status="CANCELLED", broker="",
                      detail=f"x · {OPERATOR_CANCEL_MARK} at t")]
    assert (await _fire("MCX", close, 55, cancelled))[1].await_count == 0
    assert (await _fire("MCX", close, 25, cancelled))[1].await_count == 1


def test_reports_name_the_cycle_of_an_operator_cancel_until_restaged():
    close = _close(23, 55).astimezone(timezone.utc)
    c1 = _row(close - timedelta(minutes=70), status="CANCELLED", broker="",
              detail=f"x · {OPERATOR_CANCEL_MARK} at t", i=1)
    _t, body = tc.render_legs(tc.open_legs([c1], "MCX"), "urgent", "MCX", close)
    assert "[operator-cancelled in cycle 1, still open]" in body
    restaged = _row(close - timedelta(minutes=25), status="HELD", i=2)
    _t, body = tc.render_legs(tc.open_legs([c1, restaged], "MCX"), "urgent", "MCX", close)
    assert "[HELD]" in body and "operator-cancelled" not in body
    c2 = _row(close - timedelta(minutes=23), status="CANCELLED", broker="",
              detail=f"x · {OPERATOR_CANCEL_MARK} at t", i=3)
    _t, body = tc.render_legs(tc.open_legs([c1, restaged, c2], "MCX"), "post", "MCX", close)
    assert "[operator-cancelled in cycle 2, still open]" in body


@pytest.mark.asyncio
async def test_unknown_minutes_fails_toward_staging_under_cycle_1():
    engine = SimpleNamespace(close_positions=AsyncMock())
    ran = await ec.run_close_cycles(SimpleNamespace(id=7, slug="x"), engine, [_pos()],
                                    SimpleNamespace(now=_close(23, 55)),
                                    minutes_resolvers={"MCX": lambda c, r: None})
    policy = engine.close_positions.call_args.kwargs["release_policy"]
    assert ran == {"MCX": 1} and policy["floor_tier"] == "med" and "cycle_start" not in policy
