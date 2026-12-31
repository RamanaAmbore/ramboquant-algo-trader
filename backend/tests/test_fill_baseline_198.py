"""#198: the post-fill check compares with the position noted before placement.
Synthetic data only, no broker calls."""
from contextlib import ExitStack
from unittest.mock import AsyncMock, patch

import pandas as pd
import pytest

from backend.api.algo import fill_baseline as fb
from backend.api.routes import orders

_REAL_NOTE = fb.note_before_order      # conftest stubs the module attribute
A, S = "ZZ0000", "NIFTY25JUL24000CE"


class _Book:
    """Stands in for one account's positions; counts reads."""
    def __init__(self, qty=0):
        self.qty, self.reads, self.error, self.stale = qty, 0, None, False

    def __call__(self, account="", **_kw):
        self.reads += 1
        if self.error:
            raise self.error
        df = pd.DataFrame([{"tradingsymbol": S, "quantity": self.qty}])
        df.attrs["stale"] = self.stale
        return [df]


async def _poll(book, delta):
    """Run the post-fill poll; returns the refresh broadcasts."""
    sent = []
    with ExitStack() as ctx:
        ctx.enter_context(patch.object(fb, "fetch_account_positions", book))
        ctx.enter_context(patch("asyncio.sleep", new=AsyncMock()))
        ctx.enter_context(patch("backend.brokers.broker_apis._raw_cache_invalidate"))
        ctx.enter_context(patch.object(orders, "invalidate"))
        ctx.enter_context(patch.object(orders, "broadcast", side_effect=sent.append))
        await orders._positions_refresh_after_fill(A, S, delta)
    return [m for m in sent if "positions_refreshed" in m]


async def _note(book):
    with patch.object(fb, "fetch_account_positions", book):
        await _REAL_NOTE(A, S)


@pytest.mark.asyncio
async def test_fill_already_booked_is_confirmed_by_one_read():
    book = _Book(0)
    await _note(book)
    book.qty, book.reads = 50, 0
    assert len(await _poll(book, 50)) == 1
    assert book.reads == 1


@pytest.mark.asyncio
async def test_two_sequential_fills_on_one_symbol():
    book = _Book(100)
    await _note(book)
    book.qty, book.reads = 150, 0
    assert len(await _poll(book, 50)) == 1
    await _note(book)
    book.qty, book.reads = 120, 0
    assert len(await _poll(book, -30)) == 1
    assert book.reads == 1


@pytest.mark.asyncio
async def test_partial_movement_refreshes_only_after_all_reads():
    """A different change is not this fill: keep reading, refresh once, and do
    not reuse the noted figure."""
    book = _Book(0)
    await _note(book)
    book.qty, book.reads = 20, 0
    assert len(await _poll(book, 50)) == 1
    assert book.reads == 5 and (A, S) not in fb._BEFORE


@pytest.mark.asyncio
async def test_change_seen_before_a_failing_last_read_still_refreshes():
    class _Fails(_Book):
        def __call__(self, account="", **kw):
            if self.reads == 4:
                self.error = RuntimeError("down")
            return super().__call__(account, **kw)

    book = _Fails(0)
    await _note(book)
    book.qty, book.reads = 20, 0
    assert len(await _poll(book, 50)) == 1
    assert book.reads == 5


@pytest.mark.asyncio
async def test_one_read_notes_every_symbol_at_order_priority():
    from backend.brokers import priority
    seen = []

    def _read(account="", **_kw):
        seen.append(priority.is_order_priority())
        return [pd.DataFrame([{"tradingsymbol": S, "quantity": 5}])]

    with patch.object(fb, "fetch_account_positions", _read):
        await _REAL_NOTE(A, S, "OTHER")
    assert seen == [True]
    assert [fb._BEFORE[(A, s)][1] for s in (S, "OTHER")] == [5, 0]


@pytest.mark.asyncio
@pytest.mark.parametrize("broken", ["error", "stale"])
async def test_failed_read_before_order_is_unknown_not_zero(broken):
    book = _Book(100)
    await _note(book)                       # an older figure ...
    if broken == "error":
        book.error = RuntimeError("down")
    else:
        book.stale = True
    await _note(book)                       # ... is dropped, not replaced by 0
    assert (A, S) not in fb._BEFORE
    book.error, book.stale, book.reads = None, False, 0
    assert await _poll(book, 50) == []      # unchanged book: no false confirmation
    assert book.reads == 6


@pytest.mark.asyncio
async def test_slow_read_does_not_hold_the_order(monkeypatch):
    import time
    monkeypatch.setattr(fb, "_NOTE_TIMEOUT_S", 0.05)
    with patch.object(fb, "fetch_account_positions", lambda **k: time.sleep(0.3) or []):
        await _REAL_NOTE(A, S)
    assert (A, S) not in fb._BEFORE


def _recorder(order):
    async def _note_stub(account, symbol):
        order.append("note")
    return _note_stub


@pytest.mark.asyncio
async def test_chase_seed_notes_the_position(monkeypatch):
    from backend.api.algo import chase
    order: list[str] = []
    monkeypatch.setattr(fb, "note_before_order", _recorder(order))
    await chase._ch_seed_pre_fill_net_qty(None, A, "NFO", S)
    assert order == ["note"]


@pytest.mark.asyncio
async def test_direct_ticket_notes_before_placing(monkeypatch):
    from types import SimpleNamespace

    from backend.api.routes import orders_place as op
    order: list[str] = []
    monkeypatch.setattr(fb, "note_before_order", _recorder(order))
    broker = SimpleNamespace(translate_qty=lambda e, q, ls: q,
                             place_order=lambda **kw: order.append("place") or "B1")
    data = SimpleNamespace(order_type="LIMIT", chase=False, exchange="NFO", price=1.0,
                           trigger_price=None, product="NRML", variety="regular",
                           intent="open")
    with patch("backend.api.routes.orders_helpers._broker_for", lambda a: broker), \
         patch.object(op, "_opl_chase_eligible", return_value=False):
        await op._ticket_place_or_chase_live(data, A, S, "BUY", 50, 7, 50)
    assert order == ["note", "place"]
