"""Model Day P&L across position lifecycles (2026-12-16 audit).

Operator: "closed positions' P&L is same as Model P&L; Day P&L and Day Model
P&L are same and frozen ... many issues when positions are closed PARTIALLY,
or closed and REOPENED."

Contract under test (`positions.py:_enrich_model_day_pnl`):

    model_day_pnl = actual_day_pnl + sum_over_open_portions q x (M_portion - ltp)

* actual_day_pnl = baseline-diff SSOT (`pnl - prev_settlement_pnl`), which
  already holds every cash flow of today, so a partial/full close, an add-to,
  a reopen and a flip can never drop or double count the realised part.
* a future has no vol term -> model == actual (basis "linear").
* a flat F&O row -> its realised day P&L (basis "realised"), never None.
* `baseline_stale` -> None (never a guess).

Fixtures with `psp`/`pnl`/qty are shaped from a real prod /api/positions
payload (accounts masked) captured 2026-12-16, e.g. the flipped GOLD27FEBFUT.

Expected-vs-actual table (lifecycle -> model_day_pnl), M = stubbed model price:

  unchanged overnight   q x (M - pc)
  opened today          actual + q x (M_entry - ltp)
  partial close         actual + q_rem x (M - ltp)        (realised part kept)
  fully closed          actual                            (basis realised)
  close + reopen (same) actual + q_new x (M_entry - ltp)  (stale overnight base NOT used)
  flip                  actual + q_new x (M_entry - ltp)
  add-to                actual + q_carried x (M_pc - ltp) + q_added x (M_entry - ltp)
"""
from __future__ import annotations

import asyncio
from datetime import date, datetime
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pytest

from backend.api.routes import positions as pos
from backend.api.schemas import PositionRow

IST = ZoneInfo("Asia/Kolkata")
OPT = "GOLD26DEC130000PE"


def _row(**kw) -> PositionRow:
    base = dict(account="T#####1", tradingsymbol=OPT, exchange="MCX", product="NRML",
                quantity=0, average_price=0.0, pnl=0.0, last_price=0.0, prev_close=0.0,
                prev_settlement_pnl=None, underlying_ltp=125000.0)
    base.update(kw)
    return PositionRow(**base)


def _stub_leg(p, S_base, ltp_base, qty, is_mcx, ts, S_now, now):
    # Deterministic model: price = 1.10 x the calibration baseline price.
    return ltp_base * 1.10, 0.0


def _price(r, entry_map=None):
    p = {"strike": 130000.0, "opt_type": "PE", "expiry": date(2026, 12, 31),
         "kind": "opt", "root": "GOLD"}
    with patch.object(pos, "_model_price_option_leg", _stub_leg):
        return pos._model_price_one_option_candidate(
            r, p, "MCX", "GOLD27FEBFUT", {("MCX", "GOLD27FEBFUT"): 127300.0},
            datetime(2026, 12, 15, 15, 30, tzinfo=IST),
            datetime(2026, 12, 16, 22, 0, tzinfo=IST), entry_map,
        )


def _entry(side, fill):
    return {("T#####1", OPT, side): {"underlying_price": 124000.0, "fill_price": fill,
                                     "filled_at": "x"}}


class TestPortions:
    def test_unchanged_overnight_is_all_carried(self):
        r = _row(quantity=-100, overnight_quantity=-100, prev_settlement_pnl=-50.0)
        assert pos._model_option_portions(r) == (-100, 0)

    def test_opened_today_is_all_today(self):
        assert pos._model_option_portions(_row(quantity=-100, day_sell_quantity=100)) == (0, -100)

    def test_partial_close_carried_shrinks(self):
        r = _row(quantity=-300, overnight_quantity=-400, day_buy_quantity=100, prev_settlement_pnl=1.0)
        assert pos._model_option_portions(r) == (-300, 0)

    def test_close_then_reopen_same_side_is_today(self):
        r = _row(quantity=40, overnight_quantity=100, day_sell_quantity=100,
                 day_buy_quantity=40, prev_settlement_pnl=1.0)
        assert pos._model_option_portions(r) == (0, 40)

    def test_flip_is_all_today(self):
        r = _row(quantity=-100, overnight_quantity=100, day_sell_quantity=200, prev_settlement_pnl=1.0)
        assert pos._model_option_portions(r) == (0, -100)

    def test_add_to_splits_carried_and_added(self):
        r = _row(quantity=-150, overnight_quantity=-100, day_sell_quantity=50, prev_settlement_pnl=1.0)
        assert pos._model_option_portions(r) == (-100, -50)

    def test_stale_baseline_has_no_carried_portion(self):
        r = _row(quantity=-100, overnight_quantity=-100, prev_settlement_pnl=None)
        assert pos._model_option_portions(r) == (0, -100)

    def test_no_oq_no_day_trades_is_pure_carry(self):
        r = _row(quantity=-100, overnight_quantity=0, prev_settlement_pnl=1.0)
        assert pos._model_option_portions(r) == (-100, 0)


class TestOptionLifecycleModel:
    def test_unchanged_overnight(self):
        # psp -66250, pc 4483.5, ltp 6300, q -100  (live ZG GOLD26DEC130000PE shape)
        pnl = -66250.0 + -100 * (6300.0 - 4483.5)
        r = _row(quantity=-100, overnight_quantity=-100, last_price=6300.0,
                 prev_close=4483.5, prev_settlement_pnl=-66250.0, pnl=pnl)
        price, delta = _price(r)
        assert price == pytest.approx(4483.5 * 1.10)
        assert delta == pytest.approx(-100 * (4483.5 * 1.10 - 4483.5))  # q x (M - pc)

    def test_partial_close_keeps_realised_part(self):
        # live GOLD26DEC125000CE: oq -400, bought 100 back, q -300; actual day 706,850
        r = _row(tradingsymbol="GOLD26DEC125000CE", quantity=-300, overnight_quantity=-400,
                 day_buy_quantity=100, last_price=2300.0, prev_close=4158.5,
                 prev_settlement_pnl=199850.0, pnl=906700.0)
        p = {"strike": 125000.0, "opt_type": "CE", "expiry": date(2026, 12, 31),
             "kind": "opt", "root": "GOLD"}
        with patch.object(pos, "_model_price_option_leg", _stub_leg):
            price, delta = pos._model_price_one_option_candidate(
                r, p, "MCX", "GOLD27FEBFUT", {("MCX", "GOLD27FEBFUT"): 127300.0},
                datetime(2026, 12, 15, 15, 30, tzinfo=IST),
                datetime(2026, 12, 16, 22, 0, tzinfo=IST), None)
        actual = 906700.0 - 199850.0
        assert delta == pytest.approx(actual + -300 * (4158.5 * 1.10 - 2300.0))
        # The realised part (100 bought back) is inside `actual`: the old
        # formula (q x (M - pc)) was lower by exactly that realised amount.
        old = -300 * (4158.5 * 1.10 - 4158.5)
        assert delta - old == pytest.approx(actual - (-300 * (2300.0 - 4158.5)))

    def test_opened_today_uses_entry_fill(self):
        r = _row(quantity=-150, day_sell_quantity=150, last_price=2299.0, pnl=36980.0)
        price, delta = _price(r, _entry("SELL", 2500.0))
        assert delta == pytest.approx(36980.0 + -150 * (2500.0 * 1.10 - 2299.0))

    def test_close_then_reopen_never_uses_stale_overnight_baseline(self):
        r = _row(quantity=40, overnight_quantity=100, day_sell_quantity=100, day_buy_quantity=40,
                 last_price=120.0, prev_close=80.0, prev_settlement_pnl=500.0, pnl=900.0)
        _p, delta = _price(r, _entry("BUY", 110.0))
        assert delta == pytest.approx((900.0 - 500.0) + 40 * (110.0 * 1.10 - 120.0))
        # no entry fill for the reopen -> None, not an overnight-baseline guess
        assert _price(r, {})[1] is None

    def test_flip_prices_remainder_from_its_own_fill(self):
        r = _row(quantity=-100, overnight_quantity=100, day_sell_quantity=200,
                 last_price=6300.0, prev_close=4483.5, prev_settlement_pnl=-318300.0, pnl=-514800.0)
        _p, delta = _price(r, _entry("SELL", 6000.0))
        assert delta == pytest.approx((-514800.0 + 318300.0) + -100 * (6000.0 * 1.10 - 6300.0))

    def test_add_to_prices_each_portion_against_its_own_baseline(self):
        r = _row(quantity=-150, overnight_quantity=-100, day_sell_quantity=50,
                 last_price=100.0, prev_close=90.0, prev_settlement_pnl=10.0, pnl=-300.0)
        _p, delta = _price(r, _entry("SELL", 95.0))
        expected = (-300.0 - 10.0) + (-100) * (90.0 * 1.10 - 100.0) + (-50) * (95.0 * 1.10 - 100.0)
        assert delta == pytest.approx(expected)

    def test_baseline_stale_row_is_none(self):
        r = _row(quantity=-100, overnight_quantity=-100, last_price=6300.0, prev_close=4483.5,
                 prev_settlement_pnl=None, baseline_stale=True, pnl=-1.0)
        assert _price(r) == (None, None)

    def test_missing_underlying_is_none_not_actual(self):
        r = _row(quantity=-100, overnight_quantity=-100, last_price=6300.0, prev_close=4483.5,
                 prev_settlement_pnl=1.0, pnl=2.0, underlying_ltp=None)
        assert _price(r) == (None, None)


def _enrich(rows):
    now = datetime(2026, 12, 16, 22, 0, tzinfo=IST)
    with patch("backend.brokers.broker_apis.fetch_holidays", return_value=set()), \
         patch("backend.shared.helpers.date_time_utils.timestamp_indian", return_value=now):
        asyncio.run(pos._enrich_model_day_pnl(rows))


class TestFuturesAndFlatEndToEnd:
    def test_live_flipped_future_matches_actual_not_current_qty(self):
        # live ZJ GOLD27FEBFUT: oq +100, sold 200, q -100, psp -318300, pnl -514800
        r = _row(tradingsymbol="GOLD27FEBFUT", quantity=-100, overnight_quantity=100,
                 day_sell_quantity=200, last_price=124333.0, prev_close=127300.0,
                 prev_settlement_pnl=-318300.0, pnl=-514800.0)
        _enrich([r])
        assert r.model_day_pnl == pytest.approx(-196500.0)   # actual
        assert r.model_day_pnl < 0                           # old formula: +296,700
        assert r.model_day_pnl_basis == "linear"

    def test_live_partial_close_future(self):
        r = _row(tradingsymbol="GOLD27FEBFUT", quantity=-200, overnight_quantity=-100,
                 day_buy_quantity=200, day_sell_quantity=300, last_price=124333.0,
                 prev_close=127300.0, prev_settlement_pnl=-166600.0, pnl=170800.0)
        _enrich([r])
        assert r.model_day_pnl == pytest.approx(337400.0)    # old formula: 593,400

    def test_flat_option_is_realised_not_none(self):
        r = _row(quantity=0, overnight_quantity=-100, day_buy_quantity=100,
                 prev_settlement_pnl=-1000.0, pnl=4000.0)
        _enrich([r])
        assert r.model_day_pnl == pytest.approx(5000.0)
        assert r.model_day_pnl_basis == "realised"
        assert r.model_price is None

    def test_flat_opened_and_closed_today(self):
        r = _row(quantity=0, day_buy_quantity=50, day_sell_quantity=50, pnl=750.0)
        _enrich([r])
        assert r.model_day_pnl == pytest.approx(750.0)
        assert r.model_day_pnl_basis == "realised"

    def test_flat_baseline_stale_is_none(self):
        r = _row(quantity=0, overnight_quantity=-100, baseline_stale=True, pnl=4000.0)
        _enrich([r])
        assert r.model_day_pnl is None and r.model_day_pnl_basis is None

    def test_flat_equity_row_untouched(self):
        r = _row(tradingsymbol="RELIANCE", exchange="NSE", quantity=0, pnl=9.0)
        _enrich([r])
        assert r.model_day_pnl is None

    def test_expired_option_is_settled_actual(self):
        r = _row(tradingsymbol="GOLD26NOV125000CE", quantity=-100, overnight_quantity=-100,
                 last_price=10.0, prev_close=50.0, prev_settlement_pnl=100.0, pnl=4100.0)
        with patch("backend.api.algo.grammar._real_expiry_date_for_symbol",
                   return_value=date(2026, 11, 27)):
            _enrich([r])
        assert r.model_day_pnl == pytest.approx(4000.0)
        assert r.model_day_pnl_basis == "settled"

    def test_option_basis_is_model(self):
        r = _row(quantity=-100, overnight_quantity=-100, last_price=6300.0, prev_close=4483.5,
                 prev_settlement_pnl=-66250.0, pnl=-66250.0 + -100 * (6300.0 - 4483.5))
        with patch.object(pos, "_model_price_option_leg", _stub_leg), \
             patch.object(pos, "_model_resolve_option_s_base_map",
                          return_value={("MCX", "GOLD27FEBFUT"): 127300.0}), \
             patch.object(pos, "_model_prior_trading_day", return_value=date(2026, 12, 15)), \
             patch.object(pos, "_model_resolve_entry_map", return_value={}), \
             patch("backend.api.algo.derivatives.option_underlying_quote_key",
                   return_value="MCX:GOLD27FEBFUT"):
            _enrich([r])
        assert r.model_day_pnl_basis == "model"
        assert r.model_day_pnl is not None
