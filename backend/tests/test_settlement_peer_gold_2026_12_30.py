"""#186: an account that re-enters a contract must not take its own weeks-old
settlement row as prev_close. The last completed session's price for the contract
(daily_book.ltp of any account, else the settled price_snapshot) replaces it."""
from __future__ import annotations

from datetime import date, datetime
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

from backend.api.helpers import settlement_peer as sp
from backend.api.routes import positions as pos

IST = ZoneInfo("Asia/Kolkata")
SYM = "GOLD27FEBFUT"
LAST = date(2026, 12, 29)
CUTOFF = datetime(2026, 12, 30, 8, 0, tzinfo=IST)
FRESH = datetime(2026, 12, 30, 0, 9, tzinfo=IST)     # session 29
OLD = datetime(2026, 12, 19, 0, 11, tzinfo=IST)      # session 18


class _Result:
    def __init__(self, rows):
        self._rows = rows

    def all(self):
        return self._rows


class _DB:
    """Answers each statement from its table; records the SQL."""

    def __init__(self, own=(), peers=(), stored=()):
        self.own, self.peers, self.stored, self.sql = list(own), list(peers), list(stored), []

    def __call__(self):
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def execute(self, stmt, params=None):
        q = str(stmt)
        self.sql.append(q)
        if "price_snapshot" in q:
            return _Result(self.stored)
        if "AS peer_ltp" in q:
            return _Result(self.peers)
        if "snapshot_close" in q:
            return _Result([(a, s, v, None, None, None, at) for a, s, v, at in self.own])
        if "AS ref_close" in q:
            return _Result([(a, s, v, at) for a, s, v, at in self.own])
        return _Result([])


@pytest.fixture(autouse=True)
def _calendar():
    async def _cutoff(_gate):
        return CUTOFF
    with patch.object(sp, "last_completed_session", lambda ex, now=None: LAST), \
         patch("backend.api.helpers.session_bound.last_completed_session",
               lambda ex, now=None: LAST), \
         patch("backend.api.helpers.exchange_clock.settlement_cutoff_for", _cutoff):
        yield


def _frame(*accounts, exchange="MCX", broker=123690.0):
    return pd.DataFrame([{
        "account": a, "tradingsymbol": SYM, "exchange": exchange, "quantity": -100,
        "last_price": 123499.0, "prev_close": broker, "day_change_val": 0.0,
    } for a in accounts])


async def _run(raw, db):
    with patch("backend.api.database.async_session", db):
        await pos._override_stale_close_from_snapshot(raw)
    return raw


def _estimated(raw, i):
    return "price_estimated" in raw.columns and bool(raw.at[i, "price_estimated"] is True
                                                     or raw.at[i, "price_estimated"] == 1)


@pytest.mark.asyncio
async def test_old_own_row_takes_the_other_accounts_last_session_price():
    db = _DB(own=[("A", SYM, 123710.0, FRESH), ("B", SYM, 125800.0, OLD)],
             peers=[("MCX", SYM, 123710.0, FRESH)])
    raw = await _run(_frame("A", "B"), db)
    assert list(raw["prev_close"]) == [123710.0, 123710.0]
    assert not _estimated(raw, 0) and not _estimated(raw, 1)


@pytest.mark.asyncio
async def test_account_with_no_row_takes_the_last_session_price_too():
    db = _DB(own=[("A", SYM, 123710.0, FRESH)], peers=[("MCX", SYM, 123710.0, FRESH)])
    raw = await _run(_frame("A", "B"), db)
    assert list(raw["prev_close"]) == [123710.0, 123710.0]


@pytest.mark.asyncio
async def test_settled_price_snapshot_when_no_book_row_of_the_last_session():
    db = _DB(own=[("B", SYM, 125800.0, OLD)], peers=[("MCX", SYM, 125800.0, OLD)],
             stored=[("MCX", SYM, LAST, 123710.0)])
    raw = await _run(_frame("B"), db)
    assert raw.at[0, "prev_close"] == 123710.0
    assert not _estimated(raw, 0)


@pytest.mark.asyncio
async def test_nothing_newer_keeps_the_old_price_flagged():
    db = _DB(own=[("B", SYM, 125800.0, OLD)])
    raw = await _run(_frame("B"), db)
    assert raw.at[0, "prev_close"] == 125800.0
    assert _estimated(raw, 0)


@pytest.mark.asyncio
async def test_an_nco_price_never_serves_mcx():
    db = _DB(own=[("B", SYM, 125800.0, OLD)], peers=[("NCO", SYM, 111.0, FRESH)],
             stored=[("NCO", SYM, LAST, 111.0)])
    raw = await _run(_frame("B"), db)
    assert raw.at[0, "prev_close"] == 125800.0


@pytest.mark.asyncio
async def test_fresh_rows_run_no_extra_query():
    db = _DB(own=[("A", SYM, 123710.0, FRESH)])
    raw = await _run(_frame("A"), db)
    assert raw.at[0, "prev_close"] == 123710.0
    assert not [q for q in db.sql if "AS peer_ltp" in q or "price_snapshot" in q]


@pytest.mark.asyncio
async def test_no_own_row_and_no_broker_close_still_takes_the_session_price():
    db = _DB(peers=[("MCX", SYM, 123710.0, FRESH)])
    raw = await _run(_frame("B", broker=0.0), db)
    assert raw.at[0, "prev_close"] == 123710.0
    assert raw.at[0, "day_change_val"] == pytest.approx((123499.0 - 123710.0) * -100)


@pytest.mark.asyncio
async def test_failing_price_snapshot_query_keeps_the_peer_hit():
    class _Boom(_DB):
        async def execute(self, stmt, params=None):
            if "price_snapshot" in str(stmt):
                raise RuntimeError("no table")
            return await super().execute(stmt, params)
    refs: dict = {}
    with patch("backend.api.database.async_session", _Boom(peers=[("MCX", SYM, 123710.0, FRESH)])):
        await sp.use_last_session_price(
            refs, {}, {("B", SYM): "MCX", ("B", "OTHER"): "MCX"}, CUTOFF)
    assert refs == {("B", SYM): 123710.0}


@pytest.mark.asyncio
async def test_holdings_override_is_bounded_the_same_way():
    class _H(_DB):
        async def execute(self, stmt, params=None):
            if "kind = 'holdings'" in str(stmt):
                return _Result([("B", "GOLDBEES", 90.0, OLD)])
            return await super().execute(stmt, params)
    from backend.api.routes.holdings import _override_stale_close_for_holdings
    raw = pd.DataFrame([{"account": "B", "tradingsymbol": "GOLDBEES", "exchange": "NSE",
                         "quantity": 10, "last_price": 101.0, "prev_close": 99.0,
                         "day_change_val": 20.0, "day_change": 2.0}])
    with patch("backend.api.database.async_session", _H(peers=[("NSE", "GOLDBEES", 100.0, FRESH)])):
        await _override_stale_close_for_holdings(raw)
    assert raw.at[0, "prev_close"] == 100.0
    assert raw.at[0, "day_change_val"] == pytest.approx(10.0)


@pytest.mark.asyncio
async def test_closed_hours_batch_rows_are_bounded_by_their_own_batch():
    batch = datetime(2026, 12, 30, 0, 9, tzinfo=IST)
    row = lambda acct, settle, at: (acct, SYM, "MCX", -100, 0, 123499.0, 0, 0, None, batch,
                                    123690.0, None, None, None, None, None, 100, settle, at)
    db = _DB(peers=[("MCX", SYM, 123710.0, datetime(2026, 12, 29, 0, 9, tzinfo=IST))])
    with patch("backend.api.database.async_session", db), \
         patch.object(sp, "last_completed_session", lambda ex, now=None: date(2026, 12, 28)):
        out = await sp.bound_snapshot_rows(
            [row("B", 125800.0, OLD), row("C", None, None)], settle=17, settle_at=18)
    assert [r[17] for r in out] == [123710.0, 123710.0]


def test_own_reference_queries_skip_flat_rows():
    """A flat row stores the exit VWAP as ltp (daily_snapshot writer)."""
    import inspect
    from backend.api.routes import positions_snapshot_close as sc
    from backend.api.routes.holdings_settlement import _settle_batch_cte
    assert "qty <> 0" in _settle_batch_cte("positions")
    for fn in (sc._fetch_snapshot_close_map, pos._apply_second_pass_fallback):
        assert "price_row_sql(" in inspect.getsource(fn), fn.__name__


@pytest.mark.asyncio
async def test_closed_exchange_settlement_map_is_bounded_the_same_way():
    """The overlay's map (batch of 29 Dec) replaces an account's 11-day-old row."""
    from backend.api.routes import holdings_settlement as hs

    class _M(_DB):
        async def execute(self, stmt, params=None):
            if "sb.settle_ltp" in str(stmt):
                return _Result([("B", SYM, "MCX", 125800.0, OLD, FRESH)])
            return await super().execute(stmt, params)

    with patch("backend.api.database.async_session",
               _M(peers=[("MCX", SYM, 123710.0, datetime(2026, 12, 29, 0, 9, tzinfo=IST))])), \
         patch.object(sp, "last_completed_session", lambda ex, now=None: date(2026, 12, 28)):
        assert await hs._snapshot_settlement_map("positions") == {("B", SYM): 123710.0}


def test_peer_lookup_skips_flat_rows():
    """A flat row's ltp is the exit price, not the settlement."""
    assert "qty <> 0" in sp._PEER_SQL
    assert "captured_at < :cutoff" in sp._PEER_SQL
