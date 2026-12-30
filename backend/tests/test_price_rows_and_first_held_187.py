"""#187: exited and flagged daily_book rows are never a price; a contract first
held today gets the previous close `price_for` shows for it."""
from __future__ import annotations

import inspect
from datetime import date, datetime
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pandas as pd
import pytest
from sqlalchemy import create_engine, text

from backend.api.helpers import settlement_peer as sp
from backend.api.helpers import snapshot_gate
from backend.api.helpers.snapshot_sql import price_row_sql
from backend.api.routes import holdings as h
from backend.api.routes import holdings_settlement as hs
from backend.api.routes import positions as pos
from backend.api.routes import positions_model_pnl, positions_snapshot_close

IST = ZoneInfo("Asia/Kolkata")
LAST, OLDER = date(2026, 12, 29), date(2026, 12, 24)
KEY = ("A", "GOLD27FEBFUT")


def test_predicate_skips_exited_and_flagged_rows():
    conn = create_engine("sqlite://").connect()
    conn.execute(text("CREATE TABLE b (s TEXT, qty INT, payload_json TEXT)"))
    for s, qty, payload in (
            ("good", 5, '{"snapshot_extras": {"settled": true}}'), ("bare", -5, None),
            ("exited", 0, None), ("broker", 5, '{"ltp_source": "broker_close"}'),
            ("vwap", 5, '{"ltp_source": "exit_vwap"}')):
        conn.execute(text("INSERT INTO b VALUES (:s, :q, :p)"), dict(s=s, q=qty, p=payload))
    for alias, sql in (("", "SELECT s FROM b WHERE "), ("x", "SELECT s FROM b x WHERE ")):
        assert [r[0] for r in conn.execute(text(sql + price_row_sql(alias)))] == ["good", "bare"]


@pytest.mark.parametrize("reader", [
    positions_snapshot_close._fetch_snapshot_close_map, pos._apply_second_pass_fallback,
    pos._positions_snapshot, positions_model_pnl, h._override_stale_close_for_holdings,
    hs._settle_batch_cte, snapshot_gate.latest_snapshot_ltp_map])
def test_every_price_reader_uses_the_predicate(reader):
    assert "price_row_sql(" in inspect.getsource(reader)


def test_holdings_snapshot_and_peer_sql_carry_it():
    assert "ltp_source" in h._HOLDINGS_SNAPSHOT_SQL.split("prev_batch AS")[1]
    assert "ltp_source" in sp._PEER_SQL and "ltp_source" in hs._settle_batch_cte("positions")


class _DB:
    def __init__(self, stored=()):
        self.stored = list(stored)

    def __call__(self):
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def execute(self, stmt, params=None):
        rows = self.stored if "price_snapshot" in str(stmt) else []

        class _R:
            def all(self):
                return rows
        return _R()


async def _apply(stored, broker=123690.0):
    raw = pd.DataFrame([{"account": KEY[0], "tradingsymbol": KEY[1], "exchange": "MCX",
                         "prev_close": broker}])
    with patch("backend.api.database.async_session", _DB(stored)), \
         patch.object(sp, "last_completed_session", lambda ex, now=None: LAST):
        await sp.apply_to_frame(raw, {}, datetime(2026, 12, 30, 8, 0, tzinfo=IST))
    return raw


def _flag(raw):
    return bool(raw["price_estimated"].iloc[0]) if "price_estimated" in raw.columns else False


@pytest.mark.asyncio
async def test_first_held_takes_the_stored_price_of_the_last_session():
    raw = await _apply([("MCX", KEY[1], OLDER, 1.0), ("MCX", KEY[1], LAST, 123710.0)])
    assert raw.at[0, "prev_close"] == 123710.0 and not _flag(raw)
    assert "AND settled" not in sp._STORED_SQL and "settled AND" not in sp._STORED_SQL


@pytest.mark.asyncio
async def test_first_held_takes_an_older_stored_price_flagged():
    raw = await _apply([("MCX", KEY[1], OLDER, 123000.0)])
    assert raw.at[0, "prev_close"] == 123000.0
    from backend.api.helpers.session_bound import flag_stale_close
    with patch("backend.api.helpers.session_bound.last_completed_session",
               lambda ex, now=None: LAST):
        assert flag_stale_close(raw, raw.attrs["_snapshot_ref_at"]) == [0]


@pytest.mark.asyncio
async def test_first_held_with_nothing_stored_flags_the_broker_close():
    raw = await _apply([])
    assert raw.at[0, "prev_close"] == 123690.0 and _flag(raw)
