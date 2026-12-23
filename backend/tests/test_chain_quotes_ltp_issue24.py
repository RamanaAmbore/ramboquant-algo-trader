"""
Issue #24 item 6 - chain, market closed: show the LAST LTP instead of bid/ask.

The chain-quotes rows now carry `ce_ltp` / `pe_ltp` (last traded price per
side) next to bid/ask, on both the live path and the closed-hours snapshot
fallback, so the frontend can render the last LTP when the chain's exchange is
closed (a closed book's depth is stale). Also pins that the LTP survives when
the quote has NO usable depth and a stale last_trade_time (bid/ask None, but
the last price is still the honest "last LTP").
"""
from __future__ import annotations

from unittest.mock import patch

import pytest

from backend.api.routes.options import (
    _chain_quotes_build_book,
    _chain_quotes_snapshot_fallback,
)
from backend.api.routes.options_chain_helpers import _chain_quotes_build_rows

SYM_BY_STRIKE = {
    24000.0: {
        "CE": {"sym": "NIFTY24AUG24000CE", "ls": 25, "e": "NFO"},
        "PE": {"sym": "NIFTY24AUG24000PE", "ls": 25, "e": "NFO"},
    },
}


def test_live_book_carries_last_price_as_ltp():
    key_meta = {"NFO:NIFTY24AUG24000CE": (24000.0, "CE"), "NFO:NIFTY24AUG24000PE": (24000.0, "PE")}
    quote = {
        "NFO:NIFTY24AUG24000CE": {
            "last_price": 101.5,
            "depth": {"buy": [{"price": 101.0, "quantity": 25}], "sell": [{"price": 102.0, "quantity": 25}]},
        },
        # No depth, ancient last_trade_time: bid/ask stay None, LTP must survive.
        "NFO:NIFTY24AUG24000PE": {"last_price": 42.25, "depth": {}, "last_trade_time": "2020-01-01T09:15:00"},
    }
    book = _chain_quotes_build_book(SYM_BY_STRIKE, quote, key_meta)
    assert book[24000.0]["CE"]["ltp"] == 101.5
    assert book[24000.0]["CE"]["bid"] == 101.0 and book[24000.0]["CE"]["ask"] == 102.0
    assert book[24000.0]["PE"]["ltp"] == 42.25
    assert book[24000.0]["PE"]["bid"] is None and book[24000.0]["PE"]["ask"] is None
    row = _chain_quotes_build_rows(book)[0]
    assert (row.ce_ltp, row.pe_ltp) == (101.5, 42.25)


def test_missing_or_zero_last_price_is_none_never_zero():
    key_meta = {"NFO:NIFTY24AUG24000CE": (24000.0, "CE")}
    book = _chain_quotes_build_book(SYM_BY_STRIKE, {"NFO:NIFTY24AUG24000CE": {"last_price": 0, "depth": {}}}, key_meta)
    assert book[24000.0]["CE"]["ltp"] is None
    assert book[24000.0]["PE"]["ltp"] is None
    row = _chain_quotes_build_rows(book)[0]
    assert row.ce_ltp is None and row.pe_ltp is None


@pytest.mark.asyncio
async def test_closed_hours_snapshot_fallback_sets_ltp_from_frozen_close():
    async def fake(need_quote):
        return {"NIFTY24AUG24000CE": {"ohlc": {"close": 101.5}}}

    with patch("backend.api.routes.options._strategy_snapshot_quote_fallback", side_effect=fake):
        book = await _chain_quotes_snapshot_fallback(SYM_BY_STRIKE)
    assert book[24000.0]["CE"]["ltp"] == 101.5
    assert book[24000.0]["PE"]["ltp"] is None   # nobody ever held it: not fabricated
    rows = _chain_quotes_build_rows(book)
    assert rows[0].ce_ltp == 101.5 and rows[0].pe_ltp is None
