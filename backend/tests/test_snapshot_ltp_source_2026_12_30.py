"""#187: a broker close or an exit VWAP stored as `daily_book.ltp` is flagged in
`payload_json.snapshot_extras.ltp_source`; a flagged broker close never replaces a real
price; price readers skip exited (qty 0) and flagged rows."""
from __future__ import annotations

import json
from datetime import date

import pytest

from backend.api.algo import daily_snapshot as ds
from backend.api.algo import daily_snapshot_upsert as up
from backend.tests.price_snapshot_world import FRI, THU, at, world  # noqa: F401

_NOW = at(FRI, 23, 45)


def _source(row: dict):
    return json.loads(row["payload_json"])["snapshot_extras"].get("ltp_source")


def _position(**kw):
    raw = {"tradingsymbol": "X", "exchange": "NSE", "quantity": 5, "average_price": 90.0,
           "last_price": 100.0, "close_price": 95.0, "pnl": 50.0, **kw}
    [row] = ds._positions_rows("A1", FRI, [raw], _NOW, market_open=False)
    return row


def _holding(**kw):
    raw = {"tradingsymbol": "X", "exchange": "NSE", "quantity": 5, "average_price": 90.0,
           "last_price": 100.0, "close_price": 95.0, "pnl": 50.0, "day_change": 5.0, **kw}
    [row] = ds._holdings_rows("A1", FRI, [raw], _NOW, market_open=False)
    return row


@pytest.mark.parametrize("build", [_position, _holding])
def test_a_traded_price_is_not_flagged(build):
    row = build()
    assert (row["ltp"], _source(row)) == (100.0, None)


@pytest.mark.parametrize("build", [_position, _holding])
def test_a_broker_close_stored_as_ltp_is_flagged(build):
    row = build(last_price=0)
    assert (row["ltp"], _source(row)) == (95.0, "broker_close")


def test_an_exit_vwap_is_flagged():
    row = _position(quantity=0, day_sell_quantity=5, day_sell_value=515.0,
                    overnight_quantity=5)
    assert (row["ltp"], _source(row)) == (103.0, "exit_vwap")


def _upsert_row(ltp, source, hour):
    extras = {"ltp_source": source} if source else {}
    return {"date": FRI, "account": "A1", "segment": "equity", "kind": "positions",
            "symbol": "X", "exchange": "NSE", "qty": 5, "lots": 5, "lot_size": 1,
            "avg_cost": 90.0, "ltp": ltp, "day_pnl": ltp, "total_pnl": 1.0,
            "previous_close": 95.0, "previous_close_backup": 95.0,
            "prev_close_source": "broker", "captured_at": at(FRI, hour),
            "payload_json": json.dumps({"snapshot_extras": extras})}


@pytest.mark.asyncio
async def test_a_flagged_close_never_replaces_a_real_price(world):
    await world.sql("CREATE UNIQUE INDEX IF NOT EXISTS uq_t ON daily_book "
                    "(date, account, kind, symbol)")
    async with world.factory() as s:
        await s.execute(up._UPSERT_SQL, _upsert_row(100.0, None, 16))
        await s.execute(up._UPSERT_SQL, _upsert_row(95.0, "broker_close", 23))
        await s.commit()
    [(ltp, day, payload)] = await world.sql("SELECT ltp, day_pnl, payload_json FROM daily_book")
    assert (float(ltp), float(day)) == (100.0, 100.0)
    assert "ltp_source" not in payload


@pytest.mark.asyncio
async def test_a_real_price_replaces_a_flagged_one(world):
    await world.sql("CREATE UNIQUE INDEX IF NOT EXISTS uq_t ON daily_book "
                    "(date, account, kind, symbol)")
    async with world.factory() as s:
        await s.execute(up._UPSERT_SQL, _upsert_row(95.0, "broker_close", 16))
        await s.execute(up._UPSERT_SQL, _upsert_row(100.0, None, 23))
        await s.commit()
    [(ltp, payload)] = await world.sql("SELECT ltp, payload_json FROM daily_book")
    assert float(ltp) == 100.0 and "ltp_source" not in payload


@pytest.mark.asyncio
async def test_the_spot_close_reader_skips_exited_and_flagged_rows(world, monkeypatch):
    from backend.api import database
    from backend.api.routes import options
    monkeypatch.setattr(database, "async_session", world.factory)
    await world.sql("CREATE TABLE ohlcv_daily (symbol text, exchange text, date date, close real)")
    await world.book("X", session=THU, kind="holdings", ltp=101)
    await world.book("X", session=FRI, kind="holdings", ltp=55, qty=0)
    await world.book("X", session=date(2026, 12, 19), kind="holdings", ltp=77)
    await world.sql("UPDATE daily_book SET payload_json = :p WHERE ltp = 77",
                    p=json.dumps({"snapshot_extras": {"ltp_source": "broker_close"}}))
    assert await options._close_from_db("X") == 101.0
