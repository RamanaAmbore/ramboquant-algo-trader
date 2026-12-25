"""#56 G7: a chase that fills across several orders records the volume-weighted
average price, not the last order's average (P&L, strict mode)."""
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

import backend.api.algo.chase as chase


@pytest.fixture(autouse=True)
def _clean():
    chase._CH_FILL_BOOK.clear()
    yield
    chase._CH_FILL_BOOK.clear()


def test_single_order_returns_its_own_average():
    assert chase._ch_vwap_note(5, "A", 50, 100.0) == 100.0


def test_two_orders_are_volume_weighted():
    chase._ch_vwap_note(5, "A", 50, 100.0)
    assert chase._ch_vwap_note(5, "B", 150, 104.0) == pytest.approx(103.0)


def test_same_order_updated_replaces_not_adds():
    chase._ch_vwap_note(5, "A", 20, 100.0)
    chase._ch_vwap_note(5, "A", 50, 100.0)
    assert chase._ch_vwap_note(5, "B", 50, 110.0) == pytest.approx(105.0)


def test_unknown_inputs_pass_the_average_through():
    assert chase._ch_vwap_note(None, "A", 50, 100.0) == 100.0
    assert chase._ch_vwap_note(5, "A", 0, 100.0) == 100.0
    assert chase._ch_vwap_note(5, "A", 50, 0.0) == 0.0


def test_pop_clears_the_book():
    chase._ch_vwap_note(5, "A", 50, 100.0)
    chase._ch_vwap_pop(5)
    assert 5 not in chase._CH_FILL_BOOK
    assert chase._ch_vwap_note(5, "B", 50, 90.0) == 90.0




@pytest.mark.asyncio
async def test_late_fill_capture_returns_the_chase_vwap():
    chase._ch_vwap_note(7, "A", 50, 100.0)
    st = {"status": "CANCELLED", "filled_quantity": 150, "average_price": 104.0}
    rec = AsyncMock()
    with patch.object(chase, "_run", AsyncMock(return_value=st)), \
         patch.object(chase, "_record_partial_fill", rec), \
         patch.object(chase, "_ch_reverse_translate_mcx_filled", side_effect=lambda c, s, a, n: n):
        out = await chase._ch_capture_late_fill(
            "ACC", "B", chase.ChaseConfig(exchange="NFO"), "S", 200, 50, 0, 7)
    assert out[3] == pytest.approx(103.0)
    assert rec.await_args.args[2] == pytest.approx(103.0)


@pytest.mark.asyncio
async def test_poll_complete_books_the_vwap_as_fill_price():
    chase._ch_vwap_note(7, "A", 50, 100.0)
    seen = {}

    async def _complete(result, avg, *a, **k):
        seen["avg"] = avg
        return "filled", 0

    st = {"status": "COMPLETE", "filled_quantity": 150, "average_price": 104.0}
    with patch.object(chase, "_run", AsyncMock(return_value=st)), \
         patch.object(chase, "_ch_poll_handle_complete", _complete), \
         patch.object(chase, "_ch_reverse_translate_mcx_filled", side_effect=lambda c, s, a, n: n):
        await chase._chase_poll_status(
            "ACC", "B", chase.ChaseConfig(exchange="NFO"), "S", "BUY", 200,
            chase.ChaseResult(initial_price=100.0), 3, 150, 7, MagicMock(), 50, 0)
    assert seen["avg"] == pytest.approx(103.0)
