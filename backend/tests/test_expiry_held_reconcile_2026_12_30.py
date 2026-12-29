"""After manual fills, closes staged earlier must not stay HELD: the plan is
re-derived from the live book and HELD closes follow it. Illustrative data."""
from datetime import date, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

from backend.api.algo import chase as _chase  # noqa: F401  (import order)
from backend.api.algo import expiry, expiry_stale_hold as sh
from backend.api.algo.expiry import ExpiryEngine, FuturePosition, OptionPosition
from backend.api.algo.expiry_cycles import cycle_of_instant, legs_staged_in_cycle

DAY = date(2026, 12, 29)
NOW = datetime(2026, 12, 29, 22, 30, tzinfo=ZoneInfo("Asia/Kolkata"))
A = "ZG0000"
CE, P5, P7, FUT = "GOLDM26DEC123000CE", "GOLDM26DEC125000PE", "GOLDM26DEC127000PE", "GOLDM27JANFUT"


def _engine(book, *, flags=(), spot=122970.0):
    """The engine after a real scan_positions() of `book` (symbol -> quantity)."""
    frame = pd.DataFrame([{"account": A, "tradingsymbol": s, "quantity": q} for s, q in book.items()])
    frame.attrs.update({f: True for f in flags})
    opts = [OptionPosition(account=A, tradingsymbol=s, exchange="MCX", instrument_type=s[-2:],
                           underlying="GOLDM", strike=float(s[-8:-2]), expiry=DAY, quantity=q,
                           product="NRML") for s, q in book.items() if s != FUT and q]
    futs = [FuturePosition(account=A, tradingsymbol=FUT, underlying="GOLDM", quantity=book[FUT],
                           product="NRML")] if book.get(FUT) else []

    def _held(self):
        self._position_frames, self._dropped_legs = [frame], []
        return opts

    engine = ExpiryEngine(agent_id=1)
    engine._ntm_buffer = 0.1
    with patch.object(ExpiryEngine, "_fetch_option_positions", _held), \
         patch.object(ExpiryEngine, "_fetch_future_positions", lambda self: futs), \
         patch.object(ExpiryEngine, "_fetch_underlying_ltps",
                      lambda self, p: {"GOLDM": spot} if spot else {}), \
         patch.object(expiry, "_future_matches_option_devolvement", lambda o, f: True), \
         patch.object(expiry, "buffer_pct_for", lambda u: 0.1), \
         patch.object(expiry, "timestamp_indian", lambda: NOW):
        engine.scan_positions()
    return engine


def _row(row_id, symbol, side, qty, **kw):
    base = dict(id=row_id, account=A, symbol=symbol, exchange="MCX", transaction_type=side,
                quantity=qty, status="HELD", broker_order_id=None, created_at=NOW,
                detail="Pending: expiry close (held by default)")
    return SimpleNamespace(**{**base, **kw})


async def _run(engine, rows):
    cancel, resize = AsyncMock(return_value=True), AsyncMock(return_value=True)
    await sh.withdraw_unneeded_holds(engine, rows, {"MCX"}, cancel=cancel, resize=resize)
    return ({c.args[0] for c in cancel.await_args_list},
            {c.args[0]: c.args[1] for c in resize.await_args_list})


def _rows():
    return [_row(1, CE, "BUY", 70), _row(2, P5, "BUY", 90)]


@pytest.mark.asyncio
@pytest.mark.parametrize("ce,pe,cancelled,resized", [
    (-70, -130, set(), {}),                       # as staged
    (-70, -100, set(), {2: 60}),                # part closed: cut to what is left
    (0, -40, {1, 2}, {}),                          # call closed; put fully netted by the future
    (70, 50, {1, 2}, {}),                         # bought twice: the BUY closes are wrong now
])
async def test_held_closes_follow_the_live_book(ce, pe, cancelled, resized):
    book = {CE: ce, P5: pe, P7: -20, FUT: -60}
    assert await _run(_engine(book), _rows()) == (cancelled, resized)


@pytest.mark.asyncio
async def test_sell_holds_staged_after_the_double_buy_are_withdrawn_once_sold():
    rows = [_row(3, P5, "SELL", 30), _row(4, CE, "SELL", 40)]
    before = _engine({CE: 40, P5: 50, P7: -20, FUT: -60})
    assert await _run(before, rows) == (set(), {})
    after = _engine({CE: 0, P5: 20, P7: -20, FUT: -60})
    assert await _run(after, rows) == ({3, 4}, {})


@pytest.mark.asyncio
@pytest.mark.parametrize("engine_kw", [{"flags": ("stale",)}, {"flags": ("fetch_failed",)},
                                       {"spot": 0}])
async def test_nothing_is_withdrawn_on_a_read_that_is_not_known(engine_kw):
    book = {CE: -70, P5: -40, P7: -20, FUT: -60}
    assert await _run(_engine(book, **engine_kw), _rows()) == (set(), {})


@pytest.mark.asyncio
async def test_sent_orders_and_unlisted_symbols_are_left_alone():
    rows = [_row(1, CE, "BUY", 70, broker_order_id="B1"), _row(2, CE, "BUY", 70, status="OPEN"),
            _row(3, "GOLDM26DEC999999CE", "BUY", 10)]
    assert await _run(_engine({CE: 0, P7: -20, FUT: -60}), rows) == (set(), {})


def test_a_withdrawn_hold_does_not_block_staging_the_leg_again():
    close = NOW.replace(hour=23, minute=55).astimezone(ZoneInfo("UTC"))
    row = _row(1, CE, "BUY", 70, created_at=NOW, status="CANCELLED")
    cycle = cycle_of_instant(NOW, close)
    assert legs_staged_in_cycle([row], cycle, close) == {(A, CE, "BUY")}
    row.detail += f" · {sh.WITHDRAWN_MARK}"
    assert legs_staged_in_cycle([row], cycle, close) == set()


@pytest.mark.asyncio
@pytest.mark.parametrize("spot", [122000.0, 122970.0])
async def test_a_price_move_alone_withdraws_nothing(spot):
    """The short call goes from far out of the money to inside the buffer."""
    rows = [_row(1, CE, "BUY", 70)]
    assert await _run(_engine({CE: -70, P7: -20, FUT: -60}, spot=spot), rows) == (set(), {})


@pytest.mark.asyncio
async def test_the_minute_trigger_reconciles_when_nothing_is_left_to_close():
    from backend.api.algo import expiry_cycle_trigger as trig
    agent = SimpleNamespace(id=1, slug="x")
    state = SimpleNamespace(agents={"MCX": agent, "NFO": agent})
    now = NOW.astimezone(ZoneInfo("UTC"))
    with patch.object(trig, "blocked_reason", lambda s, e: ""), \
         patch.object(sh, "reconcile_held_closes", AsyncMock()) as rec, \
         patch.dict(trig._LAST_RUN, clear=True), patch.dict(trig._IDLE_UNTIL, clear=True):
        await trig.expiry_cycle_trigger_once(
            now, load_state=AsyncMock(return_value=state), make_engine=lambda a: "engine",
            scan=AsyncMock(return_value=([], False)), alert=AsyncMock(),
            close_resolver=lambda e, d: now.replace(hour=17, minute=45), is_prod=lambda: True)
    assert rec.await_count >= 1
