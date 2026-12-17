"""Audit batch P2/P3 — rate limiter reservation, registry cool-off + Kite-only
instruments chain, mmap forward non-blocking, tick-buffer schema check,
shared conn-client frame builder.
"""
from __future__ import annotations

import asyncio
import struct
import threading
import time
from unittest.mock import AsyncMock, MagicMock, patch

import pandas as pd
import pytest

from backend.brokers.errors import BrokerRateLimitError
from backend.brokers.rate_limiter import TokenBucketLimiter


# ── (10) rate limiter: reserve under the lock ─────────────────────────────


class TestRateLimiterReservation:
    def test_concurrent_waiters_get_distinct_wake_times(self):
        sleeps: list[float] = []
        lock = threading.Lock()

        def fake_sleep(s):
            with lock:
                sleeps.append(s)

        with patch("backend.brokers.rate_limiter.time.sleep", side_effect=fake_sleep), \
                patch("backend.brokers.rate_limiter.time.monotonic", return_value=100.0):
            lim = TokenBucketLimiter({"g": (1, 1.0)})   # 1 token, refills 1/s
            for _ in range(4):
                lim.throttle("g")
        # 1st call uses the full bucket (no sleep); each later waiter queues
        # behind the previous reservation: strictly increasing waits.
        assert len(sleeps) == 3
        assert sleeps == sorted(sleeps) and len(set(sleeps)) == 3
        assert sleeps[0] == pytest.approx(1.1)
        assert sleeps[1] == pytest.approx(2.2)
        assert sleeps[2] == pytest.approx(3.3)

    def test_available_token_does_not_sleep(self):
        lim = TokenBucketLimiter({"g": (5, 1.0)})
        with patch("backend.brokers.rate_limiter.time.sleep") as sl:
            for _ in range(5):
                lim.throttle("g")
        sl.assert_not_called()

    def test_refill_repays_debt(self):
        t = {"now": 0.0}
        with patch("backend.brokers.rate_limiter.time.sleep"), \
                patch("backend.brokers.rate_limiter.time.monotonic", side_effect=lambda: t["now"]):
            lim = TokenBucketLimiter({"g": (1, 1.0)})
            lim.throttle("g"); lim.throttle("g")        # second reserves a debt
            t["now"] = 10.0
            with patch("backend.brokers.rate_limiter.time.sleep") as sl:
                lim.throttle("g")                        # debt long repaid
            sl.assert_not_called()

    def test_unknown_and_zero_rate_groups_are_noops(self):
        lim = TokenBucketLimiter({"z": (3, 0)})
        with patch("backend.brokers.rate_limiter.time.sleep") as sl:
            lim.throttle("nope")
            lim.throttle("z")
        sl.assert_not_called()

    def test_real_threads_do_not_all_wake_together(self):
        lim = TokenBucketLimiter({"g": (5, 0.5)})    # capacity 5, 10 tokens/s
        stamps: list[float] = []

        def work():
            lim.throttle("g")
            stamps.append(time.monotonic())

        ts = [threading.Thread(target=work) for _ in range(8)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        stamps.sort()
        # 5 free, 3 queued: the queued ones are spread out, not simultaneous.
        assert stamps[-1] - stamps[4] > 0.15


# ── (11)/(20) registry ────────────────────────────────────────────────────


def _fake_broker(broker_id, account, behaviour):
    b = MagicMock()
    b.broker_id = broker_id
    b.account = account
    b._conn = None
    b.instruments = MagicMock(side_effect=behaviour) if callable(behaviour) else \
        MagicMock(return_value=behaviour)
    b.ltp = MagicMock(side_effect=behaviour) if callable(behaviour) else \
        MagicMock(return_value=behaviour)
    return b


class TestRegistryRateLimit:
    def test_typed_rate_limit_error_marks_cooloff(self):
        from backend.brokers import registry as reg
        def boom(*a, **k):
            raise BrokerRateLimitError("slow down", broker="zerodha_kite")
        pb = reg.PriceBroker([_fake_broker("zerodha_kite", "A", boom),
                              _fake_broker("dhan", "D", {"NSE:X": {"last_price": 1.0}})])
        with patch.object(reg, "_mark_rate_limited") as mark, \
                patch.object(reg, "_is_rate_limited", return_value=False):
            pb.ltp(["NSE:X"])
        mark.assert_called_once_with("zerodha_kite/A")

    def test_legacy_text_match_still_works(self):
        from backend.brokers import registry as reg
        def boom(*a, **k):
            raise RuntimeError("Too Many Requests")
        pb = reg.PriceBroker([_fake_broker("zerodha_kite", "A", boom),
                              _fake_broker("dhan", "D", {"NSE:X": {"last_price": 1.0}})])
        with patch.object(reg, "_mark_rate_limited") as mark, \
                patch.object(reg, "_is_rate_limited", return_value=False):
            pb.ltp(["NSE:X"])
        mark.assert_called_once()

    def test_other_errors_do_not_mark(self):
        from backend.brokers import registry as reg
        def boom(*a, **k):
            raise RuntimeError("boom")
        pb = reg.PriceBroker([_fake_broker("zerodha_kite", "A", boom),
                              _fake_broker("dhan", "D", {"NSE:X": {"last_price": 1.0}})])
        with patch.object(reg, "_mark_rate_limited") as mark, \
                patch.object(reg, "_is_rate_limited", return_value=False):
            pb.ltp(["NSE:X"])
        mark.assert_not_called()


class TestInstrumentsKiteOnly:
    ROW = [{"tradingsymbol": "X", "instrument_type": "EQ", "name": "X", "expiry": ""}]

    def _ok(self, reg):
        return patch.object(reg, "_instruments_has_kite_shape", return_value=True)

    def test_dhan_never_called_when_kite_present(self):
        from backend.brokers import registry as reg
        dhan = _fake_broker("dhan", "D", self.ROW)
        kite = _fake_broker("zerodha_kite", "K", self.ROW)
        pb = reg.PriceBroker([dhan, kite])
        with patch.object(reg, "_is_rate_limited", return_value=False):
            assert pb.instruments("NSE") == self.ROW
        dhan.instruments.assert_not_called()
        kite.instruments.assert_called_once_with("NSE")

    def test_falls_back_to_full_chain_when_no_kite(self):
        from backend.brokers import registry as reg
        dhan = _fake_broker("dhan", "D", self.ROW)
        pb = reg.PriceBroker([dhan])
        with patch.object(reg, "_is_rate_limited", return_value=False):
            pb.instruments("NSE")
        dhan.instruments.assert_called_once()

    def test_ltp_chain_still_walks_all_brokers(self):
        from backend.brokers import registry as reg
        dhan = _fake_broker("dhan", "D", {})
        kite = _fake_broker("zerodha_kite", "K", {"NSE:X": {"last_price": 2.0}})
        pb = reg.PriceBroker([dhan, kite])
        with patch.object(reg, "_is_rate_limited", return_value=False):
            assert pb.ltp(["NSE:X"])["NSE:X"]["last_price"] == 2.0
        dhan.ltp.assert_called_once()


# ── (8) mmap forward must not block a coroutine ───────────────────────────


class TestMmapForwardNonBlocking:
    def _reader(self):
        from backend.brokers.mmap_ticker import MmapTickReader
        r = MmapTickReader.__new__(MmapTickReader)
        r._token_to_sym, r._sym_to_token = {}, {}
        return r

    def test_sync_caller_uses_short_timeout(self):
        r = self._reader()
        with patch("backend.brokers.client.sync._get_client") as gc:
            r.subscribe_with_sym([(1, "AAA")])
        to = gc.return_value.post.call_args.kwargs["timeout"]
        assert to.read == 2.0 and to.connect == 0.5
        assert r.get_token_for_sym("AAA") == 1

    def test_coroutine_caller_is_not_blocked(self):
        r = self._reader()
        gate = threading.Event()
        started = threading.Event()

        def slow_post(*a, **k):
            started.set()
            gate.wait(5)

        async def go():
            with patch("backend.brokers.client.sync._get_client") as gc:
                gc.return_value.post.side_effect = slow_post
                t0 = time.monotonic()
                r.subscribe_with_sym([(2, "BBB")])
                elapsed = time.monotonic() - t0
                assert started.wait(2)
                gate.set()
                return elapsed

        assert asyncio.run(go()) < 0.5   # returned while the POST was still blocked

    def test_coroutine_forwards_share_one_worker_thread(self):
        r = self._reader()
        names: set[str] = set()

        def record(*a, **k):
            names.add(threading.current_thread().name)

        async def go():
            with patch("backend.brokers.client.sync._get_client") as gc:
                gc.return_value.post.side_effect = record
                for i in range(5):
                    r.subscribe_with_sym([(100 + i, f"S{i}")])
                for _ in range(100):
                    if gc.return_value.post.call_count == 5:
                        break
                    await asyncio.sleep(0.02)
                assert gc.return_value.post.call_count == 5

        asyncio.run(go())
        assert len(names) == 1 and next(iter(names)).startswith("mmap-subscribe-forward")

    def test_failure_backs_off(self):
        r = self._reader()
        with patch("backend.brokers.client.sync._get_client") as gc:
            gc.return_value.post.side_effect = OSError("down")
            r.subscribe_with_sym([(3, "CCC")])
            r.subscribe_with_sym([(4, "DDD")])     # within the back-off window
        assert gc.return_value.post.call_count == 1
        # local caches still updated for both
        assert r.get_token_for_sym("DDD") == 4

    def test_status_uses_short_timeout_and_backs_off(self):
        r = self._reader()
        r._reader = None
        with patch("backend.brokers.client.sync._get_client") as gc, \
                patch.object(r, "_open_reader", return_value=None):
            gc.return_value.get.side_effect = OSError("down")
            assert r.status()["started"] is False
            assert r.status()["started"] is False
        assert gc.return_value.get.call_count == 1
        assert gc.return_value.get.call_args.kwargs["timeout"].read == 2.0

    def test_status_ok_path(self):
        r = self._reader()
        with patch("backend.brokers.client.sync._get_client") as gc:
            gc.return_value.get.return_value.json.return_value = {"ok": True, "status": {"x": 1}}
            assert r.status() == {"x": 1}

    def test_async_variant_uses_async_client(self):
        r = self._reader()
        client = MagicMock()
        client.post = AsyncMock()
        with patch("backend.brokers.client.transport.get_client", return_value=client):
            asyncio.run(r.subscribe_with_sym_async([(5, "EEE"), (6, "")]))
        client.post.assert_awaited_once()
        assert client.post.call_args.kwargs["json"] == {"pairs": [[5, "EEE"], [6, ""]]}
        assert r.get_token_for_sym("EEE") == 5

    def test_async_variant_swallows_transport_errors(self):
        r = self._reader()
        client = MagicMock()
        client.post = AsyncMock(side_effect=OSError("down"))
        with patch("backend.brokers.client.transport.get_client", return_value=client):
            asyncio.run(r.subscribe_with_sym_async([(7, "FFF")]))
            asyncio.run(r.subscribe_with_sym_async([]))
        assert r.get_token_for_sym("FFF") == 7


# ── (18) tick buffer header validation ────────────────────────────────────


class TestTickBufferSchemaCheck:
    def test_matching_header_opens(self, tmp_path):
        from backend.brokers.tick_buffer import TickBufferReader, TickBufferWriter
        p = str(tmp_path / "t")
        w = TickBufferWriter(p, max_slots=64)
        w.upsert(5, 10.0, ts_ns=1)
        r = TickBufferReader(p, max_slots=64)
        assert r.get_ltp(5) == 10.0
        r.close(); w.close()

    def test_schema_version_mismatch_refused(self, tmp_path):
        from backend.brokers import tick_buffer as tb
        p = str(tmp_path / "t")
        w = tb.TickBufferWriter(p, max_slots=64)
        struct.pack_into(tb._HEADER_FMT, w._mm, 0, 0, 0, 64, 0, tb.SCHEMA_VERSION + 1)
        with pytest.raises(tb.TickBufferSchemaMismatch):
            tb.TickBufferReader(p, max_slots=64)
        w.close()

    def test_max_slots_mismatch_refused(self, tmp_path):
        from backend.brokers import tick_buffer as tb
        p = str(tmp_path / "t")
        w = tb.TickBufferWriter(p, max_slots=64)
        w.close()
        # writer laid out 64 slots, reader built for 32 (file is big enough to map)
        with pytest.raises(tb.TickBufferSchemaMismatch):
            tb.TickBufferReader(p, max_slots=32)

    def test_writer_with_fewer_slots_than_reader_is_a_mismatch_not_valueerror(self, tmp_path):
        from backend.brokers import tick_buffer as tb
        p = str(tmp_path / "t")
        w = tb.TickBufferWriter(p, max_slots=32)      # file shorter than a 64-slot reader needs
        w.close()
        tb._MISMATCH_LOGGED.clear()
        with pytest.raises(tb.TickBufferSchemaMismatch):
            tb.TickBufferReader(p, max_slots=64)

    def test_tiny_or_blank_file_is_not_ready(self, tmp_path):
        from backend.brokers import tick_buffer as tb
        p = tmp_path / "t"
        p.write_bytes(b"")
        with pytest.raises(FileNotFoundError):
            tb.TickBufferReader(str(p), max_slots=64)
        p.write_bytes(b"\x00" * 100)
        with pytest.raises(FileNotFoundError):
            tb.TickBufferReader(str(p), max_slots=64)

    def test_unstamped_header_is_not_ready_not_mismatch(self, tmp_path):
        from backend.brokers import tick_buffer as tb
        p = tmp_path / "t"
        p.write_bytes(b"\x00" * tb._buffer_size(64))
        with pytest.raises(FileNotFoundError):            # "writer not up yet" family
            tb.TickBufferReader(str(p), max_slots=64)

    def test_mismatch_logged_once(self, tmp_path):
        from backend.brokers import tick_buffer as tb
        p = str(tmp_path / "t")
        w = tb.TickBufferWriter(p, max_slots=64)
        w.close()
        tb._MISMATCH_LOGGED.clear()
        with patch.object(tb.logger, "error") as err, patch.object(tb.logger, "debug") as dbg:
            for _ in range(3):
                with pytest.raises(tb.TickBufferSchemaMismatch):
                    tb.TickBufferReader(p, max_slots=32)
        assert err.call_count == 1 and dbg.call_count == 2

    def test_mmap_reader_treats_mismatch_as_not_open(self, tmp_path):
        from backend.brokers import tick_buffer as tb
        from backend.brokers.mmap_ticker import MmapTickReader
        p = str(tmp_path / "t")
        w = tb.TickBufferWriter(p, max_slots=64)
        w.close()
        r = MmapTickReader(path=p)              # default reader expects 4096 slots
        assert r._open_reader() is None


# ── (15) the async facade shares the sync frame builder ───────────────────


class TestSharedFrameBuilder:
    def _payload(self, **kw):
        from backend.brokers.service.schemas import InternalPerAccountResp
        return InternalPerAccountResp(**kw)

    def test_async_facade_flags_degraded_response(self):
        from backend.brokers.client import api
        import msgspec
        body = msgspec.json.encode({"accounts": [], "errors": ["one account blew up"]})
        resp = MagicMock(content=body)
        client = MagicMock()
        client.get = AsyncMock(return_value=resp)
        with patch.object(api, "get_client", return_value=client):
            out = asyncio.run(api.fetch_holdings())
        assert len(out) == 1 and out[0].attrs.get("fetch_failed") is True

    def test_async_facade_carries_account_and_stale_attrs(self):
        from backend.brokers.client import api
        import msgspec
        body = msgspec.json.encode({"accounts": [
            {"account": "ZG1", "ok": True, "rows": [{"a": 1}], "stale": True, "stale_since": 12.0},
            {"account": "ZG2", "ok": False, "rows": []},
        ], "errors": []})
        client = MagicMock()
        client.get = AsyncMock(return_value=MagicMock(content=body))
        with patch.object(api, "get_client", return_value=client):
            out = asyncio.run(api.fetch_positions())
        assert out[0].attrs["account"] == "ZG1" and out[0].attrs["stale"] is True
        assert out[0].attrs["stale_since"] == 12.0 and len(out[0]) == 1
        assert out[1].attrs["fetch_failed"] is True

    def test_empty_accounts_without_errors_is_not_a_failure(self):
        from backend.brokers.client.sync import frames_from_payload
        out = frames_from_payload("/x", MagicMock(errors=[], accounts=[]), "t")
        assert out == []
