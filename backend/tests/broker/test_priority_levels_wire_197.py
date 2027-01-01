"""#197 stage 3: four priority levels on the limiter, the wire and the conn pools."""
from __future__ import annotations

import asyncio
import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from litestar.testing import TestClient

from backend.brokers import priority, rate_limiter
from backend.brokers.priority import (
    as_order, as_safety, at_level, bind_priority, current_level, declared_level,
    level_from_wire, order_priority, priority_body, priority_headers, raise_level,
    safety_priority,
)
from backend.brokers.rate_limiter import _Lanes
from backend.tests.broker.test_order_priority import PERIOD, conn_app  # noqa: F401


# -- levels -------------------------------------------------------------------


def test_undeclared_is_screen_and_inner_marks_only_raise():
    assert declared_level() is None and current_level() == 3
    with at_level(1), order_priority():
        assert current_level() == 1          # never demoted to 2
    with at_level(4):
        with order_priority():
            assert current_level() == 2
        with raise_level(3):
            assert current_level() == 3
        assert current_level() == 4
    with safety_priority():
        assert current_level() == 1
    assert declared_level() is None


def test_wrappers_keep_level_one():
    with at_level(1):
        cancel, call = as_order(current_level), bind_priority(current_level)
    assert cancel() == 1 and call() == 1
    assert as_order(current_level)() == 2 and as_safety(current_level)() == 1


def test_bind_priority_carries_every_declared_level():
    with ThreadPoolExecutor(max_workers=1) as ex:
        for level in (1, 2, 3, 4):
            with at_level(level):
                assert ex.submit(bind_priority(current_level)).result() == level
        assert ex.submit(declared_level).result() is None


# -- limiter shares -----------------------------------------------------------


def _grants(levels: tuple[int, ...], n: int) -> list[int]:
    """Serve n slots with every listed level permanently waiting."""
    lanes = _Lanes(threading.RLock())
    for level in levels:
        lanes.levels[level].append(level)
    out = []
    for _ in range(n):
        level = lanes.head()
        lanes.slots.append(0.0)
        lanes.serve()
        lanes.levels[level].append(level)
        out.append(level)
    return out


def test_every_level_keeps_its_share_when_all_four_wait():
    out = _grants((1, 2, 3, 4), 2500)
    assert {lvl: out.count(lvl) for lvl in (1, 2, 3, 4)} == {1: 1600, 2: 400, 3: 400, 4: 100}
    # no level waits longer than one full round for its next slot
    for lvl, bound in ((1, 3), (2, 7), (3, 10), (4, 25)):
        at = [i for i, x in enumerate(out) if x == lvl]
        assert max(b - a for a, b in zip(at, at[1:])) <= bound, lvl


@pytest.mark.parametrize("pair", [(1, 2), (1, 3), (1, 4), (2, 3), (2, 4), (3, 4)])
def test_lower_of_any_two_levels_gets_one_slot_in_five(pair):
    out = _grants(pair, 100)
    assert (out.count(pair[0]), out.count(pair[1])) == (80, 20)


def test_grant_times_do_not_depend_on_levels():
    """Lanes change who is served, never when: same slot times as one lane."""
    def stamps(levels):
        now = [1000.0]
        clock = SimpleNamespace(monotonic=lambda: now[0], sleep=lambda s: None)
        with patch.object(rate_limiter, "time", clock):
            lim = rate_limiter.TokenBucketLimiter({"quote": (1, PERIOD)},
                                                  priority_groups=("quote",))
            lim.throttle("quote")
            dues = []
            lim._wait_for_slot = lambda lanes, due: dues.append(due) or 0.0
            for level in levels:
                with at_level(level):
                    lim.throttle("quote")
        return dues

    assert stamps([3] * 8) == stamps([4, 1, 2, 3, 1, 4, 2, 1])


# -- wire, both directions ----------------------------------------------------


@pytest.mark.parametrize("old,new,expected", [
    (None, None, None), ("order", None, 2), ("order", 1, 1), ("order", "1", 1),
    (None, "4", 4), (None, 3, 3), ("junk", "junk", None), ("order", "9", 2),
    (None, {"a": 1}, None), ("order", 0, 2),
])
def test_level_from_wire(old, new, expected):
    assert level_from_wire(old, new) == expected


@pytest.mark.parametrize("level", [1, 2, 3, 4])
def test_old_conn_service_still_sees_order_for_levels_one_and_two(level):
    with at_level(level):
        body, headers = priority_body(), priority_headers()["headers"]
    assert body["level"] == level and headers[priority.WIRE_LEVEL_HEADER] == str(level)
    assert (body.get("priority") == "order") is (level <= 2)
    assert (headers.get(priority.WIRE_HEADER) == "order") is (level <= 2)


def test_nothing_declared_sends_nothing():
    assert priority_body() == {} and priority_headers() == {}


@pytest.mark.parametrize("extra,level,pool", [
    ({}, 3, "conn-call"),                                   # old API
    ({"priority": "order"}, 2, "conn-prio"),                # old API, order call
    ({"priority": "order", "level": 1}, 1, "conn-safety"),
    ({"level": 4}, 4, "conn-call"),
    ({"level": "nonsense"}, 3, "conn-call"),
])
def test_conn_service_runs_the_call_at_the_requested_level(conn_app, extra, level, pool):
    seen: list[tuple[int, str]] = []
    broker = MagicMock()
    broker.quote.side_effect = lambda *a, **k: seen.append(
        (current_level(), threading.current_thread().name)) or {}
    with TestClient(app=conn_app) as client, \
         patch("backend.brokers.registry.get_broker", return_value=broker):
        r = client.post("/internal/broker/ZG0790/call/quote",
                        json={"args": [["NSE:X"]], "kwargs": {}, **extra})
    assert r.json()["ok"] is True
    assert seen[0][0] == level and seen[0][1].startswith(pool)


@pytest.mark.parametrize("kind", ["positions", "holdings", "margins"])
def test_conn_book_route_takes_the_level_header(conn_app, kind):
    seen: list[tuple[int, str]] = []

    def fake(**_):
        seen.append((current_level(), threading.current_thread().name))
        return []

    with TestClient(app=conn_app) as client, \
         patch(f"backend.brokers.broker_apis.fetch_{kind}", side_effect=fake):
        client.get(f"/internal/{kind}",
                   headers={"X-Ramboq-Priority": "order", "X-Ramboq-Level": "1"})
    assert seen == [(1, seen[0][1])] and seen[0][1].startswith("conn-safety")


def test_cancel_runs_while_the_level_two_pool_is_full(monkeypatch):
    from backend.brokers.service import perf
    monkeypatch.setattr(perf, "_priority_executor", ThreadPoolExecutor(max_workers=1))
    release = threading.Event()

    async def go():
        with at_level(2):
            parked = [asyncio.ensure_future(
                perf.run_call("ZG0790", "quote", lambda: release.wait(5), [], {}))
                for _ in range(2)]
        await asyncio.sleep(0.02)
        with at_level(1):
            got = await asyncio.wait_for(
                perf.run_call("ZG0790", "cancel_order", current_level, [], {}), 1)
            book = await asyncio.wait_for(perf.offload(current_level), 1)
        release.set()
        await asyncio.gather(*parked)
        return got, book

    try:
        assert asyncio.run(go()) == (1, 1)
    finally:
        release.set()
        perf._priority_executor.shutdown()


def test_book_fan_out_never_runs_below_screen_level():
    from backend.shared.helpers import decorators
    seen: list[int] = []

    conns = SimpleNamespace(conn={"A": object(), "B": object()})

    @decorators.for_all_accounts
    def read(connections=lambda: conns, account=None, kite=None, broker=None):
        seen.append(current_level())
        return account

    with patch("backend.brokers.get_broker", return_value=MagicMock()):
        for declared, ran in ((4, 3), (2, 2), (1, 1)):
            seen.clear()
            with at_level(declared):
                read()
            assert seen == [ran, ran], declared


def test_kite_quote_alternates_levels_one_and_two():
    from backend.brokers.adapters.kite import _KITE_RATE_LIMITER
    assert _KITE_RATE_LIMITER._lanes["quote"].top_limit == 1
    assert _KITE_RATE_LIMITER._lanes["orders"].top_limit == rate_limiter.MAX_HIGH_STREAK
    lanes = _Lanes(threading.RLock(), 1)
    for _ in range(8):                      # eight chases already queued
        lanes.levels[1].append(1)
        lanes.slots.append(0.0)
    lanes.levels[2].append(2)
    lanes.slots.append(0.0)
    served = []
    while lanes.levels[2]:
        served.append(lanes.head())
        lanes.serve()
    assert served == [1, 2]                 # not behind the other seven


def test_all_four_on_the_quote_group():
    lanes, out = _Lanes(threading.RLock(), 1), []
    for level in (1, 2, 3, 4):
        lanes.levels[level].append(level)
    for _ in range(250):
        level = lanes.head()
        lanes.slots.append(0.0)
        lanes.serve()
        lanes.levels[level].append(level)
        out.append(level)
    assert [out.count(n) for n in (1, 2, 3, 4)] == [100, 100, 40, 10]
