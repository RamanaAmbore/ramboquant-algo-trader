"""Exhaustive lifecycle matrix for Day P&L, lifetime P&L and Model P&L
(2026-12-16 operator follow-up).

Matrix: overnight {long, short, none} x lifecycle {unchanged, partial close,
full close, close+reopen same side, flip, add-to, partial close then add,
multiple partial closes, close then reopen at a different price, several
fills intra-day} x instrument {option, future, equity}.

Ground truth is an independent FIFO ledger (`_Ledger`) — overnight lots are
retired first, then today's lots oldest-first — built ONLY from the fill list,
the settlement price and the overnight average cost. Every expected value in
this file is derived from it by hand-checkable arithmetic; none of the code
under test is used to produce an expectation.

Invariants asserted for every cell:
  I1  Day P&L (baseline-diff SSOT `pnl - prev_settlement_pnl`)
        == realised_today + unrealised_today_on_remainder          (FIFO truth)
  I2  the backend ledger formula (`decomposed_intraday_pnl`) == the same truth
  I3  a position with NO overnight qty: lifetime P&L == Day P&L
  I4  futures: model == Day P&L (no vol term); flat F&O: model == realised
  I5  option model == Day P&L + sum_lots qty x (model_lot - ltp), where the
      carried lots are priced from the prior settlement and today's lots from
      their own fill (never prev_close), model_lot = 1.10 x baseline price
  I6  equity rows carry no model value
  I7  a missing entry fill for today's lots is a marked gap (None), never a
      silent fall back to prev_close
"""
from __future__ import annotations

import itertools
from datetime import date, datetime
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pytest

from backend.api.algo.pnl_math import decomposed_intraday_pnl
from backend.api.routes import positions as pos
from backend.api.schemas import PositionRow

IST = ZoneInfo("Asia/Kolkata")
A0, PC, LTP = 100.0, 110.0, 120.0          # overnight avg cost, settlement, mark
OPT, FUT, EQ = "GOLD26DEC130000PE", "GOLD27FEBFUT", "RELIANCE"

# lifecycle name -> fills as (+qty = buy, -qty = sell, price), overnight 10 lots
LIFECYCLES = {
    "unchanged":              [],
    "partial_close":          [("S", 4, 125.0)],
    "full_close":             [("S", 10, 125.0)],
    "close_reopen_same":      [("S", 10, 125.0), ("B", 6, 118.0)],
    "flip":                   [("S", 15, 125.0)],
    "add_to":                 [("B", 5, 115.0)],
    "partial_close_then_add": [("S", 4, 125.0), ("B", 3, 117.0)],
    "multi_partial_close":    [("S", 3, 125.0), ("S", 2, 127.0)],
    "close_reopen_diff_px":   [("S", 10, 125.0), ("B", 6, 112.0), ("S", 6, 121.0), ("B", 2, 119.0)],
    "several_fills":          [("B", 2, 113.0), ("B", 3, 116.0), ("S", 4, 124.0)],
}
# "buy"/"sell" are from the OVERNIGHT position's perspective for a long book;
# for a short book every side is mirrored.


class _Ledger:
    """Independent FIFO truth. `side` +1 long book / -1 short book (mirrors the
    fills); `oq` = signed overnight qty (0 for a new position)."""

    @staticmethod
    def _consume(lots, rem, px):
        """Match one fill against opposite-side lots FIFO; return (realised_day, realised_life, leftover)."""
        rd = rl = 0.0
        while rem and lots and lots[0][0] * rem < 0:
            lot = lots[0]
            held = 1 if lot[0] > 0 else -1
            n = min(abs(rem), abs(lot[0]))
            rd += held * n * (px - lot[1])
            rl += held * n * (px - lot[2])
            lot[0] -= held * n
            rem += held * n
            if lot[0] == 0:
                lots.pop(0)
        return rd, rl, rem

    def __init__(self, oq, fills):
        self.oq, self.fills = oq, fills
        lots = []                                   # [signed_qty, day_ref, life_ref, origin]
        if oq:
            lots.append([oq, PC, A0, "c"])
        rd = rl = 0.0
        for sgn, q, px in fills:
            d, l, rem = self._consume(lots, sgn * q, px)
            rd += d
            rl += l
            if rem:
                lots.append([rem, px, px, "t"])
        self.lots = lots
        self.qty = sum(l[0] for l in lots)
        self.realised_day, self.realised_life = rd, rl
        self.unreal_day = sum(l[0] * (LTP - l[1]) for l in lots)
        self.unreal_life = sum(l[0] * (LTP - l[2]) for l in lots)
        self.day = rd + self.unreal_day
        self.life = rl + self.unreal_life
        self.psp = oq * (PC - A0) if oq else None
        self._totals(fills)

    def _totals(self, fills):
        self.bq = sum(q for s, q, _ in fills if s > 0)
        self.sq = sum(q for s, q, _ in fills if s < 0)
        self.bv = sum(q * p for s, q, p in fills if s > 0)
        self.sv = sum(q * p for s, q, p in fills if s < 0)

    def model_correction(self):
        c = 0.0
        for q, day_ref, _life, _o in self.lots:
            c += q * (1.10 * day_ref - LTP)
        return c


def _fills(name, book):
    """Translate lifecycle fills to signed fills for a long (+1) / short (-1) book."""
    return [((1 if s == "B" else -1) * book, q, px) for s, q, px in LIFECYCLES[name]]


def _row(sym, led, **kw):
    exch = "NSE" if sym == EQ else "MCX"
    d = dict(account="T#####1", tradingsymbol=sym, exchange=exch, product="NRML",
             quantity=led.qty, average_price=A0, last_price=LTP, prev_close=PC,
             pnl=led.life, realised=0.0, unrealised=led.life,
             prev_settlement_pnl=led.psp, overnight_quantity=led.oq,
             day_buy_quantity=led.bq, day_sell_quantity=led.sq,
             day_buy_value=led.bv, day_sell_value=led.sv,
             underlying_ltp=125000.0)
    d.update(kw)
    return PositionRow(**d)


def _stub_leg(p, S_base, ltp_base, qty, is_mcx, ts, S_now, now):
    return ltp_base * 1.10, 0.0


def _entry_map(led, sym):
    """Entry-baseline rows (newest first) for every fill — the real flatten path."""
    rows = []
    t0 = datetime(2026, 12, 16, 9, 30, tzinfo=IST)
    for i, (sgn, q, px) in enumerate(led.fills):
        rows.append({"side": "BUY" if sgn > 0 else "SELL", "quantity": q, "fill_price": px,
                     "underlying_price": 124000.0, "filled_at": t0.replace(minute=30 + i)})
    rows.sort(key=lambda r: r["filled_at"], reverse=True)
    return pos._model_flatten_entry_rows({("T#####1", sym, date(2026, 12, 16)): rows}) if rows else {}


def _model(r, entry_map):
    p = {"strike": 130000.0, "opt_type": "PE", "expiry": date(2026, 12, 31), "kind": "opt", "root": "GOLD"}
    # S_base / entry underlying are irrelevant under the stub (price = 1.10 x baseline price)
    em = {(k[0], k[1], k[2]): v for k, v in entry_map.items()}
    with patch.object(pos, "_model_price_option_leg", _stub_leg):
        return pos._model_price_one_option_candidate(
            r, p, "MCX", "GOLD27FEBFUT", {("MCX", "GOLD27FEBFUT"): 127300.0},
            datetime(2026, 12, 15, 15, 30, tzinfo=IST), datetime(2026, 12, 16, 22, 0, tzinfo=IST), em)


CELLS = list(itertools.product((10, -10, 0), LIFECYCLES))   # overnight signed qty x lifecycle
IDS = [f"oq{oq:+d}-{lc}" for oq, lc in CELLS]


def _led(oq, lc):
    book = 1 if oq >= 0 else -1                      # new positions use a long book
    return _Ledger(oq, _fills(lc, book))


def _cells(pred):
    """(params, ids) of the matrix cells for which pred(oq, lc, ledger) holds."""
    sel = [(oq, lc) for oq, lc in CELLS if pred(oq, lc, _led(oq, lc))]
    return sel, [f"oq{oq:+d}-{lc}" for oq, lc in sel]


NEW_CELLS = _cells(lambda oq, lc, led: oq == 0)
OPEN_CELLS = _cells(lambda oq, lc, led: led.qty != 0)
FLAT_CELLS = _cells(lambda oq, lc, led: led.qty == 0)
TODAY_LOT_CELLS = _cells(
    lambda oq, lc, led: led.qty != 0 and pos._model_option_portions(_row(OPT, led))[1] != 0
)


@pytest.mark.parametrize("oq,lc", CELLS, ids=IDS)
class TestDayAndLifetimeMatrix:
    def test_I1_baseline_diff_day_pnl_equals_fifo_truth(self, oq, lc):
        led = _led(oq, lc)
        r = _row(OPT, led)
        assert pos._model_actual_day_pnl(r) == pytest.approx(led.day, abs=1e-6)

    def test_I1b_day_equals_realised_plus_unrealised_remainder(self, oq, lc):
        led = _led(oq, lc)
        assert led.day == pytest.approx(led.realised_day + led.unreal_day, abs=1e-6)

    def test_I2_backend_ledger_formula_matches_truth(self, oq, lc):
        led = _led(oq, lc)
        got = decomposed_intraday_pnl(led.oq, LTP, PC, led.bq, led.bv, led.sv, led.sq)
        assert got == pytest.approx(led.day, abs=1e-6)

    def test_overnight_lifetime_minus_baseline_is_day(self, oq, lc):
        led = _led(oq, lc)
        base = led.psp or 0.0
        assert led.life - base == pytest.approx(led.day, abs=1e-6)


@pytest.mark.parametrize("oq,lc", NEW_CELLS[0], ids=NEW_CELLS[1])
class TestNewPositionLifetime:
    def test_I3_new_position_lifetime_equals_day(self, oq, lc):
        """I3 applies to positions with no overnight qty."""
        led = _led(oq, lc)
        assert led.life == pytest.approx(led.day, abs=1e-6)
        assert pos._model_actual_day_pnl(_row(OPT, led)) == pytest.approx(led.life, abs=1e-6)


@pytest.mark.parametrize("oq,lc", CELLS, ids=IDS)
class TestModelMatrix:
    def test_I4_future_model_equals_day(self, oq, lc):
        led = _led(oq, lc)
        r = _row(FUT, led)
        assert pos._model_price_futures_leg(r) == pytest.approx(led.day, abs=1e-6)

    def test_I6_equity_has_no_model(self, oq, lc):
        led = _led(oq, lc)
        r = _row(EQ, led)
        import asyncio
        with patch("backend.brokers.broker_apis.fetch_holidays", return_value=set()), \
             patch("backend.shared.helpers.date_time_utils.timestamp_indian",
                   return_value=datetime(2026, 12, 16, 22, 0, tzinfo=IST)):
            asyncio.run(pos._enrich_model_day_pnl([r]))
        assert r.model_day_pnl is None

@pytest.mark.parametrize("oq,lc", OPEN_CELLS[0], ids=OPEN_CELLS[1])
class TestOpenOptionModel:
    def test_I5_option_model_uses_correct_baseline_per_lot(self, oq, lc):
        led = _led(oq, lc)
        r = _row(OPT, led)
        price, got = _model(r, _entry_map(led, OPT))
        assert got is not None, "an open option with its entry fills must resolve"
        assert got == pytest.approx(led.day + led.model_correction(), abs=1e-4)


@pytest.mark.parametrize("oq,lc", FLAT_CELLS[0], ids=FLAT_CELLS[1])
class TestFlatOptionModel:
    def test_I5b_flat_option_model_is_realised(self, oq, lc):
        led = _led(oq, lc)
        r = _row(OPT, led)
        pos_rows = [r]
        import asyncio
        with patch("backend.brokers.broker_apis.fetch_holidays", return_value=set()), \
             patch("backend.shared.helpers.date_time_utils.timestamp_indian",
                   return_value=datetime(2026, 12, 16, 22, 0, tzinfo=IST)):
            asyncio.run(pos._enrich_model_day_pnl(pos_rows))
        assert r.model_day_pnl == pytest.approx(led.realised_day, abs=1e-6)
        assert r.model_day_pnl_basis == "realised"


@pytest.mark.parametrize("oq,lc", TODAY_LOT_CELLS[0], ids=TODAY_LOT_CELLS[1])
class TestMissingEntryFillGap:
    def test_I7_missing_entry_fill_for_today_lots_is_a_gap_not_prev_close(self, oq, lc):
        led = _led(oq, lc)
        price, got = _model(_row(OPT, led), {})
        assert (price, got) == (None, None)


class TestPortionsMatchFifo:
    @pytest.mark.parametrize("oq,lc", [c for c in CELLS if c[0] != 0], ids=[i for c, i in zip(CELLS, IDS) if c[0] != 0])
    def test_carried_and_today_quantities_equal_fifo_lots(self, oq, lc):
        led = _led(oq, lc)
        r = _row(OPT, led)
        carried, today = pos._model_option_portions(r)
        fifo_c = sum(l[0] for l in led.lots if l[3] == "c")
        fifo_t = sum(l[0] for l in led.lots if l[3] == "t")
        assert (carried, today) == (fifo_c, fifo_t)


class TestEntryAveraging:
    def test_several_fills_use_newest_lots_weighted_average(self):
        # oq 0: buy 2@113, buy 3@116, sell 4  -> FIFO leaves 1 lot of the 116 fill
        led = _led(0, "several_fills")
        assert led.qty == 1 and led.lots == [[1, 116.0, 116.0, "t"]]
        price, got = _model(_row(OPT, led), _entry_map(led, OPT))
        assert got == pytest.approx(led.day + 1 * (1.10 * 116.0 - LTP), abs=1e-6)

    def test_two_open_fills_average_by_quantity(self):
        led = _Ledger(0, [(1, 2, 100.0), (1, 6, 130.0)])
        _p, got = _model(_row(OPT, led), _entry_map(led, OPT))
        avg = (2 * 100.0 + 6 * 130.0) / 8
        assert got == pytest.approx(led.day + 8 * (1.10 * avg - LTP), abs=1e-6)


class TestMultiProductAndAccounts:
    def test_same_symbol_two_products_rows_are_independent_and_sum(self):
        nrml = _led(10, "unchanged")                       # carried NRML lots
        mis = _Ledger(0, [(1, 4, 119.0)])                  # MIS opened today
        r1 = _row(OPT, nrml)
        r2 = _row(OPT, mis, product="MIS")
        _p1, m1 = _model(r1, {})
        _p2, m2 = _model(r2, _entry_map(mis, OPT))
        assert m1 == pytest.approx(nrml.day + 10 * (1.10 * PC - LTP), abs=1e-6)
        assert m2 == pytest.approx(mis.day + 4 * (1.10 * 119.0 - LTP), abs=1e-6)
        assert (m1 + m2) == pytest.approx(
            nrml.day + mis.day + nrml.model_correction() + mis.model_correction(), abs=1e-6)

    def test_other_account_fills_do_not_leak(self):
        led = _Ledger(0, [(1, 4, 119.0)])
        em = _entry_map(led, OPT)
        r = _row(OPT, led, account="T#####2")
        assert _model(r, em) == (None, None)             # entry rows belong to account 1
