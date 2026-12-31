"""#157: the terminal check scans the legs of the close's OWN day.

The post-close window of a late MCX close starts after midnight. The scan used
to pick legs expiring on the CALENDAR day: at 00:00 on the 29th it reported
the 29th's legs as left open against the 28th's close, and at 00:00 on the
30th it missed legs really left open from the 29th. These tests run the real
`prod_scan` -> `_scan_legs` -> `scan_positions` chain with a fixed clock; only
the broker reads are faked.
"""
from datetime import date, datetime, time, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

from backend.api.algo import expiry, expiry_cycle_offsets, expiry_escalation
from backend.api.algo import expiry_terminal_check as tc
from backend.api.algo.expiry_terminal_legs import prod_scan
from backend.tests.expiry_report_helpers import morning, patch_hold_store

IST = ZoneInfo("Asia/Kolkata")
ACCT = "ZG0790"


def _ist(day, hh, mm):
    return datetime(2026, 12, day, hh, mm, tzinfo=IST)


def _opt(sym, name, strike, day):
    return {"tradingsymbol": sym, "instrument_type": "CE", "name": name, "strike": strike,
            "expiry": date(2026, 12, day), "lot_size": 1}


def _fut(sym, day, month=12, year=2026):
    return {"tradingsymbol": sym, "instrument_type": "FUT", "name": "GOLD", "strike": 0,
            "expiry": date(year, month, day), "lot_size": 1}


LEG28, LEG29 = "GOLD26DEC125000CE", "GOLD26DEC124000CE"
NIFTY28, NIFTY29 = "NIFTY26D2824000CE", "NIFTY26D2924000CE"
INSTRUMENTS = {
    "MCX": [_opt(LEG28, "GOLD", 125000, 28), _opt(LEG29, "GOLD", 124000, 29),
            _fut("GOLD27FEBFUT", 5, month=2, year=2027)],
    "NFO": [_opt(NIFTY28, "NIFTY", 24000, 28), _opt(NIFTY29, "NIFTY", 24000, 29)],
}
PRICES = {"MCX:GOLD27FEBFUT": 130000.0, "NSE:NIFTY 50": 25000.0}


@pytest.fixture(autouse=True)
def _fresh():
    expiry_escalation.reset_episodes()
    yield
    expiry_escalation.reset_episodes()


@pytest.fixture
def records(monkeypatch):
    patch_hold_store(monkeypatch)
    out = []
    with patch("backend.shared.helpers.alert_utils._DISPATCH_LOGGER") as lg:
        lg.critical.side_effect = lambda msg, extra=None: out.append(extra)
        yield out


class _Book:
    """Fake broker reads; `now` is the wall clock the engine sees."""

    def __init__(self, held, now, instruments=INSTRUMENTS, prices=PRICES):
        rows = [{"account": ACCT, "tradingsymbol": s, "quantity": 2, "product": "NRML",
                 "exchange": "NFO" if s.startswith("NIFTY") else "MCX"} for s in held]
        broker = SimpleNamespace(ltp=lambda keys: {k: {"last_price": prices[k]} for k in keys if k in prices})

        def _load(engine, exchange):
            engine._instruments_cache[exchange] = instruments[exchange]
            return instruments[exchange]
        self.patches = [
            patch("backend.shared.helpers.utils.is_prod_branch", return_value=True),
            patch("backend.api.algo.derivatives._load_instruments_items", new=AsyncMock()),
            patch.object(expiry.broker_apis, "fetch_positions", lambda *a, **k: [pd.DataFrame(rows)]),
            patch.object(expiry.ExpiryEngine, "_load_instruments", _load),
            patch("backend.brokers.registry.get_market_data_broker", lambda: broker),
            patch.object(expiry, "timestamp_indian", lambda: now),
        ]

    def __enter__(self):
        for p in self.patches:
            p.start()

    def __exit__(self, *a):
        for p in reversed(self.patches):
            p.stop()


def _resolver(mcx_hm):
    def _r(exchange, day):
        hm = mcx_hm if exchange == "MCX" else (15, 30)
        return datetime.combine(day, time(*hm), tzinfo=IST).astimezone(timezone.utc)
    return _r


async def _run(now, held, close_resolver=_resolver((23, 55)), **book):
    async def _rows(_now):
        return []
    with _Book(held, now, **book):
        sent = await tc.expiry_terminal_check_once(
            now.astimezone(timezone.utc), fetch_rows=_rows, scan=prod_scan,
            close_resolver=close_resolver)
    await morning()      # the post report is delivered next morning
    return sent


def _body(records):
    assert len(records) == 1
    body = records[0]["body"]
    assert "Position scan failed" not in body
    return body


@pytest.mark.asyncio
@pytest.mark.parametrize("hh,mm", [(0, 0), (0, 30)])
async def test_next_days_legs_are_not_reported_against_yesterdays_close(records, hh, mm):
    assert await _run(_ist(29, hh, mm), [LEG29]) == []
    assert records == []


@pytest.mark.asyncio
@pytest.mark.parametrize("hh,mm", [(0, 0), (0, 30)])
async def test_legs_left_open_at_yesterdays_close_are_reported(records, hh, mm):
    assert await _run(_ist(30, hh, mm), [LEG29]) == ["terminal:post:MCX"]
    assert LEG29 in _body(records)


@pytest.mark.asyncio
@pytest.mark.parametrize("now,phase", [(_ist(28, 23, 46), "urgent"), (_ist(29, 0, 0), "post")])
async def test_only_the_close_days_leg_is_listed(records, now, phase):
    assert await _run(now, [LEG28, LEG29]) == [f"terminal:{phase}:MCX"]
    body = _body(records)
    assert LEG28 in body and LEG29 not in body


@pytest.mark.asyncio
@pytest.mark.parametrize("now,phase", [(_ist(28, 23, 21), "urgent"), (_ist(28, 23, 36), "post"),
                                       (_ist(29, 0, 0), "post")])
async def test_summer_2330_close(records, now, phase):
    out = await _run(now, [LEG28, LEG29], close_resolver=_resolver((23, 30)))
    assert out == [f"terminal:{phase}:MCX"]
    body = _body(records)
    assert LEG28 in body and LEG29 not in body


@pytest.mark.asyncio
@pytest.mark.parametrize("hh,mm,phase", [(15, 21, "urgent"), (15, 36, "post")])
async def test_nfo_1530_close_unchanged(records, hh, mm, phase):
    assert await _run(_ist(28, hh, mm), [NIFTY28, NIFTY29]) == [f"terminal:{phase}:NFO"]
    body = _body(records)
    assert NIFTY28 in body and NIFTY29 not in body


@pytest.mark.asyncio
async def test_special_session_close_scans_its_own_day(records, monkeypatch):
    def _special(exchange, day):
        if exchange == "MCX" and day == date(2026, 12, 28):
            return [SimpleNamespace(date=day, is_open=True, open_time=time(18, 0),
                                    close_time=time(23, 50))]
        return []
    monkeypatch.setattr(expiry_cycle_offsets, "_special_session_rows", _special)
    out = await _run(_ist(29, 0, 0), [LEG28, LEG29], close_resolver=None)
    assert out == ["terminal:post:MCX"]
    body = _body(records)
    assert LEG28 in body and LEG29 not in body


@pytest.mark.asyncio
async def test_a_future_expiring_on_the_close_day_still_prices_that_days_legs(records):
    """After midnight the close day's future is still the underlying of its legs."""
    instruments = {**INSTRUMENTS, "MCX": INSTRUMENTS["MCX"] + [_fut("GOLD26DECFUT", 28)]}
    prices = {"MCX:GOLD26DECFUT": 130000.0, "MCX:GOLD27FEBFUT": 100000.0}
    assert await _run(_ist(29, 0, 0), [LEG28], instruments=instruments,
                      prices=prices) == ["terminal:post:MCX"]
    assert LEG28 in _body(records)


@pytest.mark.asyncio
@pytest.mark.parametrize("mm", [5, 30])
@pytest.mark.parametrize("special_close", [None, time(23, 30)])
async def test_year_end_close_checked_after_midnight(records, monkeypatch, mm, special_close):
    """31 Dec close (regular, or a 23:30 special session) checked on 1 Jan."""
    def _rows(exchange, day):
        if special_close and exchange == "MCX" and day == date(2026, 12, 31):
            return [SimpleNamespace(date=day, is_open=True, open_time=time(18, 0),
                                    close_time=special_close)]
        return []
    monkeypatch.setattr(expiry_cycle_offsets, "_special_session_rows", _rows)
    old, new = "GOLD26DEC125000CE", "GOLD27JAN125000CE"
    instruments = {**INSTRUMENTS, "MCX": [
        _opt(old, "GOLD", 125000, 31),
        {**_opt(new, "GOLD", 125000, 31), "expiry": date(2027, 1, 1)},
        _fut("GOLD27FEBFUT", 5, month=2, year=2027)]}
    now = datetime(2027, 1, 1, 0, mm, tzinfo=IST)
    assert await _run(now, [old, new], close_resolver=None,
                      instruments=instruments) == ["terminal:post:MCX"]
    body = _body(records)
    assert old in body and new not in body
    assert "Thu 31 Dec" in records[0]["title"]


def test_a_scan_without_a_day_still_takes_the_calendar_day():
    """The close agent, trigger, dead-man and plan callers are unchanged."""
    with _Book([LEG28, LEG29], _ist(29, 10, 0)):
        assert [p.tradingsymbol for p in expiry.ExpiryEngine().scan_positions()] == [LEG29]
