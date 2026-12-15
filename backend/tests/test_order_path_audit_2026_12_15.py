"""Order-path audit fixes (2026-12-15): server-side instrument validation,
expect_lot_size, LOT_SIZE_UNKNOWN, request logging, option quote keys."""
from __future__ import annotations

import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from litestar.exceptions import HTTPException

from backend.api.routes import orders_place


def _data(**kw):
    base = dict(side="BUY", lot_size_hint=None, expect_lot_size=None)
    base.update(kw)
    return SimpleNamespace(**base)


def _patch_kite(lot, status):
    return (
        patch("backend.brokers.adapters.kite.get_lot_size", AsyncMock(return_value=lot)),
        patch("backend.brokers.adapters.kite.instrument_listing_status",
              AsyncMock(return_value=status)),
    )


async def _run(data, exch, sym, qty, lot, status):
    p1, p2 = _patch_kite(lot, status)
    with p1, p2:
        return await orders_place._resolve_fno_qty(data, exch, sym, qty)


@pytest.mark.asyncio
async def test_unlisted_instrument_400_even_with_hint():
    with pytest.raises(HTTPException) as ei:
        await _run(_data(lot_size_hint=50), "NFO", "FAKE26DECFUT", 1, 0, "unlisted")
    assert ei.value.status_code == 400
    assert "unknown instrument NFO:FAKE26DECFUT" in ei.value.detail


@pytest.mark.asyncio
async def test_hint_used_when_index_not_loaded(caplog):
    with caplog.at_level(logging.WARNING):
        contracts, lot = await _run(_data(lot_size_hint=75), "NFO", "NIFTY26DECFUT", 2, 0, "unknown")
    assert (contracts, lot) == (150, 75)


@pytest.mark.asyncio
async def test_bad_hint_rejected_503():
    with pytest.raises(HTTPException) as ei:
        await _run(_data(lot_size_hint=-5), "NFO", "NIFTY26DECFUT", 1, 0, "unknown")
    assert ei.value.status_code == 503


@pytest.mark.asyncio
async def test_resolved_lot_beats_hint():
    assert await _run(_data(lot_size_hint=999), "NFO", "NIFTY26DECFUT", 2, 75, "listed") == (150, 75)


@pytest.mark.asyncio
async def test_expect_lot_size_mismatch_400():
    with pytest.raises(HTTPException) as ei:
        await _run(_data(expect_lot_size=50), "NFO", "NIFTY26DECFUT", 1, 75, "listed")
    assert ei.value.status_code == 400
    assert "50" in ei.value.detail and "75" in ei.value.detail


@pytest.mark.asyncio
async def test_expect_lot_size_match_ok():
    assert await _run(_data(expect_lot_size=75), "NFO", "NIFTY26DECFUT", 1, 75, "listed") == (75, 75)


@pytest.mark.asyncio
async def test_equity_untouched():
    assert await orders_place._resolve_fno_qty(_data(), "NSE", "RELIANCE", 10) == (10, 1)


# ── preflight LOT_SIZE_UNKNOWN ──────────────────────────────────────────
@pytest.mark.asyncio
async def test_preflight_emits_lot_size_unknown_hard_stop():
    from backend.api.algo.actions_preflight import _preflight_validate_lots
    with patch("backend.brokers.adapters.kite.get_lot_size", AsyncMock(return_value=0)):
        blockers, hard = await _preflight_validate_lots("NFO", "FAKE26DECFUT", 75, False)
    assert hard and [b["code"] for b in blockers] == ["LOT_SIZE_UNKNOWN"]
    with patch("backend.brokers.adapters.kite.get_lot_size", AsyncMock(return_value=0)):
        blockers, hard = await _preflight_validate_lots("MCX", "CRUDEOIL26DECFUT", 100, False)
    assert hard


@pytest.mark.asyncio
async def test_preflight_lot1_commodity_allowlist_not_blocked():
    from backend.api.algo.actions_preflight import _preflight_validate_lots
    with patch("backend.brokers.adapters.kite.get_lot_size", AsyncMock(return_value=0)):
        for sym in ("GOLDPETAL26DECFUT", "SILVERMIC26DECFUT"):
            blockers, hard = await _preflight_validate_lots("MCX", sym, 1, False)
            assert not blockers and not hard


@pytest.mark.asyncio
async def test_preflight_known_lot_unchanged():
    from backend.api.algo.actions_preflight import _preflight_validate_lots
    with patch("backend.brokers.adapters.kite.get_lot_size", AsyncMock(return_value=75)):
        blockers, hard = await _preflight_validate_lots("NFO", "NIFTY26DECFUT", 76, False)
    assert [b["code"] for b in blockers] == ["LOT_MULTIPLE"]


# ── request logging masks the account ───────────────────────────────────
def test_log_order_request_masks_account(caplog):
    from backend.api.routes import orders_helpers as oh
    from backend.shared.helpers.utils import mask_account
    req = SimpleNamespace(scope={"state": {"request_id": "rid-1"}})
    with patch.object(oh.logger, "info") as info:
        oh.log_order_request("ticket", req, account="ZG0790", symbol="NIFTY26DECFUT",
                             exchange="NFO", side="BUY", qty=1, order_type="LIMIT",
                             product="NRML", price=1.5, expect_lot_size=75,
                             display_symbol="NIFTY")
    args = info.call_args[0]
    rendered = args[0] % args[1:]
    assert "ZG0790" not in rendered
    assert mask_account("ZG0790") in rendered
    assert "rid-1" in rendered and "expect_lot=75" in rendered and "display=NIFTY" in rendered


def test_log_order_request_never_raises():
    from backend.api.routes import orders_helpers as oh
    oh.log_order_request("x", None, account=None, symbol=None, exchange=None,
                         side=None, qty=None)


# ── option_quote_key ─────────────────────────────────────────────────────
def test_option_quote_key_explicit_exchange_wins():
    from backend.api.algo.derivatives import option_quote_key
    assert option_quote_key("MCXBULLDEX26DEC18000CE", "MCX") == "MCX:MCXBULLDEX26DEC18000CE"
    assert option_quote_key("SENSEX26DEC85000CE", "BFO") == "BFO:SENSEX26DEC85000CE"
    assert option_quote_key("USDINR26DEC85CE", "CDS") == "CDS:USDINR26DEC85CE"
    assert option_quote_key("NIFTY26DEC25000CE", "NFO") == "NFO:NIFTY26DEC25000CE"


def test_option_quote_key_registry_lookup_and_legacy_fallback():
    from backend.api.algo import derivatives as d
    from backend.api.routes.instruments import Instrument, InstrumentsResponse
    items = [
        Instrument(s="MCXBULLDEX26DEC18000CE", e="MCX", t="CE", ls=1, ts=0.05),
        Instrument(s="SENSEX26DEC85000CE", e="BFO", t="CE", ls=20, ts=0.05),
        Instrument(s="USDINR26DEC85CE", e="CDS", t="CE", ls=1000, ts=0.0025),
    ]
    resp = InstrumentsResponse(cycle_date="2026-12-15", count=3, items=items)
    with patch("backend.api.cache.peek_stale", return_value=resp):
        assert d.option_quote_key("MCXBULLDEX26DEC18000CE") == "MCX:MCXBULLDEX26DEC18000CE"
        assert d.option_quote_key("SENSEX26DEC85000CE") == "BFO:SENSEX26DEC85000CE"
        assert d.option_quote_key("USDINR26DEC85CE") == "CDS:USDINR26DEC85CE"
        # unlisted → legacy heuristic, unchanged
        assert d.option_quote_key("NIFTY26DEC25000CE") == "NFO:NIFTY26DEC25000CE"
        assert d.option_quote_key("GOLD26DEC125000PE") == "MCX:GOLD26DEC125000PE"
    with patch("backend.api.cache.peek_stale", return_value=None):
        assert d.option_quote_key("NIFTY26DEC25000CE") == "NFO:NIFTY26DEC25000CE"
        assert d.option_quote_key("GOLD26DEC125000PE") == "MCX:GOLD26DEC125000PE"
        assert d.option_quote_key("") is None


def test_chain_exchanges_derived_from_registry():
    from backend.api.routes.instruments import CHAIN_EXCHANGES
    # NFO+MCX only (BFO/CDS deferred for memory, see instruments.py comment).
    assert set(CHAIN_EXCHANGES) == {"NFO", "MCX"}
    assert "NCO" not in CHAIN_EXCHANGES and "BCD" not in CHAIN_EXCHANGES


@pytest.mark.asyncio
async def test_listing_status_classification():
    from backend.brokers.adapters import kite
    with patch.object(kite, "ensure_lot_index", AsyncMock(return_value=True)), \
         patch.object(kite, "_KNOWN_INSTRUMENTS", {("NFO", "A")}), \
         patch.object(kite, "_KNOWN_EXCHANGES", {"NFO"}):
        assert await kite.instrument_listing_status("NFO", "A") == "listed"
        assert await kite.instrument_listing_status("NFO", "B") == "unlisted"
        assert await kite.instrument_listing_status("BFO", "B") == "unknown"
    with patch.object(kite, "ensure_lot_index", AsyncMock(return_value=False)), \
         patch.object(kite, "_KNOWN_INSTRUMENTS", set()), \
         patch.object(kite, "_KNOWN_EXCHANGES", set()):
        assert await kite.instrument_listing_status("NFO", "B") == "unknown"
