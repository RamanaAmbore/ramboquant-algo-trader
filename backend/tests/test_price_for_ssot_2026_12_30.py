"""#187 holes of `helpers/price_for`: session by capture time, exited (qty=0) and flagged rows
never a price, a contract first held today reads `price_snapshot`, broker fallbacks flagged."""
from __future__ import annotations

import json

import pytest

from backend.api.helpers import price_for as pf
from backend.api.persistence import price_snapshot_store as store
from backend.tests.price_snapshot_world import FRI, MON, SAT, THU, at, world  # noqa: F401

pytestmark = pytest.mark.asyncio

SYM = "HELD"
PAIR = ("NSE", SYM)


@pytest.fixture
async def stored(world, monkeypatch):
    monkeypatch.setattr(pf, "async_session", world.factory)
    monkeypatch.setattr(pf, "clock", lambda: world.now)
    pf._phases.clear()
    return world


async def _shown(world, now, pair=PAIR, ltp=120.0, close=90.0):
    pf._phases.clear()
    world.now = now
    got = await pf.resolve({pair: (ltp, close)}, now)
    price, prev, estimated, _ = got[pair]
    return price, prev, estimated


async def test_a_friday_row_captured_under_saturdays_date_is_fridays(stored):
    """The session is the capture time's, not the row's calendar date."""
    await stored.book(SYM, session=SAT, ltp=111, captured=at(SAT, 3))
    assert await _shown(stored, at(MON, 10)) == (120.0, 111.0, False)


async def test_a_price_captured_while_trading_is_no_settlement(stored):
    """An afternoon capture filed under the day is never that day's close."""
    await store.write({PAIR: 100.0}, FRI, settled=True)
    await stored.book(SYM, session=FRI, ltp=87, captured=at(FRI, 14))
    assert await _shown(stored, at(MON, 10)) == (120.0, 100.0, False)


async def test_an_exited_row_is_never_a_price_or_previous_close(stored):
    await stored.book(SYM, session=THU, ltp=101)
    await stored.book(SYM, session=FRI, ltp=55, qty=0)        # exit VWAP
    await store.write({PAIR: 108.0}, FRI, settled=True)
    assert await _shown(stored, at(MON, 10)) == (120.0, 108.0, False)
    assert await _shown(stored, at(SAT, 12)) == (108.0, 101.0, False)


async def test_an_exited_account_does_not_hide_one_still_holding(stored):
    await stored.book(SYM, session=FRI, ltp=111)
    await stored.book(SYM, session=FRI, ltp=55, qty=0, account="A2", captured=at(FRI, 15, 50))
    assert (await _shown(stored, at(MON, 10)))[1] == 111.0


async def test_a_flagged_broker_fallback_is_not_a_book_price(stored):
    from sqlalchemy import text
    await store.write({PAIR: 108.0}, FRI, settled=True)
    await stored.book(SYM, session=FRI, ltp=77)
    async with stored.factory() as s:
        await s.execute(text("UPDATE daily_book SET payload_json = :p"),
                        {"p": json.dumps({"snapshot_extras": {"ltp_source": "broker_close"}})})
        await s.commit()
    assert (await _shown(stored, at(MON, 10)))[1] == 108.0


async def test_first_held_today_reads_the_stored_close(stored):
    """Today's row (captured mid-session) gives no previous close; the snapshot does."""
    await store.write({PAIR: 108.0}, FRI, settled=True)
    await stored.book(SYM, session=MON, ltp=119, captured=at(MON, 11))
    assert await _shown(stored, at(MON, 12)) == (120.0, 108.0, False)


async def test_an_older_value_is_used_but_flagged(stored):
    await stored.book(SYM, session=THU, ltp=101)
    assert await _shown(stored, at(MON, 10)) == (120.0, 101.0, True)


async def test_the_broker_close_is_the_last_resort_and_flagged(stored):
    assert await _shown(stored, at(MON, 10)) == (120.0, 90.0, True)
    assert await _shown(stored, at(SAT, 12)) == (120.0, 90.0, True)


async def test_an_unknown_calendar_answers_nothing(stored, monkeypatch):
    from backend.api.algo import market_cycle_calendar as cal
    from backend.api.algo.market_cycle_types import UNKNOWN

    async def unknown(*a):
        return UNKNOWN
    monkeypatch.setattr(cal, "market_day", unknown)
    pf._phases.clear()
    assert await pf.resolve({PAIR: (120.0, 90.0)}, at(MON, 10)) == {}


async def test_a_missed_book_write_keeps_the_older_book_price(stored):
    """Q6 (not approved): with no book at all for the session, the stored snapshot never
    replaces a held symbol's older `daily_book.ltp`."""
    await stored.book(SYM, session=THU, ltp=101)
    await store.write({PAIR: 108.0}, FRI, settled=True)
    assert await _shown(stored, at(MON, 10)) == (120.0, 101.0, True)


async def test_a_contract_not_in_a_written_book_takes_the_stored_close(stored):
    """Held long ago, bought again today: Friday's book exists without it."""
    await stored.book(SYM, session=THU, ltp=101)
    await stored.book("OTHER", session=FRI, ltp=5)
    await store.write({PAIR: 108.0}, FRI, settled=True)
    assert await _shown(stored, at(MON, 10)) == (120.0, 108.0, False)


@pytest.mark.parametrize("hm", [(8, 5), (9, 5)])
async def test_a_capture_between_0800_and_the_open_is_no_settlement(stored, hm):
    """The protected cut: only captures before 08:00 (or after the close) settle."""
    await stored.book(SYM, session=FRI, ltp=111)
    await stored.book(SYM, session=MON, ltp=119, account="A2", captured=at(MON, *hm))
    assert (await _shown(stored, at(MON, 10)))[1] == 111.0
