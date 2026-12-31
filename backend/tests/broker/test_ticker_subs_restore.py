"""#199: the live-tick subscription set survives a connection service restart."""
import asyncio
import json
import time
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.brokers import kite_ticker, mmap_ticker
from backend.brokers.service import app as conn_app
from backend.brokers.service.routes import InternalBrokerController
from backend.brokers.tick_buffer import TickBufferWriter


@pytest.fixture
def subs_path(tmp_path, monkeypatch):
    path = tmp_path / "subs.json"
    monkeypatch.setenv("RAMBOQ_TICKER_SUBS_PATH", str(path))
    return path


def _post(manager, pairs):
    with patch.object(kite_ticker, "_ticker", manager), \
         patch.dict("os.environ", {"RAMBOQ_USE_CONN_SERVICE": ""}):
        handler = InternalBrokerController.ticker_subscribe.fn
        return asyncio.run(handler(MagicMock(), {"pairs": pairs}))


def _boot():
    """A fresh conn-service process running its ticker startup hook."""
    manager = kite_ticker.TickerManager()

    async def run():
        with patch.object(kite_ticker, "_ticker", manager), \
             patch.dict("os.environ", {"RAMBOQ_USE_CONN_SERVICE": ""}), \
             patch.object(conn_app, "_ticker_quiet_window_now", AsyncMock(return_value=True)), \
             patch.object(conn_app, "_ticker_watchdog", AsyncMock()), \
             patch.object(conn_app, "_health_heartbeat", AsyncMock()), \
             patch.object(conn_app, "_task_prewarm_tokens", AsyncMock()), \
             patch.object(conn_app, "_task_daily_ticker_cycle", AsyncMock()):
            await conn_app._start_kite_ticker(MagicMock())

    asyncio.run(run())
    return manager


def _connect(manager):
    ws = MagicMock()
    manager._on_connect(ws, None)
    return {t for c in ws.subscribe.call_args_list for t in c.args[0]}


def test_restarted_service_resubscribes_on_connect(subs_path):
    _post(kite_ticker.TickerManager(), [[101, "INFY"], [102, "TCS"]])
    _post(kite_ticker.TickerManager(), [[103, ""]])
    fresh = _boot()
    assert _connect(fresh) == {101, 102, 103}
    assert fresh.has_sym("INFY") and fresh.has_sym("TCS")


def test_empty_symbol_and_failover_do_not_lose_names(subs_path):
    manager = kite_ticker.TickerManager()
    _post(manager, [[101, "INFY"]])
    manager._token_to_sym.clear()  # what an account failover does
    _post(manager, [[101, ""], [102, "TCS"]])
    fresh = _boot()
    assert fresh.has_sym("INFY") and fresh.has_sym("TCS")


def test_tokens_not_requested_for_long_are_dropped(subs_path):
    from backend.brokers import ticker_subs_store as store
    old = time.time() - store.MAX_AGE_S - 60
    subs_path.write_text(json.dumps({"1": ["OLD", old], "2": ["NEW", time.time()]}))
    assert _connect(_boot()) == {2}


@pytest.mark.parametrize("content", [None, "{not json", "[1, 2]", '{"x": 1}'])
def test_missing_or_corrupt_file_is_harmless(subs_path, content):
    if content is not None:
        subs_path.write_text(content)
    assert _connect(_boot()) == set()
    _post(kite_ticker.TickerManager(), [[101, "INFY"]])
    assert _connect(_boot()) == {101}


def test_api_reader_publishes_restored_ticks_with_symbol(subs_path, tmp_path):
    """The API restarts too on a deploy: without the names its poller drops
    restored ticks, but has_sym stays False so callers still subscribe."""
    _post(kite_ticker.TickerManager(), [[101, "INFY"]])
    buf = str(tmp_path / "ticks")
    TickBufferWriter(buf).upsert(101, 1500.0, ts_ns=1)

    async def run():
        reader = mmap_ticker.MmapTickReader(buf)
        published = []
        reader._bus.publish_many = published.extend
        reader.start()
        await asyncio.sleep(0.15)
        reader.stop()
        return reader, published

    reader, published = asyncio.run(run())
    assert [(p["sym"], p["ltp"]) for p in published] == [("INFY", 1500.0)]
    assert not reader.has_sym("INFY")


def test_oversized_set_restores_only_the_newest(subs_path, monkeypatch):
    from backend.brokers import ticker_subs_store as store
    monkeypatch.setattr(store, "MAX_TOKENS", 2)
    now = time.time()
    subs_path.write_text(json.dumps(
        {"1": ["A", now - 30], "2": ["B", now - 10], "3": ["C", now - 20]}))
    assert _connect(_boot()) == {2, 3}


def test_api_reader_skips_a_symbol_held_by_two_tokens(subs_path):
    """The file has no exchange: seeding both would publish two prices as one."""
    _post(kite_ticker.TickerManager(), [[1, "INFY"], [2, "INFY"], [3, "TCS"]])
    names = {}
    from backend.brokers.ticker_subs_store import seed_names
    seed_names(names)
    assert names == {3: "TCS"}
