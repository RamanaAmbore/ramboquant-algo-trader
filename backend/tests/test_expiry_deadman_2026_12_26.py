"""#127: independent dead-man check on the expiry close cycles. If a cycle's
start passed and the agent staged nothing for legs that still need closing,
a critical alert names them. Runs for a 23:55, a 23:30 and a 15:30 close."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from zoneinfo import ZoneInfo

import pytest

from backend.api.algo import chase as _chase  # noqa: F401  (import order)
from backend.api.algo import expiry_deadman as dm, expiry_escalation

IST = ZoneInfo("Asia/Kolkata")
CLOSES = [("MCX", 23, 55), ("MCX", 23, 30), ("NFO", 15, 30)]
SYM = "GOLD26DEC130000CE"


def _close(h, m):
    return datetime(2026, 12, 31, h, m, tzinfo=IST).astimezone(timezone.utc)


def _leg(sym=SYM, residual=2):
    return SimpleNamespace(account="ZG0790", tradingsymbol=sym, exchange="MCX", residual_qty=residual)


def _row(created, status="UNFILLED", sym=SYM, side="SELL"):
    return SimpleNamespace(account="ZG0790", symbol=sym, transaction_type=side,
                           created_at=created, status=status)


@pytest.fixture(autouse=True)
def _fresh():
    expiry_escalation.reset_episodes()
    dm.reset_deadman()
    yield
    expiry_escalation.reset_episodes()
    dm.reset_deadman()


@pytest.fixture
def records():
    out = []
    with patch("backend.shared.helpers.alert_utils._DISPATCH_LOGGER") as lg:
        lg.critical.side_effect = lambda msg, extra=None: out.append(extra)
        yield out


async def _run(exchange, close, mins_before, *, legs=None, rows=(), prod=True, scan=None):
    other = datetime(2026, 12, 31, 3, 0, tzinfo=IST).astimezone(timezone.utc)   # far away
    scan = scan or AsyncMock(return_value=[_leg()] if legs is None else legs)
    sent = await dm.expiry_deadman_check_once(
        close - timedelta(minutes=mins_before), is_prod=lambda: prod,
        close_resolver=lambda x, day: close if x == exchange else other,
        scan=scan, fetch_rows=AsyncMock(return_value=list(rows)))
    return sent, scan


@pytest.mark.asyncio
@pytest.mark.parametrize("exchange,h,m", CLOSES)
async def test_alerts_once_per_cycle_when_nothing_was_staged(records, exchange, h, m):
    close = _close(h, m)
    assert (await _run(exchange, close, 66))[0] == []                  # T-66: inside the grace
    sent, scan = await _run(exchange, close, 65)                       # T-65 = start + 5
    assert sent == [f"deadman:{exchange}:1"] and scan.await_count == 1
    sent, scan = await _run(exchange, close, 60)
    assert sent == [] and scan.await_count == 0                        # one scan per cycle
    assert (await _run(exchange, close, 20))[0] == [f"deadman:{exchange}:2"]
    assert len(records) == 2
    assert "cycle 1 did not run" in records[0]["title"] and "ZG0790" not in records[0]["body"]
    assert records[0]["action_required"] is True and SYM in records[0]["body"]


@pytest.mark.asyncio
async def test_quiet_when_the_agent_staged_the_leg_or_is_working_it(records):
    close = _close(23, 55)
    staged = [_row(close - timedelta(minutes=70))]
    assert (await _run("MCX", close, 65, rows=staged))[0] == []
    dm.reset_deadman()
    working = [_row(close - timedelta(minutes=68), status="OPEN")]     # cycle 1 chase still open
    assert (await _run("MCX", close, 20, rows=working))[0] == []
    dm.reset_deadman()
    assert (await _run("MCX", close, 20, legs=[]))[0] == []            # nothing to close
    assert records == []


@pytest.mark.asyncio
async def test_cycle_1_row_does_not_cover_cycle_2(records):
    close = _close(23, 55)
    unfilled_c1 = [_row(close - timedelta(minutes=70), status="UNFILLED")]
    assert (await _run("MCX", close, 20, rows=unfilled_c1))[0] == ["deadman:MCX:2"]


@pytest.mark.asyncio
async def test_only_the_unhandled_leg_is_named(records):
    close = _close(23, 55)
    legs = [_leg(), _leg(sym="GOLDM26DEC130000PE", residual=-1)]
    await _run("MCX", close, 65, legs=legs, rows=[_row(close - timedelta(minutes=70))])
    assert "GOLDM26DEC130000PE" in records[0]["body"] and SYM + " " not in records[0]["body"]


@pytest.mark.asyncio
async def test_not_on_dev_not_outside_a_cycle_and_scan_failure_is_retried(records):
    close = _close(23, 55)
    assert (await _run("MCX", close, 65, prod=False))[1].await_count == 0
    assert (await _run("MCX", close, 90))[1].await_count == 0
    assert (await _run("MCX", close, -5))[1].await_count == 0          # after the close
    with pytest.raises(RuntimeError):
        await _run("MCX", close, 65, scan=AsyncMock(side_effect=RuntimeError("broker")))
    assert (await _run("MCX", close, 64))[0] == ["deadman:MCX:1"]


def test_watch_loop_runs_it_and_the_offset_is_seeded():
    import inspect
    from backend.api.background_tasks import expiry_watch
    from backend.shared.helpers import settings as st
    assert "expiry_deadman_check_once" in inspect.getsource(expiry_watch.expiry_watch_once)
    assert "expiry.deadman_after_cycle_start_min" in {s[1] for s in st.SEEDS}
