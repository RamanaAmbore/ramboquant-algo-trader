"""#110 R10: a check is marked done only after its alert decision.

Characterised first: the dead-man and readiness checks set their done marker
right after the scan, so a failure in the next step (row read, agent state
read) lost the check for the day; and an instruments-load failure produced an
empty scan that read as "no legs expire today".
"""
from datetime import datetime, time, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from zoneinfo import ZoneInfo

import pytest

from backend.api.algo import chase as _chase  # noqa: F401  (import order)
from backend.api.algo import expiry_check_inputs as ci, expiry_deadman as dm
from backend.api.algo import expiry_escalation, expiry_readiness as er

IST = ZoneInfo("Asia/Kolkata")
CLOSE = datetime(2026, 12, 29, 23, 55, tzinfo=IST).astimezone(timezone.utc)
FAR = datetime(2026, 12, 29, 3, 0, tzinfo=IST).astimezone(timezone.utc)
NOW = CLOSE - timedelta(minutes=64)          # T-64: cycle 1 dead-man window
OPEN_NOW = datetime(2026, 12, 29, 9, 10, tzinfo=IST)
LEG = SimpleNamespace(account="ZG0790", tradingsymbol="GOLDM26DEC130000CE", exchange="MCX",
                      residual_qty=2)


@pytest.fixture(autouse=True)
def _fresh():
    expiry_escalation.reset_episodes(); dm.reset_deadman(); er._CHECKED.clear()
    yield
    expiry_escalation.reset_episodes(); dm.reset_deadman(); er._CHECKED.clear()


@pytest.fixture
def records():
    out = []
    with patch("backend.shared.helpers.alert_utils._DISPATCH_LOGGER") as lg:
        lg.critical.side_effect = lambda msg, extra=None: out.append(extra)
        yield out


async def _deadman(scan, fetch_rows):
    return await dm.expiry_deadman_check_once(
        NOW, is_prod=lambda: True, scan=scan, fetch_rows=fetch_rows,
        close_resolver=lambda x, day: CLOSE if x == "MCX" else FAR)


@pytest.mark.asyncio
async def test_deadman_row_read_failure_is_retried_not_lost(records):
    scan = AsyncMock(return_value=[LEG])
    with pytest.raises(RuntimeError):
        await _deadman(scan, AsyncMock(side_effect=RuntimeError("db down")))
    assert dm._CHECKED == {} and records == []
    assert await _deadman(scan, AsyncMock(return_value=[])) == ["deadman:MCX:1"]
    assert dm._CHECKED == {"MCX:1": "2026-12-29"} and len(records) == 1
    assert await _deadman(scan, AsyncMock(return_value=[])) == []
    assert scan.await_count == 2            # done: no third scan


@pytest.mark.asyncio
async def test_deadman_instruments_failure_alerts_and_is_not_no_legs(records):
    scan = AsyncMock(side_effect=ci.InstrumentsNotLoaded("MCX instrument list failed to load"))
    assert await _deadman(scan, AsyncMock(return_value=[])) == []
    assert dm._CHECKED == {} and len(records) == 1
    assert "blind" in records[0]["title"] and records[0]["action_required"] is True
    assert await _deadman(scan, AsyncMock(return_value=[])) == []
    assert scan.await_count == 2 and len(records) == 1   # retried, alerted once
    good = AsyncMock(return_value=[])
    assert await _deadman(good, AsyncMock(return_value=[])) == []
    assert dm._CHECKED == {"MCX:1": "2026-12-29"}        # a real empty scan is done


def test_an_empty_instrument_list_the_engine_needed_raises():
    ci.assert_instruments_loaded(SimpleNamespace(_instruments_cache={}), "MCX")       # not needed
    ci.assert_instruments_loaded(SimpleNamespace(_instruments_cache={"MCX": [1]}), "MCX")
    ci.assert_instruments_loaded(SimpleNamespace(_instruments_cache={"NFO": []}), "MCX")
    with pytest.raises(ci.InstrumentsNotLoaded):
        ci.assert_instruments_loaded(SimpleNamespace(_instruments_cache={"MCX": []}), "MCX")
    with pytest.raises(ci.InstrumentsNotLoaded):
        ci.assert_instruments_loaded(SimpleNamespace(_instruments_cache={"NFO": []}), "NSE")


def test_the_real_scans_check_the_instrument_list():
    import inspect
    assert "assert_instruments_loaded(engine, exchange)" in inspect.getsource(dm._scan_legs)
    assert 'assert_instruments_loaded(engine, "MCX")' in inspect.getsource(er._fetch_mcx_legs_expiring)


async def _readiness(fetch_legs, fetch_state):
    return await er.expiry_readiness_check_once(
        OPEN_NOW, is_prod=lambda: True, open_time=lambda d: time(9, 0),
        fetch_legs=fetch_legs, fetch_state=fetch_state)


@pytest.mark.asyncio
async def test_readiness_state_read_failure_is_retried_not_lost(records):
    legs = AsyncMock(return_value=[1])
    with pytest.raises(RuntimeError):
        await _readiness(legs, AsyncMock(side_effect=RuntimeError("db down")))
    assert er._CHECKED == {}
    state = AsyncMock(return_value=({}, True, False))
    problems = await _readiness(legs, state)
    assert problems and er._CHECKED == {"MCX": "2026-12-29"} and len(records) == 1
    assert await _readiness(legs, state) is None and legs.await_count == 2


@pytest.mark.asyncio
async def test_readiness_instruments_failure_alerts_and_retries(records):
    boom = AsyncMock(side_effect=ci.InstrumentsNotLoaded("MCX instrument list failed to load"))
    assert await _readiness(boom, AsyncMock()) is None
    assert er._CHECKED == {} and len(records) == 1 and "readiness check is blind" in records[0]["title"]
    assert await _readiness(AsyncMock(return_value=[]), AsyncMock()) is None
    assert er._CHECKED == {"MCX": "2026-12-29"}          # a real "no legs" is done
