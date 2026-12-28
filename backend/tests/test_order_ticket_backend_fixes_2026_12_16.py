"""2026-12-16 order-ticket backend fixes: quote failure signalling + cache,
single-quote ticker subscription, preflight margin classification, CDS/BCD
09:00-17:00 order-hours group, and live-AMO-closed 409."""
from __future__ import annotations

from datetime import datetime
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from zoneinfo import ZoneInfo

import pytest

IST = ZoneInfo("Asia/Kolkata")


def _good_broker(ltp=100.0):
    b = MagicMock()
    b.quote = MagicMock(side_effect=lambda keys: {
        k: {"last_price": ltp, "volume": 5, "depth": {"buy": [{"price": 99, "quantity": 1, "orders": 1}],
                                                       "sell": [{"price": 101, "quantity": 1, "orders": 1}]}}
        for k in keys})
    return b


# ── 3A: failure must not look like data ─────────────────────────────────
def test_fetch_ltp_success_has_no_error():
    from backend.api.routes.quote import _fetch_ltp
    with patch("backend.brokers.registry.get_market_data_broker", return_value=_good_broker()):
        r = _fetch_ltp("NFO", "X", "NFO", "X")
    assert r.error is None and r.stale is False and r.ltp == 100.0


def test_fetch_ltp_total_failure_is_flagged_stale():
    from backend.api.routes.quote import _fetch_ltp
    b = MagicMock()
    b.quote.side_effect = RuntimeError("boom")
    b.ltp.side_effect = RuntimeError("boom2")
    with patch("backend.brokers.registry.get_market_data_broker", return_value=b):
        r = _fetch_ltp("NFO", "X", "NFO", "X")
    assert r.ltp == 0.0 and r.stale is True and r.error == "quote_unavailable"


def test_fetch_ltp_depth_failure_ltp_ok_flags_depth_unavailable():
    from backend.api.routes.quote import _fetch_ltp
    b = MagicMock()
    b.quote.side_effect = RuntimeError("depth down")
    b.ltp.return_value = {"NFO:X": {"last_price": 55.0}}
    with patch("backend.brokers.registry.get_market_data_broker", return_value=b):
        r = _fetch_ltp("NFO", "X", "NFO", "X")
    assert r.ltp == 55.0 and r.stale is True and r.error == "depth_unavailable"


def test_fetch_ltp_empty_quote_is_no_quote():
    from backend.api.routes.quote import _fetch_ltp
    b = MagicMock()
    b.quote.return_value = {}
    with patch("backend.brokers.registry.get_market_data_broker", return_value=b):
        r = _fetch_ltp("NFO", "X", "NFO", "X")
    assert r.error == "no_quote" and r.stale is True


@pytest.mark.asyncio
async def test_cached_quote_coalesces_and_never_caches_failure():
    from backend.api import cache
    from backend.api.routes.quote import _fetch_ltp_cached
    cache.invalidate("quote_single:NFO:COALESCE1")
    cache.invalidate("quote_single:NFO:FAILONE")
    good = _good_broker(123.0)
    with patch("backend.brokers.registry.get_market_data_broker", return_value=good):
        a = await _fetch_ltp_cached("NFO", "COALESCE1", "NFO", "COALESCE1")
        b = await _fetch_ltp_cached("NFO", "COALESCE1", "NFO", "DISPLAY")
    assert good.quote.call_count == 1
    assert a.ltp == b.ltp == 123.0 and b.tradingsymbol == "DISPLAY"

    bad = MagicMock()
    bad.quote.side_effect = RuntimeError("x")
    bad.ltp.side_effect = RuntimeError("y")
    with patch("backend.brokers.registry.get_market_data_broker", return_value=bad):
        r1 = await _fetch_ltp_cached("NFO", "FAILONE", "NFO", "FAILONE")
    assert r1.stale is True
    # failure not cached: next call reaches the (now healthy) broker
    with patch("backend.brokers.registry.get_market_data_broker", return_value=_good_broker(7.0)):
        r2 = await _fetch_ltp_cached("NFO", "FAILONE", "NFO", "FAILONE")
    assert r2.error is None and r2.ltp == 7.0


# ── 3E: single-quote ticker subscription ────────────────────────────────
def test_single_quote_subscribes_once_with_sym_and_prefers_mcx_over_nco():
    from backend.api.routes import quote as q
    q._SINGLE_QUOTE_SUBSCRIBED.clear()
    tick = MagicMock()
    tmap = {("GOLD27FEBFUT", "MCX"): 111, ("GOLD27FEBFUT", "NSE"): 5}
    with patch.object(q, "_get_today_token_map", return_value=tmap), \
         patch("backend.brokers.registry.get_sparkline_broker", return_value=MagicMock()), \
         patch("backend.brokers.kite_ticker.get_ticker", return_value=tick):
        q._subscribe_single_to_ticker("NCO", "GOLD27FEBFUT")
        q._subscribe_single_to_ticker("NCO", "GOLD27FEBFUT")  # idempotent
    tick.subscribe_with_sym.assert_called_once_with([(111, "GOLD27FEBFUT")])
    tick.subscribe.assert_not_called()


def test_single_quote_subscribe_failure_not_remembered():
    from backend.api.routes import quote as q
    q._SINGLE_QUOTE_SUBSCRIBED.clear()
    with patch.object(q, "_get_today_token_map", side_effect=RuntimeError("cold")), \
         patch("backend.brokers.registry.get_sparkline_broker", return_value=MagicMock()):
        q._subscribe_single_to_ticker("MCX", "ZZ")
    assert ("MCX", "ZZ") not in q._SINGLE_QUOTE_SUBSCRIBED


# ── 1E / 1C: preflight margin classification ───────────────────────────
@pytest.mark.asyncio
async def test_untyped_exception_text_never_confirms_shortfall():
    from backend.api.algo.actions_preflight import _preflight_check_margin
    blockers, diag = await _preflight_check_margin(
        RuntimeError("get_order_margin_details: balance fund margin"),
        ({"enabled": True, "net": 1.0, "_wallet": "equity"}, None),
        "equity", "ZG0790", "NIFTY", 50, None,
    )
    assert blockers == []
    assert diag.get("margin_check_inconclusive")
    assert diag.get("margin_wallet") == "equity"


@pytest.mark.asyncio
async def test_typed_input_error_with_margin_text_still_blocks():
    from backend.api.algo.actions_preflight import _preflight_check_margin
    from backend.brokers.errors import BrokerInputError
    blockers, diag = await _preflight_check_margin(
        BrokerInputError("Insufficient margin"),
        ({"enabled": True, "net": 1.0}, None),
        "equity", "ZG0790", "NIFTY", 50, None,
    )
    assert [b["code"] for b in blockers] == ["MARGIN_SHORTFALL"]


# ── 2D: CDS/BCD currency hours ──────────────────────────────────────────
def test_registry_hours_group():
    from backend.shared import exchanges as ex
    assert ex.CURRENCY_HOURS_EXCHANGES == ("CDS", "BCD")
    assert ex.hours_group_for_exchange("cds") == "currency"
    assert ex.hours_group_for_exchange("NFO") == "derivatives"  # #140
    assert ex.hours_group_for_exchange("NSE") == "equity"
    assert ex.hours_group_for_exchange("NCO") == "commodity"
    # margin-wallet / segment mapping untouched
    assert ex.segment_for_exchange("CDS") == "equity"
    from backend.api.algo.actions_preflight import _preflight_margin_segment
    assert _preflight_margin_segment("CDS") == "equity"
    import json, pathlib
    j = json.loads(pathlib.Path("frontend/src/lib/generated/exchanges.json").read_text())
    assert j["currency_hours_exchanges"] == ["CDS", "BCD"]


def test_symbol_exchange_open_uses_cds_flag_only_for_currency():
    from backend.api.algo.agent_engine import _symbol_exchange_open
    ctx = {"nse_open": False, "mcx_open": True, "cds_open": True}
    assert _symbol_exchange_open("CDS", ctx) is True
    assert _symbol_exchange_open("BCD", ctx) is True
    assert _symbol_exchange_open("NFO", ctx) is False
    # old-style ctx without cds_open keeps equity behaviour
    assert _symbol_exchange_open("CDS", {"nse_open": True, "mcx_open": False}) is True
    assert _symbol_exchange_open("CDS", {"nse_open": False, "mcx_open": True}) is False


def test_build_context_cds_open_at_1600_while_equity_closed():
    from backend.api.algo import agent_engine as ae
    now = datetime(2026, 12, 16, 16, 0, tzinfo=IST)  # Wednesday
    with patch("backend.brokers.broker_apis.fetch_holidays", return_value=set()), \
         patch("backend.brokers.broker_apis.fetch_special_sessions", return_value=[]):
        ctx = ae._build_context(now)
        late = ae._build_context(datetime(2026, 12, 16, 17, 30, tzinfo=IST))
        early = ae._build_context(datetime(2026, 12, 16, 9, 5, tzinfo=IST))
        sat = ae._build_context(datetime(2026, 12, 19, 12, 0, tzinfo=IST))
    assert ctx["nse_open"] is False and ctx["cds_open"] is True
    assert late["cds_open"] is False
    assert early["cds_open"] is True and early["nse_open"] is False
    assert sat["cds_open"] is False


@pytest.mark.asyncio
async def test_market_status_exposes_cds_open():
    from backend.api.routes import market as m
    now = datetime(2026, 12, 16, 16, 0, tzinfo=IST)
    with patch.object(m, "timestamp_indian", return_value=now), \
         patch("backend.brokers.broker_apis.fetch_holidays", return_value=set()), \
         patch("backend.brokers.broker_apis.fetch_special_sessions", return_value=[]):
        r = await m._compute_market_status()
    assert r.nse_open is False and r.cds_open is True


# ── 2A: live AMO outside hours is a 409, never queued ───────────────────
@pytest.mark.asyncio
async def test_live_amo_ticket_outside_hours_returns_409():
    from litestar.exceptions import HTTPException
    from backend.api.routes import orders_place as op
    data = SimpleNamespace(exchange="NFO", variety="amo", price=1.0, trigger_price=0.0)
    with patch("backend.api.algo.agent_engine._symbol_exchange_open", return_value=False), \
         patch("backend.api.algo.agent_engine._prewarm_special_sessions_for_exchange"
               , new=MagicMock(side_effect=lambda e: _noop())), \
         patch("backend.api.algo.agent_engine._build_now_ctx", return_value={}):
        with pytest.raises(HTTPException) as ei:
            await op._ticket_gate_market_hours_and_align_price(data, "NIFTY26DECFUT")
    assert ei.value.status_code == 409
    assert "is closed" in ei.value.detail


async def _noop():
    return None


import pytest as _pytest_mb


@_pytest_mb.fixture(autouse=True)
def _margin_gate_enforced(monkeypatch):
    """These tests assert the HARD margin gate; the default (2026-12-16) is advisory-only,
    so opt in via preflight.margin_blocks_placement (default behaviour: test_preflight_margin_never_blocks_2026_12_16.py)."""
    from backend.shared.helpers import settings as _s
    _orig = _s.get_bool
    monkeypatch.setattr(_s, "get_bool", lambda k, d=False: True if k == "preflight.margin_blocks_placement" else _orig(k, d))
