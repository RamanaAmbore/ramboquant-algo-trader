"""Coroutines must never call the blocking sync ticker API.

`subscribe_with_sym` / `status` on the mmap reader do a UDS round trip.
Coroutine paths use `subscribe_with_sym_async` (or `asyncio.to_thread` for
`status`). Sync helpers that are themselves run via `to_thread` keep the
sync calls, so only the bodies of `async def` are scanned.
"""
from __future__ import annotations

import ast
import asyncio
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

API = Path(__file__).resolve().parents[1] / "api"


def _async_body_calls(tree):
    """Yield (func, lineno, attr, receiver_src) for each call made directly
    inside an async def (nested sync defs/lambdas excluded)."""
    def walk(node, fn):
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.Lambda, ast.ClassDef)):
                continue
            if isinstance(child, ast.AsyncFunctionDef):
                yield from walk(child, child.name)
                continue
            if fn and isinstance(child, ast.Call) and isinstance(child.func, ast.Attribute):
                yield fn, child.lineno, child.func.attr, ast.unparse(child.func.value)
            yield from walk(child, fn)
    yield from walk(tree, None)


def _offenders():
    bad = []
    for p in API.rglob("*.py"):
        tree = ast.parse(p.read_text())
        for fn, line, attr, recv in _async_body_calls(tree):
            ticker_recv = any(t in recv for t in ("ticker", "_tk", "get_ticker"))
            if attr == "subscribe_with_sym" or (attr == "status" and ticker_recv):
                bad.append(f"{p.relative_to(API.parent)}:{line} {fn}: {recv}.{attr}()")
    return bad


def test_no_coroutine_calls_blocking_ticker_api():
    assert _offenders() == []


def test_guard_detects_a_violation():
    tree = ast.parse("async def f(t):\n    t.subscribe_with_sym([])\n"
                     "def g(t):\n    t.subscribe_with_sym([])\n")
    hits = list(_async_body_calls(tree))
    assert [(h[0], h[2]) for h in hits] == [("f", "subscribe_with_sym")]


@pytest.mark.asyncio
async def test_ticker_manager_async_twin_delegates():
    from backend.brokers.kite_ticker import TickerManager
    tm = TickerManager.__new__(TickerManager)
    tm.subscribe_with_sym = MagicMock()
    await tm.subscribe_with_sym_async([(1, "A")])
    tm.subscribe_with_sym.assert_called_once_with([(1, "A")])


@pytest.mark.asyncio
async def test_watchdog_cycle_reads_status_off_loop():
    from backend.api.background_tasks import ticker_watchdog as tw
    tk = MagicMock()
    tk.status.return_value = {"started": False}
    seen = {}

    async def fake_to_thread(fn, *a):
        seen["fn"] = fn
        return fn(*a)

    with patch.object(tw.asyncio, "to_thread", fake_to_thread):
        await tw._bg_watchdog_one_cycle(lambda: tk, lambda: [], 1, 1, 1)
    assert seen["fn"] == tk.status


@pytest.mark.asyncio
async def test_batch_universe_subscribe_awaits_async_twin():
    from backend.api.routes import quote as q
    tk = MagicMock(subscribe_with_sym_async=AsyncMock())
    with patch("backend.brokers.kite_ticker.get_ticker", return_value=tk), \
         patch("backend.brokers.registry.get_sparkline_broker", return_value=MagicMock()), \
         patch.object(q, "_get_today_token_map", return_value={("RELIANCE", "NSE"): 7}):
        await q._subscribe_batch_universe_to_ticker([("NSE", "RELIANCE")])
    tk.subscribe_with_sym_async.assert_awaited_once_with([(7, "RELIANCE")])
    tk.subscribe_with_sym.assert_not_called()


@pytest.mark.asyncio
async def test_seed_early_uses_thread_status_and_async_subscribe():
    from backend.api.routes import quote as q
    tk = MagicMock(subscribe_with_sym_async=AsyncMock())
    tk.status.return_value = {"started": True}
    with patch("backend.brokers.kite_ticker.get_ticker", return_value=tk):
        await q._ticker_seed_early({"RELIANCE": 7})
    tk.subscribe_with_sym_async.assert_awaited_once_with([(7, "RELIANCE")])
    tk.subscribe_with_sym.assert_not_called()
