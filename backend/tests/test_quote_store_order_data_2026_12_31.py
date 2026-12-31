"""One quote store per key, and the order-data lane (2026-12-31 slowness fix).

Patched broker objects only.
"""
import asyncio
import threading
import time
from unittest.mock import patch

import pytest

from backend.api.helpers import quote_gateway as qg
from backend.api.routes import orders_confirm as oc

pytestmark = pytest.mark.real_order_confirm   # the real spread gate

A, B = "MCX:GOLD27FEBFUT", "MCX:GOLDM27JANFUT"
CE, PE = "MCX:GOLD27FEB70000CE", "MCX:GOLD27FEB70000PE"


def _row(bid=100.0, ask=100.2, ltp=100.1):
    depth = {"buy": [{"price": bid}] if bid else [], "sell": [{"price": ask}] if ask else []}
    return {"last_price": ltp, "depth": depth}


class _Broker:
    def __init__(self, delay=0.0, rows=None, fail=False):
        self.calls, self.threads = [], []
        self.delay, self.rows, self.fail = delay, rows, fail

    def quote(self, keys):
        self.calls.append(sorted(keys))
        self.threads.append(threading.current_thread().name)
        time.sleep(self.delay)
        if self.fail:
            raise RuntimeError("boom")
        return {k: _row() for k in keys} if self.rows is None else {k: v for k, v in self.rows.items() if k in keys}


def run(coro):
    return asyncio.run(coro)


def _age(seconds, *keys):
    for k in keys:
        ts, resp, wall = qg._last_good[k]
        qg._last_good[k] = (ts - seconds, resp, wall - seconds)


def test_subset_of_an_earlier_read_makes_no_call():
    b = _Broker()

    async def go():
        await qg.gateway_quote(b, [A, B], 5.0)
        return await qg.gateway_quote(b, [A], 5.0, "mcx-spot")
    assert list(run(go())) == [A]
    assert len(b.calls) == 1


def test_two_separate_reads_cover_their_union():
    b = _Broker()

    async def go():
        await qg.gateway_quote(b, [A], 5.0)
        await qg.gateway_quote(b, [B], 5.0)
        return await qg.gateway_quote(b, [A, B], None, strict=True, max_age_s=2.0)
    assert set(run(go())) == {A, B}
    assert len(b.calls) == 2


def test_partly_cached_set_is_fetched_whole():
    b = _Broker()

    async def go():
        await qg.gateway_quote(b, [A], 5.0)
        await qg.gateway_quote(b, [A, B], 5.0)
    run(go())
    assert b.calls == [[A], [A, B]]


def test_subset_joins_a_running_superset_call():
    b = _Broker(delay=0.2)

    async def go():
        return await asyncio.gather(qg.gateway_quote(b, [A, B], 5.0), qg.gateway_quote(b, [B], 5.0))
    _, sub = run(go())
    assert list(sub) == [B] and len(b.calls) == 1


def test_absent_key_does_not_cause_refetch_on_screen_paths():
    b = _Broker(rows={A: _row()})

    async def go():
        await qg.gateway_quote(b, [A, B], 5.0)
        return await qg.gateway_quote(b, [A, B], 5.0)
    assert list(run(go())) == [A] and len(b.calls) == 1


def test_batch_quote_never_reuses_data_older_than_2s():
    from backend.api.routes.quote import _get_cached_batch_quote
    b = _Broker()

    async def go():
        with patch("backend.brokers.registry.get_market_data_broker", return_value=b):
            await _get_cached_batch_quote([A])
            _age(1.9, A)
            await _get_cached_batch_quote([A])
            assert len(b.calls) == 1
            _age(0.2, A)
            await _get_cached_batch_quote([A])
    run(go())
    assert len(b.calls) == 2


def test_order_read_does_not_wait_behind_a_screen_call():
    slow, fast = _Broker(delay=0.6), _Broker()

    async def go():
        screen = asyncio.create_task(qg.gateway_quote(slow, [A, B], 5.0))
        await asyncio.sleep(0.05)
        t0 = time.monotonic()
        await qg.gateway_quote(fast, [A], 5.0, order=True)
        took = time.monotonic() - t0
        await screen
        return took
    assert run(go()) < 0.3
    assert len(fast.calls) == 1 and fast.threads[0].startswith("ramboq-order-quote")


def test_screen_call_joins_a_running_order_call():
    b = _Broker(delay=0.2)

    async def go():
        await asyncio.gather(qg.gateway_quote(b, [A], 5.0, order=True), qg.gateway_quote(b, [A], 5.0))
    run(go())
    assert len(b.calls) == 1


def test_order_reads_go_through_the_priority_seam_with_contextvars(monkeypatch):
    import contextvars
    var = contextvars.ContextVar("p", default="screen")
    seen = []
    monkeypatch.setattr(qg, "order_read", lambda br, keys: seen.append(var.get()) or br.quote(keys))

    async def go():
        var.set("order")
        await qg.order_quote(_Broker(), [A], 3.0)
        await qg.gateway_quote(_Broker(), [B], 5.0)
    run(go())
    assert seen == ["order"]


def test_chain_quotes_use_the_order_lane():
    from backend.api.routes.options_chain_helpers import _chain_quotes_quote_chunk
    b = _Broker()
    run(_chain_quotes_quote_chunk(b, [CE, PE], 0, "GOLD", "2027-02-24"))
    assert b.threads[0].startswith("ramboq-order-quote")


# ── submit-time spread gate ────────────────────────────────────────────

async def _warn(broker, symbol=CE):
    exch, sym = symbol.split(":")
    with patch("backend.brokers.registry.get_market_data_broker", return_value=broker):
        return await oc.spread_warning(sym, exch, 1.0)


@pytest.mark.parametrize("age,calls", [(2.9, 1), (3.1, 2)])
def test_gate_reuses_a_quote_no_older_than_3s(age, calls, monkeypatch):
    monkeypatch.setattr(qg, "get_float", lambda k, d: 10.0)   # operator settings must not widen it
    b = _Broker()

    async def go():
        await qg.gateway_quote(b, [CE], 5.0)
        _age(age, CE)
        return await _warn(b)
    assert run(go()) is None
    assert len(b.calls) == calls


@pytest.mark.parametrize("bad", [_row(bid=0), _row(ask=0), {"last_price": 100.0}])
def test_gate_refetches_when_the_stored_quote_has_no_two_sided_book(bad):
    b = _Broker(rows={CE: bad})

    async def go():
        await qg.gateway_quote(b, [CE], 5.0)
        b.rows = {CE: _row()}
        return await _warn(b)
    assert run(go()) is None
    assert len(b.calls) == 2


def test_gate_same_verdict_on_a_reused_wide_quote():
    b = _Broker(rows={CE: _row(bid=90, ask=110, ltp=100)})

    async def go():
        await qg.gateway_quote(b, [CE], 5.0)
        return await _warn(b)
    assert "exceeds" in run(go()) and len(b.calls) == 1


def test_gate_fails_closed_and_never_serves_an_old_good_quote():
    good, bad = _Broker(), _Broker(fail=True)

    async def go():
        await qg.gateway_quote(good, [CE], 5.0)
        _age(5, CE)
        return await _warn(bad)
    assert "quote fetch failed" in run(go())


def test_basket_option_legs_cost_one_quote_call():
    b = _Broker()
    legs = [("AC1", k.split(":")[1], "MCX", "SELL", "open") for k in (CE, PE)]

    async def go():
        with patch("backend.brokers.registry.get_market_data_broker", return_value=b), \
             patch.object(oc, "repeat_warning", return_value=None):
            await oc.require_confirmation(legs, confirm_repeat=True, confirm_spread=False, max_spread_pct=1.0)
    run(go())
    assert b.calls == [[CE, PE]]


def test_chase_quote_is_always_read_live():
    from backend.api.algo.chase_quote_source import market_quote
    b = _Broker()

    async def go():
        await qg.gateway_quote(b, [CE], 5.0)
    run(go())
    market_quote([CE], market_broker=b)
    assert len(b.calls) == 2


def test_chase_quote_goes_through_the_priority_seam_live(monkeypatch):
    from backend.api.algo.chase_quote_source import market_quote
    primary, account = _Broker(rows={}), _Broker()
    run(qg.gateway_quote(_Broker(), [CE], 5.0))   # warm store
    seen = []
    monkeypatch.setattr(qg, "order_read", lambda br, keys: seen.append(br) or br.quote(keys))
    assert CE in market_quote([CE], account, market_broker=primary)
    assert seen == [primary, account]


@pytest.mark.parametrize("read", ["ticket-depth", "spread-check"])
def test_one_sided_book_is_reused_outside_the_gate(read):
    b = _Broker(rows={CE: _row(ask=0)})

    async def go():
        await qg.order_quote(b, [CE], 2.0, read)
        await qg.order_quote(b, [CE], 2.0, read)
        assert len(b.calls) == 1
        await qg.order_quote(b, [CE], 3.0, "spread-gate", two_sided=True)
    run(go())
    assert len(b.calls) == 2


def test_unpriced_row_is_not_reused_for_order_data():
    b = _Broker(rows={CE: _row(ltp=0)})

    async def go():
        await qg.order_quote(b, [CE], 2.0)
        await qg.order_quote(b, [CE], 2.0)
    run(go())
    assert len(b.calls) == 2


# ── ticket depth ───────────────────────────────────────────────────────

def test_ticket_depth_reads_the_shared_store():
    from backend.api.routes.quote import _fetch_ltp_cached
    b = _Broker()

    async def go():
        with patch("backend.brokers.registry.get_market_data_broker", return_value=b):
            await qg.gateway_quote(b, [CE, PE], 5.0, "chain-quotes", order=True)
            return await _fetch_ltp_cached("MCX", CE.split(":")[1], "MCX", "DISPLAY")
    r = run(go())
    assert (r.bid, r.ask, r.tradingsymbol) == (100.0, 100.2, "DISPLAY")
    assert len(b.calls) == 1
