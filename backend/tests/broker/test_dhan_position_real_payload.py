"""Dhan positions normaliser against the REAL payload shape.

Fixtures are sanitised rows from daily_book.payload_json._raw (Dec 2026
audit): account id stripped. Keys Dhan really sends: carryForwardBuy/
SellQty, realizedProfit, unrealizedProfit, dayBuyValue, daySellValue
(absolute rupees, including MCX where qty is in lots).
"""
from backend.brokers.adapters.dhan import _normalise_positions


def _row(**kw):
    base = {
        "securityId": "570147", "productType": "MARGIN", "multiplier": 100,
        "exchangeSegment": "MCX_COMM", "tradingSymbol": "CRUDEOIL-16Jul2026-8500-PE",
        "buyAvg": 0.0, "sellAvg": 0.0, "buyQty": 0, "sellQty": 0, "netQty": 0,
        "dayBuyQty": 0, "daySellQty": 0, "dayBuyValue": 0.0, "daySellValue": 0.0,
        "realizedProfit": 0.0, "unrealizedProfit": 0.0, "costPrice": 621.4,
        "carryForwardBuyQty": 0, "carryForwardSellQty": 0,
        "carryForwardBuyValue": 0.0, "carryForwardSellValue": 0.0,
    }
    base.update(kw)
    return base


def _norm(p):
    return _normalise_positions({"status": "success", "data": [p]})["net"][0]


def test_mcx_closed_carried_long_partial_close_keeps_realised():
    # Carried 1 lot long, sold it today: flat row, realised -12480.
    r = _norm(_row(buyAvg=1536.1, buyQty=1, sellAvg=1411.3, sellQty=1,
                   daySellQty=1, daySellValue=141130.0,
                   realizedProfit=-12480.0, carryForwardBuyQty=1,
                   carryForwardBuyValue=153610.0))
    assert r["quantity"] == 0
    assert r["overnight_quantity"] == 100          # 1 lot x 100
    assert r["day_sell_quantity"] == 100
    assert r["day_sell_value"] == 141130.0         # absolute Rs, not scaled
    assert r["day_buy_value"] == 0.0
    assert r["realised"] == -12480.0


def test_mcx_opened_today_no_carry():
    r = _norm(_row(netQty=1, buyQty=1, buyAvg=725.0, dayBuyQty=1,
                   dayBuyValue=72500.0, unrealizedProfit=-220.5))
    assert r["overnight_quantity"] == 0            # real zero carry
    assert r["day_buy_quantity"] == 100
    assert r["day_buy_value"] == 72500.0
    assert r["unrealised"] == -220.5
    assert r["realised"] == 0.0


def test_mcx_carried_unchanged():
    r = _norm(_row(netQty=1, buyQty=1, buyAvg=1459.3, carryForwardBuyQty=1,
                   carryForwardBuyValue=145930.0, unrealizedProfit=799.2))
    assert r["quantity"] == 100 and r["overnight_quantity"] == 100
    assert r["day_buy_value"] == 0.0 and r["day_sell_value"] == 0.0


def test_carried_short_is_negative_overnight():
    r = _norm(_row(netQty=-2, carryForwardSellQty=2, sellQty=2))
    assert r["overnight_quantity"] == -200


def test_equity_values_absolute():
    r = _norm(_row(exchangeSegment="NSE_EQ", multiplier=1, netQty=2,
                   dayBuyQty=2, dayBuyValue=7212.0, productType="INTRADAY"))
    assert r["day_buy_value"] == 7212.0
    assert r["overnight_quantity"] == 0


def test_missing_keys_stay_none_never_zero():
    p = _row()
    for k in ("carryForwardBuyQty", "carryForwardSellQty", "dayBuyValue",
              "daySellValue", "realizedProfit", "unrealizedProfit"):
        p.pop(k)
    r = _norm(p)
    assert r["overnight_quantity"] is None
    assert r["day_buy_value"] is None and r["day_sell_value"] is None
    assert r["realised"] is None


def test_legacy_invented_keys_are_ignored():
    r = _norm(_row(carryForwardBuyQty=None, carryForwardSellQty=None,
                   **{"carryFwdQty": 5, "realisedProfit": 99.0,
                      "dayBuyAvg": 10.0}))
    assert r["overnight_quantity"] is None
    assert r["realised"] == 0.0
