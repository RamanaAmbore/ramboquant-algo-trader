"""#157 (30 Dec): the after-close report listed stale HELD rows for positions the
operator had already closed or reversed by hand. A leg is reported only while the
live position still needs that side, and by that much."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

from backend.api.algo import expiry_escalation, expiry_terminal_legs as tl
from backend.api.algo import expiry_terminal_check as tc
from backend.api.background_tasks import expiry_watch
from backend.tests.expiry_report_helpers import morning, patch_hold_store

IST = ZoneInfo("Asia/Kolkata")
CLOSE = datetime(2026, 12, 29, 23, 55, tzinfo=IST).astimezone(timezone.utc)
CLOSED, PART, REVERSED = "GOLDM26DEC123000CE", "GOLDM26DEC126000PE", "GOLDM26DEC125000PE"


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    expiry_escalation.reset_episodes()
    patch_hold_store(monkeypatch)
    yield
    expiry_escalation.reset_episodes()


def _row(i, sym, qty, side="BUY", acct="ZG0001"):
    return SimpleNamespace(id=i, status="HELD", symbol=sym, account=acct, exchange="MCX",
                           transaction_type=side, quantity=qty, filled_quantity=0,
                           detail="", broker_order_id="")


ROWS = [_row(1, CLOSED, 100), _row(2, PART, 30), _row(3, REVERSED, 50)]
BOOK = ({("ZG0001", PART): -10, ("ZG0001", REVERSED): 30}, {"ZG0001"})


async def _run(rows, book):
    async def _fetch(_now):
        return rows

    async def _live(accounts=()):
        if isinstance(book, Exception):
            raise book
        return book
    with patch("backend.shared.helpers.alert_utils._DISPATCH_LOGGER") as lg:
        sent = await tc.expiry_terminal_check_once(
            CLOSE + timedelta(minutes=6), fetch_rows=_fetch, live=_live,
            close_resolver=lambda e, d: CLOSE)
        await morning()
    return sent, "\n".join(str(c.args[0]) for c in lg.critical.call_args_list)


@pytest.mark.asyncio
async def test_only_the_still_open_quantity_is_reported():
    sent, text = await _run(ROWS, BOOK)
    assert sent == ["terminal:post:MCX"]
    assert "1 close leg(s) left open" in text and f"BUY 10 of 30 {PART}" in text
    assert CLOSED not in text and REVERSED not in text


@pytest.mark.asyncio
async def test_nothing_is_sent_when_every_position_is_closed():
    sent, text = await _run(ROWS, ({}, {"ZG0001"}))
    assert sent == [] and text == ""


@pytest.mark.asyncio
async def test_a_position_larger_than_the_order_is_reported_in_full():
    _, text = await _run([_row(1, PART, 30)], ({("ZG0001", PART): -50}, {"ZG0001"}))
    assert f"BUY 50 of 50 {PART}" in text


@pytest.mark.asyncio
@pytest.mark.parametrize("book", [({}, set()), RuntimeError("down")])
async def test_an_unread_account_is_named_and_none_of_its_legs_is_claimed_open(book):
    sent, text = await _run([_row(1, CLOSED, 100)], book)
    assert sent == ["terminal:post:MCX"] and "could not be read" in text and "Check the book" in text
    assert CLOSED not in text and "left open" not in text


def test_book_read_counts_only_accounts_with_a_fresh_frame():
    good = pd.DataFrame([{"account": "A", "tradingsymbol": "X", "quantity": -30},
                         {"account": "A", "tradingsymbol": "X", "quantity": 10}])
    failed, flat = pd.DataFrame(), pd.DataFrame()
    failed.attrs.update(fetch_failed=True, account="B")
    flat.attrs["account"] = "C"                      # read fine, holds nothing
    with patch("backend.brokers.broker_apis.fetch_positions", lambda **k: [good, failed, flat]):
        assert tl._read_book() == ({("A", "X"): -20}, {"A", "C"})     # "D": no frame


@pytest.mark.asyncio
async def test_the_watch_loop_passes_the_live_book():
    seen = {}

    async def _check(**kw):
        seen.update(kw)
    with patch.object(tc, "expiry_terminal_check_once", _check):
        await expiry_watch.expiry_watch_once()
    assert seen["live"] is tl.prod_live
