"""#119 (G9): the release price check must not stall an expiry close on a
missing tick size.

Characterised first: `_release_verify_price` read the tick from the route tick
index with a 0.0 default. A symbol missing from that index (cold or partial
instruments cache) made `release_price` answer "invalid tick size", so the
HELD expiry close was refused on every sweep although the book was two-sided.
The chase itself never had this problem: `_tick_size_sync` falls back to 0.05.
The other two stalls named in the issue (no two-sided book, no last price) are
covered by `test_expiry_111_empty_book_release_2026_12_26.py`.
"""
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.api.algo import chase as _chase  # noqa: F401  (import order)
from backend.api.algo import chase_intrinsic_bound as ib, chase_quote_source as qs
from backend.api.algo import order_release
from backend.api.algo.expiry_close_resume import EXPIRY_HOLD_REASON, staging_detail
from backend.api.algo.order_hold import release_price

CE = "GOLDM26DEC130000CE"
KEY = f"MCX:{CE}"
BOOK = {"buy": [{"price": 500.0}], "sell": [{"price": 502.0}]}


def _row(expiry=True):
    return SimpleNamespace(
        id=7, account="ZG0790", symbol=CE, exchange="MCX", transaction_type="BUY", quantity=10,
        detail=staging_detail(EXPIRY_HOLD_REASON, "CHASE_HIGH") if expiry else "manual hold")


def _env(index, chase_tick=0.05):
    market = MagicMock(quote=MagicMock(return_value={KEY: {"last_price": 501.0, "depth": BOOK}}))
    return [
        patch.object(qs, "_market_data_broker", return_value=market),
        patch("backend.api.algo.chase._tick_size_sync", return_value=chase_tick),
        patch("backend.api.routes.orders_helpers._ensure_tick_index", new_callable=AsyncMock),
        patch.dict("backend.api.routes.orders_helpers._TICK_INDEX", index, clear=True),
    ]


async def _verify(row, index, **kw):
    patches = _env(index, **kw)
    for p in patches:
        p.start()
    try:
        return await order_release._release_verify_price(MagicMock(), row)
    finally:
        for p in reversed(patches):
            p.stop()


def test_characterise_a_zero_tick_is_refused_by_the_price_check():
    assert release_price(500.0, 502.0, 501.0, 0.0, 0.0, 1e12) == (False, None, "invalid tick size")


@pytest.mark.asyncio
async def test_expiry_close_with_no_tick_in_the_index_is_released_on_the_chase_tick():
    ok, price, why = await _verify(_row(), {})
    assert (ok, price, why) == (True, 501.0, "ok")


@pytest.mark.asyncio
async def test_a_zero_tick_in_the_index_is_treated_as_missing():
    ok, price, _ = await _verify(_row(), {("MCX", CE): 0.0}, chase_tick=0.5)
    assert ok is True and price == 501.0


@pytest.mark.asyncio
async def test_a_known_tick_is_used_unchanged():
    ok, price, _ = await _verify(_row(), {("MCX", CE): 1.0}, chase_tick=0.05)
    assert ok is True and price == 501.0
    assert ib.release_tick(_row(), 1.0) == 1.0


@pytest.mark.asyncio
async def test_a_hold_that_is_not_an_expiry_close_is_still_refused():
    assert await _verify(_row(expiry=False), {}) == (False, None, "invalid tick size")


def test_release_tick_never_returns_zero_for_an_expiry_close():
    with patch("backend.api.algo.chase._tick_size_sync", return_value=0.0):
        assert ib.release_tick(_row(), 0.0) == 0.05
    with patch("backend.api.algo.chase._tick_size_sync", side_effect=RuntimeError("no cache")):
        assert ib.release_tick(_row(), None) == 0.05
    assert ib.release_tick(_row(expiry=False), 0.0) == 0.0
