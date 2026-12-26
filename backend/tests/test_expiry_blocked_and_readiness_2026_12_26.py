"""#116 (G6): a blocked expiry close alerts; a morning readiness check runs
at an offset from the resolved MCX open."""
from datetime import datetime, time, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pytest

from backend.api.algo import expiry_escalation
from backend.api.algo import expiry_readiness as er

IST = ZoneInfo("Asia/Kolkata")
UTC = timezone.utc
NOW = datetime(2026, 12, 31, 22, 56, tzinfo=IST)
AGENT = SimpleNamespace(id=9, slug=er.OLD_CLOSE_SLUGS["MCX"], name="MCX close", trade_mode="live", kind="cycle")
OK = {er.OLD_ALERT_SLUGS["MCX"]: ("active", "paper"), er.OLD_CLOSE_SLUGS["MCX"]: ("cooldown", "live")}


@pytest.fixture(autouse=True)
def _fresh():
    expiry_escalation.reset_episodes()
    er.reset_readiness()
    yield
    expiry_escalation.reset_episodes()
    er.reset_readiness()


@pytest.fixture
def records():
    out = []
    with patch("backend.shared.helpers.alert_utils._DISPATCH_LOGGER") as lg:
        lg.critical.side_effect = lambda msg, extra=None: out.append(extra)
        yield out


# ---- blocked close ----------------------------------------------------------

def test_halt_blocking_an_expiry_close_alerts_once(records):
    ctx = {"halt_live_trading": True, "now": NOW}
    assert er.alert_if_expiry_blocked(AGENT, "expiry_auto_close", ctx) is True
    assert er.alert_if_expiry_blocked(AGENT, "expiry_auto_close", ctx) is False
    assert len(records) == 1 and "HALT is on" in records[0]["body"]
    assert records[0]["action_required"] is True and records[0]["agent_id"] == 9


def test_non_live_agent_mode_alerts_with_its_own_reason(records):
    paper = SimpleNamespace(id=9, slug=er.OLD_CLOSE_SLUGS["MCX"], name="x", trade_mode="paper")
    assert er.alert_if_expiry_blocked(paper, "expiry_auto_close", {"now": NOW}) is True
    assert "trade mode is 'paper'" in records[0]["body"]


def test_other_actions_and_test_fire_stay_quiet(records):
    assert er.alert_if_expiry_blocked(AGENT, "close_position", {"halt_live_trading": True}) is False
    assert er.alert_if_expiry_blocked(
        AGENT, "expiry_auto_close", {"halt_live_trading": True, "force_paper": True}) is False
    assert records == []


@pytest.mark.asyncio
async def test_halt_dispatch_branch_calls_the_alert(records):
    from backend.api.algo import actions

    async def _noop(*a, **k):
        return None
    with patch("backend.api.algo.events.log_event", _noop):
        await actions._al_dispatch_halt_action(
            AGENT, "expiry_auto_close", {"exchange": "MCX"}, {"halt_live_trading": True, "now": NOW})
        await actions._al_dispatch_halt_action(
            AGENT, "place_order", {}, {"halt_live_trading": True, "now": NOW})
    assert len(records) == 1 and records[0]["title"] == "Expiry close blocked"


def _held(i=5):
    return SimpleNamespace(id=i, account="ZG0790", transaction_type="SELL", quantity=2,
                           symbol="GOLD26DEC130000CE")


def _mcx_close(hm):
    def _r(exchange, day):
        h, m = hm if exchange == "MCX" else (15, 30)
        return datetime(day.year, day.month, day.day, h, m, tzinfo=IST).astimezone(UTC)
    return _r


async def _halted(now, *, halt=True, rows=None, prod=True, hm=(23, 55)):
    async def _h():
        return halt

    async def _rows():
        return [_held()] if rows is None else rows
    return await er.expiry_release_halted_check_once(
        now.astimezone(UTC), is_prod=lambda: prod, close_resolver=_mcx_close(hm),
        halt_on=_h, fetch_held=_rows)


@pytest.mark.asyncio
@pytest.mark.parametrize("hm", [(23, 55), (23, 30)])
async def test_halt_holding_back_expiry_closes_alerts_once_near_the_close(records, hm):
    now = datetime(2026, 12, 31, hm[0], hm[1], tzinfo=IST) - timedelta(minutes=60)
    assert await _halted(now, hm=hm) is True
    assert await _halted(now + timedelta(minutes=1), hm=hm) is False
    assert len(records) == 1
    assert "order #5" in records[0]["body"] and "ZG0790" not in records[0]["body"]


@pytest.mark.asyncio
async def test_halt_release_check_is_quiet_when_not_applicable(records):
    near = datetime(2026, 12, 31, 23, 0, tzinfo=IST)
    assert await _halted(near, halt=False) is False
    assert await _halted(near, rows=[]) is False
    assert await _halted(near, prod=False) is False
    assert await _halted(datetime(2026, 12, 31, 22, 39, tzinfo=IST)) is False   # T-76
    assert await _halted(datetime(2026, 12, 31, 23, 56, tzinfo=IST)) is False   # after close
    # 22:30 is inside the window for a 23:30 close, outside it for a 23:55 close
    assert await _halted(datetime(2026, 12, 31, 22, 30, tzinfo=IST)) is False
    assert records == []
    assert await _halted(datetime(2026, 12, 31, 22, 30, tzinfo=IST), hm=(23, 30)) is True


def test_release_gate_keeps_its_no_db_work_under_halt_rule():
    import inspect
    from backend.api.algo import order_release
    assert "expiry_readiness" not in inspect.getsource(order_release)


# ---- readiness ----------------------------------------------------------------

def test_readiness_problems_pure():
    assert er.readiness_problems(OK, False, False) == []
    bad = {er.OLD_ALERT_SLUGS["MCX"]: ("inactive", "paper"), er.OLD_CLOSE_SLUGS["MCX"]: ("active", "paper")}
    p = er.readiness_problems(bad, True, True)
    assert len(p) == 4
    assert any("inactive" in x for x in p) and any("not 'live'" in x for x in p)
    assert any("HALT" in x for x in p) and any("simulator" in x for x in p)
    assert er.readiness_problems({}, False, False) == [
        f"agent {er.OLD_ALERT_SLUGS["MCX"]} is missing", f"agent {er.OLD_CLOSE_SLUGS["MCX"]} is missing"]


@pytest.mark.parametrize("open_t", [time(9, 0), time(10, 0), time(17, 0)])
def test_window_is_an_offset_from_the_open(open_t):
    def at(mins):
        base = datetime(2026, 12, 31, open_t.hour, open_t.minute, tzinfo=IST)
        return base.replace(minute=0) + __import__("datetime").timedelta(minutes=open_t.minute + mins)
    assert er.in_readiness_window(at(4), open_t) is False
    assert er.in_readiness_window(at(5), open_t) is True
    assert er.in_readiness_window(at(34), open_t) is True
    assert er.in_readiness_window(at(35), open_t) is False


async def _run(now, *, legs=(1,), state=(OK, False, False), prod=True, open_t=time(9, 0)):
    async def _legs(day):
        return list(legs)

    async def _state():
        return state
    return await er.expiry_readiness_check_once(
        now, is_prod=lambda: prod, open_time=lambda d: open_t, fetch_legs=_legs, fetch_state=_state)


@pytest.mark.asyncio
async def test_readiness_alerts_once_when_not_ready(records):
    now = datetime(2026, 12, 31, 9, 6, tzinfo=IST)
    problems = await _run(now, state=(OK, True, False))
    assert problems == ["HALT is on (execution.halt_live_trading)"]
    assert await _run(now, state=(OK, True, False)) is None       # done for today
    assert len(records) == 1 and "not ready" in records[0]["title"]


@pytest.mark.asyncio
async def test_readiness_quiet_when_ready_or_not_applicable(records):
    now = datetime(2026, 12, 31, 9, 6, tzinfo=IST)
    assert await _run(now) == []
    er.reset_readiness()
    assert await _run(now, legs=()) is None                        # no leg expiring today
    er.reset_readiness()
    assert await _run(now, prod=False, state=(OK, True, True)) is None
    assert await _run(datetime(2026, 12, 31, 8, 59, tzinfo=IST), state=(OK, True, True)) is None
    assert records == []


@pytest.mark.asyncio
async def test_readiness_moves_with_the_open(records):
    now = datetime(2026, 12, 31, 9, 6, tzinfo=IST)
    assert await _run(now, open_t=time(17, 0), state=(OK, True, False)) is None
    assert await _run(datetime(2026, 12, 31, 17, 6, tzinfo=IST), open_t=time(17, 0),
                      state=(OK, True, False)) is not None
    assert len(records) == 1


@pytest.mark.asyncio
async def test_failed_position_fetch_is_retried_next_pass():
    async def _boom(day):
        raise RuntimeError("broker down")
    now = datetime(2026, 12, 31, 9, 6, tzinfo=IST)
    with pytest.raises(RuntimeError):
        await er.expiry_readiness_check_once(now, is_prod=lambda: True, open_time=lambda d: time(9, 0),
                                             fetch_legs=_boom)
    assert await _run(now, state=(OK, True, False)) is not None


def test_watch_loop_runs_the_readiness_check_and_open_is_resolved():
    import inspect
    from backend.api.background_tasks import expiry_watch
    src = inspect.getsource(expiry_watch.expiry_watch_once)
    assert "expiry_readiness_check_once" in src and "expiry_release_halted_check_once" in src
    assert "_widest_market_window" in inspect.getsource(er._mcx_open_time)
