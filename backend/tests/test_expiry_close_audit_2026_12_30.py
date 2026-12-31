"""Exp Close audit 2026-12-30: contract size, expired legs, the netting of one
partly-offset long put."""
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch

import pandas as pd
import pytest

from backend.api.algo import chase as _chase  # noqa: F401  (import order)
from backend.api.algo import expiry, expiry_close_plan as cp, expiry_close_preview as pv
from backend.api.algo.expiry import ExpiryEngine, FuturePosition, OptionPosition
from backend.tests.test_expiry_close_preview_2026_12_28 import FAR, _fut, _opt, _preview, _legs


def test_lot_size_comes_from_the_position_frame_not_the_mcx_instrument_record():
    frame = pd.DataFrame([{"tradingsymbol": "GOLD27MAR60000CE", "lot_size": 100}])
    engine = SimpleNamespace(
        _position_frames=[frame, pd.DataFrame()],
        _instruments_cache={"MCX": [{"tradingsymbol": "GOLD27MAR60000CE", "lot_size": 1},
                                    {"tradingsymbol": "GOLD27APRFUT", "lot_size": 1}]})
    lot_of = cp._lot_lookup(engine)
    assert lot_of("GOLD27MAR60000CE") == 100
    assert cp._lots(-300, lot_of("GOLD27MAR60000CE")) == -3
    assert lot_of("GOLD27APRFUT") == 1          # no frame row: instrument record


@pytest.mark.asyncio
async def test_expired_contract_is_not_listed():
    old = date(2020, 3, 30)
    assert _legs(await _preview([_opt(24000, "CE", 50, exp=old),
                                 _opt(24000, "CE", -50, exp=old)]), "NFO") == {}


@pytest.mark.asyncio
async def test_an_account_whose_book_was_not_read_is_named_and_not_listed():
    frame = pd.DataFrame()
    frame.attrs.update(account="ZG0790", stale=True)
    plan = await _preview([_opt(24000, "CE", 50)], frames=[frame])
    ex = next(e for e in plan["exchanges"] if e["exchange"] == "NFO")
    assert ex["legs"] == [] and ex["status"] == "degraded" and "not listed" in ex["note"]


@pytest.mark.parametrize("hour,closed", [(5, False), (23, True)])
def test_todays_expiry_counts_as_expired_only_after_the_close(hour, closed):
    now = datetime(2027, 3, 30, hour, 0, tzinfo=timezone.utc)   # 10:30 IST / 04:30 IST next day
    assert pv._has_closed(date(2027, 3, 30), "NFO", now) is closed
    assert pv._has_closed(date(2027, 3, 31), "NFO", now) is False


def _leg(sym, typ, qty, money):
    return OptionPosition(account="ZG0000", tradingsymbol=sym, exchange="MCX", instrument_type=typ,
                          underlying="GOLDM", strike=1000.0, expiry=date(2027, 3, 30), quantity=qty,
                          product="NRML", underlying_ltp=900.0, moneyness=money)


@pytest.mark.parametrize("long_pe,residual", [(-150, -110), (40, 20)])
def test_short_put_takes_what_the_future_has_left_after_the_deeper_put(monkeypatch, long_pe, residual):
    """A deep put and another put against a short future; an uncertain call is
    left alone."""
    deep = _leg("DEEP", "PE", -20, "ITM")
    deep.strike = 1100.0
    other = _leg("OTHER", "PE", long_pe, "ITM")
    call = _leg("CALL", "CE", -70, "NTM")
    fut = FuturePosition(account="ZG0000", tradingsymbol="FUT", underlying="GOLDM",
                         quantity=-60, product="NRML")
    for p in (deep, other, call):
        p.residual_qty = p.quantity
    ExpiryEngine()._net_commodity_group([deep, other, call], [fut])
    assert (deep.residual_qty, other.residual_qty, call.residual_qty) == (0, residual, -70)


@pytest.mark.asyncio
async def test_preview_prices_each_expiry_as_its_own_day(monkeypatch):
    seen = []
    days = [date(2027, 3, 30), date(2027, 4, 29)]

    def _ltps(self, legs):
        seen.append((self._scan_day, {p.expiry for p in legs}))
        return {"NIFTY": 25000.0}

    def _held(self):
        self._position_frames, self._dropped_legs = [], []
        return [_opt(24000, "CE", 50, exp=d) for d in days]

    async def _no_instruments():
        return []

    monkeypatch.setattr(ExpiryEngine, "_fetch_option_positions", _held)
    monkeypatch.setattr(ExpiryEngine, "_fetch_future_positions", lambda self: [])
    monkeypatch.setattr(ExpiryEngine, "_fetch_underlying_ltps", _ltps)
    monkeypatch.setattr("backend.api.algo.derivatives._load_instruments_items", _no_instruments)

    async def _rows(now):
        return []

    await pv.build_preview("NIFTY", fetch_rows=_rows)
    assert seen == [(d, {d}) for d in days]


# ---- #177: a future whose contract has closed is not listed -----------------

FUT = "CRUDEOIL27MARFUT"


async def _at(now, close, options=(), futures=(), **kw):
    """The preview at instant `now`, with `close` as the resolved session close."""
    class _Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now
    with patch.object(pv, "datetime", _Clock), \
            patch.object(expiry, "_resolve_exchange_close_utc", lambda e, d: close):
        return await _preview(list(options), list(futures), "CRUDEOIL", **kw)


@pytest.mark.asyncio
@pytest.mark.parametrize("close_hour", [17, 18])
@pytest.mark.parametrize("minutes,listed", [(-1, True), (0, False), (1, False)])
async def test_todays_future_is_listed_until_the_resolved_close(close_hour, minutes, listed):
    close = datetime(2027, 3, 30, close_hour, 25, tzinfo=timezone.utc)
    plan = await _at(close + timedelta(minutes=minutes), close,
                     futures=[_fut(-100, sym=FUT)], fut_expiry={FUT: FAR})
    assert (FUT in _legs(plan, "MCX")) is listed


@pytest.mark.asyncio
@pytest.mark.parametrize("dates", [(), ("2027-03-29",)])
async def test_a_past_future_is_not_listed_with_or_without_a_selection(dates):
    now = datetime(2027, 3, 30, 5, 0, tzinfo=timezone.utc)
    plan = await _at(now, now, futures=[_fut(-100, sym=FUT)], dates=dates,
                     fut_expiry={FUT: "2027-03-29"})
    assert _legs(plan, "MCX") == {}


@pytest.mark.asyncio
@pytest.mark.parametrize("dates", [(), ("2027-03-30",)])
async def test_a_future_with_unknown_expiry_stays_listed(dates):
    now = datetime(2027, 3, 30, 5, 0, tzinfo=timezone.utc)
    plan = await _at(now, now - timedelta(hours=1), futures=[_fut(-100, sym=FUT)], dates=dates)
    assert FUT in _legs(plan, "MCX")


@pytest.mark.asyncio
async def test_an_expired_future_leaves_a_later_netted_pair_unchanged():
    now = datetime(2027, 3, 30, 5, 0, tzinfo=timezone.utc)
    later = _opt(5500, "CE", 100, "CRUDEOIL", exp=date(2027, 4, 15))
    days = {FUT: date(2027, 3, 19), "CRUDEOIL27APRFUT": date(2027, 4, 19)}
    # The old future sits in another account: the shared fixture pairs any future.
    futs = [_fut(-100, sym=FUT, acct="ZJ6294"), _fut(-100, sym="CRUDEOIL27APRFUT")]
    plan = await _at(now, now, [later], futs, fut_expiry=days)
    legs = _legs(plan, "MCX")
    assert set(legs) == {later.tradingsymbol, "CRUDEOIL27APRFUT"}
    opt, fut = legs[later.tradingsymbol], legs["CRUDEOIL27APRFUT"]
    assert opt["residual_qty"] == 0 and opt["pair_id"] and opt["pair_id"] == fut["pair_id"]
