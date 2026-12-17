import asyncio

import pytest

from backend.api import cache as C


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    C._store.clear()
    C._locks.clear()
    yield
    C._store.clear()
    C._locks.clear()


def test_sweep_noop_under_cap():
    C.put("a", 1, -1)
    assert C._sweep() == 0
    assert "a" in C._store


def test_sweep_evicts_expired_but_keeps_frozen_stale_keys(monkeypatch):
    monkeypatch.setattr(C, "_MAX_ENTRIES", 3)
    C.put("funds", "F", -1)          # expired but frozen -> must survive
    C.put("instruments", "I", -1)
    for i in range(6):
        C._store[f"quote_single:NSE:S{i}"] = (0.0, i)   # all long expired
    C._sweep()
    assert C.peek_stale("funds") == "F"
    assert C.peek_stale("instruments") == "I"
    assert not any(k.startswith("quote_single") for k in C._store)


def test_sweep_trims_live_ephemeral_keys_soonest_expiry_first(monkeypatch):
    monkeypatch.setattr(C, "_MAX_ENTRIES", 3)
    for i in range(6):
        C.put(f"quote_single:NSE:S{i}", i, 1000 + i)
    assert len(C._store) <= 3
    assert "quote_single:NSE:S5" in C._store        # latest expiry kept
    assert "quote_single:NSE:S0" not in C._store


def test_idle_locks_are_swept_held_locks_kept(monkeypatch):
    monkeypatch.setattr(C, "_MAX_ENTRIES", 1)
    idle = C._lock("idle")
    held = C._lock("held")

    async def go():
        async with held:
            C._sweep(force=True)
            assert "held" in C._locks
    asyncio.run(go())
    assert "idle" not in C._locks and idle is not None


@pytest.mark.asyncio
async def test_get_or_fetch_triggers_sweep(monkeypatch):
    monkeypatch.setattr(C, "_MAX_ENTRIES", 2)
    for i in range(5):
        await C.get_or_fetch(f"k{i}", lambda i=i: i, ttl_seconds=1000)
    assert len(C._store) <= 2
