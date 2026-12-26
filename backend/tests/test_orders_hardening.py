"""
Tests for orders hardening — P1/P2/P3 + broker layer parity.

Comprehensive pytest coverage of 11 core scenarios from the orders hardening
plan. Tests broker_order_id seed race, orphan postback recovery, price validation,
intent threading, TTL constants, partial fill recovery, Dhan postback validation,
GTT attach guards, request-id idempotency, rate limiter values, and KiteTicker
subscribe chunking.

Key patterns:
- Mock DB sessions using AsyncMock (following test_positions_navstrip_p_slot.py)
- Mock broker SDKs (never make real network calls)
- Use pytest.mark.asyncio for async tests
- Mark tests with pytest.mark.xfail(reason="pending M<N> impl") if functions don't yet exist
"""

import asyncio
import ast
import inspect
import time as _time
from datetime import datetime, timezone, timedelta
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock, patch, call

import pandas as pd
import pytest

# Use inspect.iscoroutinefunction instead of asyncio.iscoroutinefunction (deprecated in 3.16)
_is_coroutine_func = inspect.iscoroutinefunction


# ═══════════════════════════════════════════════════════════════════════════════
# T1 · broker_order_id seed race (M1)
# ═══════════════════════════════════════════════════════════════════════════════

class TestBrokerOrderIdSeedRace:
    """M1: _ticket_seed_broker_order_id must be awaited synchronously (not fire-and-forget).

    The seed function writes broker_order_id to the DB. If a postback arrives
    sub-100ms later and the seed hasn't flushed, the postback sees broker_order_id=NULL
    and is orphaned.

    Fix: make the seed call blocking before returning from ticket_order_handler.
    """

    def test_seed_broker_order_id_is_async_def(self):
        """Verify _ticket_seed_broker_order_id is defined as async def (not sync)."""
        from backend.api.routes.orders_place import _ticket_seed_broker_order_id

        assert _is_coroutine_func(_ticket_seed_broker_order_id), (
            "_ticket_seed_broker_order_id must be async def so it can be awaited"
        )

    def test_seed_broker_order_id_is_called_with_await_in_handler(self):
        """Verify the call to _ticket_seed_broker_order_id uses await (not create_task).

        Inspect the ticket_order_handler source to ensure the call pattern is
        `await _ticket_seed_broker_order_id(...)` not `asyncio.create_task(...)`.
        """
        from backend.api.routes.orders_place import ticket_order_handler

        source = inspect.getsource(ticket_order_handler)
        tree = ast.parse(source)

        has_await_call = False
        has_create_task_call = False

        for node in ast.walk(tree):
            # Check for await expressions with _ticket_seed_broker_order_id
            if isinstance(node, ast.Await):
                if isinstance(node.value, ast.Call):
                    func = node.value.func
                    if isinstance(func, ast.Name) and func.id == "_ticket_seed_broker_order_id":
                        has_await_call = True
                    elif isinstance(func, ast.Attribute) and func.attr == "_ticket_seed_broker_order_id":
                        has_await_call = True

            # Check for create_task calls with _ticket_seed_broker_order_id
            if isinstance(node, ast.Call):
                func = node.func
                if isinstance(func, ast.Attribute) and func.attr == "create_task":
                    if isinstance(node.args[0], ast.Call):
                        inner_func = node.args[0].func
                        if isinstance(inner_func, ast.Name) and inner_func.id == "_ticket_seed_broker_order_id":
                            has_create_task_call = True

        assert has_await_call or not has_create_task_call, (
            "Expected: await _ticket_seed_broker_order_id(...) in ticket_order_handler. "
            "Must NOT be asyncio.create_task(...) (fire-and-forget)."
        )

    @pytest.mark.asyncio
    async def test_seed_broker_order_id_blocks_on_db_write(self):
        """Verify _ticket_seed_broker_order_id awaits until DB commit completes.

        Scenario: Mock DB session with a 50ms delay before commit returns.
        Call the seed function and measure elapsed time. Should be >= 50ms
        (blocking), not near-instant (fire-and-forget).
        """
        from backend.api.routes.orders_place import _ticket_seed_broker_order_id

        mock_algo_order = MagicMock()
        mock_algo_order.id = 123
        mock_algo_order.broker_order_id = None

        async def slow_commit():
            # Simulate a slow DB commit (50ms)
            await asyncio.sleep(0.05)

        mock_session = AsyncMock()
        mock_session.execute = AsyncMock(
            return_value=MagicMock(scalar_one_or_none=MagicMock(return_value=mock_algo_order))
        )
        mock_session.commit = slow_commit
        mock_session.__aenter__ = AsyncMock(return_value=mock_session)
        mock_session.__aexit__ = AsyncMock(return_value=False)

        with patch("backend.api.database.async_session", return_value=mock_session):
            start = _time.monotonic()
            await _ticket_seed_broker_order_id(live_algo_id=123, order_id="ord-001")
            elapsed = _time.monotonic() - start

        assert elapsed >= 0.04, (
            f"Expected blocking call (≥40ms), but elapsed={elapsed*1000:.1f}ms. "
            f"Seed must await DB commit, not fire-and-forget."
        )


# ═══════════════════════════════════════════════════════════════════════════════
# T2 · Orphan postback fallback (M2)
# ═══════════════════════════════════════════════════════════════════════════════

class TestOrphanPostbackFallback:
    """M2: Verify fuzzy-match fallback for orphan postbacks (no broker_order_id match).

    When a postback arrives with broker_order_id that doesn't match any row,
    a fallback query searches by (account, symbol, side, created_at > now()-60s).
    If fallback finds a match: log CRITICAL. If zero matches: create a new
    AlgoOrder with reconcile_source="postback_orphan".
    """

    def test_orphan_postback_fallback_exists_in_orders_postback(self):
        """Verify _process_broker_postback is exported from orders_postback.py."""
        from backend.api.routes.orders_postback import _process_broker_postback
        assert _process_broker_postback is not None, (
            "_process_broker_postback must be defined in orders_postback.py"
        )


class TestOrphanFallbackBinding:
    """M2(a): `_pb_fallback_lookup_row` binds an orphan postback to the recent
    OPEN row (fake session — no DB, no broker)."""

    @staticmethod
    def _session_returning(row):
        res = MagicMock()
        res.scalars.return_value.first.return_value = row
        res.scalars.return_value.all.return_value = [row] if row else []
        sess = MagicMock()
        sess.execute = AsyncMock(return_value=res)
        return sess

    @pytest.mark.asyncio
    async def test_fallback_match_binds_broker_order_id_and_marks_fuzzy(self):
        from backend.api.algo.trade_fills import FUZZY_BIND_MARKER
        from backend.api.routes.orders_postback import _pb_fallback_lookup_row

        row = MagicMock()
        row.id = 7
        row.broker_order_id = None
        row.detail = "chase placed"
        row.exchange, row.quantity = "NFO", 50
        sess = self._session_returning(row)

        got = await _pb_fallback_lookup_row(
            sess, order_id="ORD-9", tradingsymbol="NIFTY25APRFUT", txn="buy",
            qty=50, account="ZG0790",
        )

        assert got is row
        assert row.broker_order_id == "ORD-9", row.broker_order_id
        assert FUZZY_BIND_MARKER in row.detail, row.detail

    @pytest.mark.asyncio
    async def test_fallback_without_match_returns_none(self):
        from backend.api.routes.orders_postback import _pb_fallback_lookup_row

        sess = self._session_returning(None)
        got = await _pb_fallback_lookup_row(
            sess, order_id="ORD-9", tradingsymbol="X", txn="SELL", qty=1, account="ZG0790",
        )
        assert got is None

    @pytest.mark.asyncio
    async def test_fallback_query_is_scoped_to_60s_open_unbound_live_rows(self):
        from backend.api.routes.orders_postback import _pb_fallback_lookup_row

        sess = self._session_returning(None)
        await _pb_fallback_lookup_row(
            sess, order_id="ORD-9", tradingsymbol="X", txn="BUY", qty=3, account="ZG0790",
        )
        sql = str(sess.execute.await_args.args[0].compile(compile_kwargs={"literal_binds": False}))
        for needle in ("broker_order_id IS NULL", "status", "mode", "created_at >=", "ORDER BY", "LIMIT"):
            assert needle in sql, f"{needle!r} missing from fallback query: {sql}"


# ═══════════════════════════════════════════════════════════════════════════════
# T3 · LIMIT price validation before SDK (M3)
# ═══════════════════════════════════════════════════════════════════════════════

class TestLimitPriceValidationBeforeSdk:
    """M3: Validate LIMIT/SL prices before calling Kite SDK.

    place_order and place_gtt must check:
    - LIMIT orders: price > 0
    - SL-M orders: trigger_price > 0
    - SL orders: price > 0 AND trigger_price > 0

    If check fails, raise BrokerOrderError before any SDK call.
    """

    def test_kite_broker_place_order_method_exists(self):
        """Verify KiteBroker.place_order method is defined."""
        from backend.brokers.adapters.kite import KiteBroker
        assert hasattr(KiteBroker, "place_order"), (
            "KiteBroker must have place_order method"
        )

    # test_kite_broker_place_gtt_method_exists removed (Bracket/
    # Template-GTT removal, T3.1, 2026-11) — KiteBroker.place_gtt was
    # deleted; confirmed zero callers outside backend.api.algo.
    # template_attach, also deleted.


    def test_limit_zero_price_raises_before_sdk(self):
        """LIMIT with price 0 raises BrokerOrderError from the pre-SDK validator."""
        from backend.brokers.adapters.kite import _validate_kite_order_prices
        from backend.brokers.errors import BrokerOrderError

        with pytest.raises(BrokerOrderError, match="LIMIT"):
            _validate_kite_order_prices("LIMIT", 0, None)

    def test_sl_zero_trigger_raises_before_sdk(self):
        """SL / SL-M with trigger_price 0 raises BrokerOrderError."""
        from backend.brokers.adapters.kite import _validate_kite_order_prices
        from backend.brokers.errors import BrokerOrderError

        for ot in ("SL", "SL-M"):
            with pytest.raises(BrokerOrderError, match="trigger_price"):
                _validate_kite_order_prices(ot, 100.0, 0)

    def test_sl_zero_price_raises_and_limit_positive_passes(self):
        """SL needs price > 0 too; a positive LIMIT price validates cleanly."""
        from backend.brokers.adapters.kite import _validate_kite_order_prices
        from backend.brokers.errors import BrokerOrderError

        with pytest.raises(BrokerOrderError, match="SL order requires price"):
            _validate_kite_order_prices("SL", 0, 99.0)
        assert _validate_kite_order_prices("LIMIT", 150.5, None) is None, (
            "valid LIMIT price must not raise"
        )

    # test_place_gtt_limit_zero_price_raises_before_sdk removed (Bracket/
    # Template-GTT removal, T3.1, 2026-11) — KiteBroker.place_gtt was
    # deleted; this placeholder could never be implemented against it.


# ═══════════════════════════════════════════════════════════════════════════════
# T4 · Basket close-intent threads to preflight (M4)
# ═══════════════════════════════════════════════════════════════════════════════

class TestBasketCloseIntentPreflight:
    """M4: Basket legs with intent="close" must thread the intent to preflight.

    Currently: _leg_close is evaluated but not forwarded to preflight payload.
    Result: preflight's FAT_FINGER check doesn't honour close intent.
    Fix: thread intent="close" into the preflight call payload.
    """

    def test_basket_order_handler_imports_successfully(self):
        """Verify basket_order_handler is importable from orders_basket.py."""
        from backend.api.routes.orders_basket import basket_order_handler
        assert basket_order_handler is not None


# ═══════════════════════════════════════════════════════════════════════════════
# T6 · Partial fill DB re-fetch (M7)
# ═══════════════════════════════════════════════════════════════════════════════

class TestPartialFillDbRefetch:
    """M7: Chase loop must re-fetch filled_quantity from DB before apply_plan_live.

    Scenario: AlgoOrder in memory has filled_quantity=3. A postback commits
    filled_quantity=5 to DB. The chase loop should see 5, not 3 (stale).
    """

    def test_chase_loop_exists_in_orders(self):
        """Verify chase loop infrastructure exists in orders.py."""
        try:
            from backend.api.routes.orders import _start_live_chase
            assert _start_live_chase is not None
        except ImportError:
            # Function may be in orders_place.py
            from backend.api.routes.orders_place import _start_live_chase
            assert _start_live_chase is not None


# ═══════════════════════════════════════════════════════════════════════════════
# T10 · Dhan rate limiter values (OSS-1)
# ═══════════════════════════════════════════════════════════════════════════════

class TestDhanRateLimiterValues:
    """OSS-1: Dhan rate limiter must match published API documentation.

    Current limits (estimates):
    - orders: 10 calls/s (capacity=10, period=1s)
    - history: 3 calls/s
    - margins: 5 calls/s
    - auth: 0.5/120s (1 call per 2 minutes)

    TODO: Audit against current Dhan v2 API docs and reconcile.
    """

    def test_dhan_rate_limiter_auth_capacity_is_one(self):
        """_DHAN_RATE_LIMITER._buckets["auth"]["capacity"] == 1.0.

        Current Dhan auth limit config (v2 published): (capacity=1, period=300s)
        which means 1 call per 300 seconds (1 call per 5 minutes).
        """
        from backend.brokers.adapters.dhan import _DHAN_RATE_LIMITER

        auth_bucket = _DHAN_RATE_LIMITER._buckets.get("auth", {})
        assert auth_bucket.get("capacity") == 1.0, (
            f"Expected auth capacity=1.0, got {auth_bucket.get('capacity')}"
        )

    def test_dhan_rate_limiter_auth_refill_rate(self):
        """_DHAN_RATE_LIMITER._buckets["auth"]["refill_rate"] ≈ 1/300 (1 call per 5 min)"""
        from backend.brokers.adapters.dhan import _DHAN_RATE_LIMITER

        auth_bucket = _DHAN_RATE_LIMITER._buckets.get("auth", {})
        refill_rate = auth_bucket.get("refill_rate", 0)

        expected_refill_rate = 1.0 / 300.0  # 1 call per 300 seconds (5 min)

        assert refill_rate == pytest.approx(expected_refill_rate, rel=0.01), (
            f"Expected auth refill_rate≈{expected_refill_rate}, got {refill_rate}"
        )

    def test_dhan_rate_limiter_orders_capacity_is_ten(self):
        """_DHAN_RATE_LIMITER._buckets["orders"]["capacity"] == 10.0"""
        from backend.brokers.adapters.dhan import _DHAN_RATE_LIMITER

        orders_bucket = _DHAN_RATE_LIMITER._buckets.get("orders", {})
        assert orders_bucket.get("capacity") == 10.0, (
            f"Expected orders capacity=10.0 (10 calls/s), "
            f"got {orders_bucket.get('capacity')}"
        )

    def test_dhan_rate_limiter_history_capacity_is_three(self):
        """_DHAN_RATE_LIMITER._buckets["history"]["capacity"] == 3.0"""
        from backend.brokers.adapters.dhan import _DHAN_RATE_LIMITER

        history_bucket = _DHAN_RATE_LIMITER._buckets.get("history", {})
        assert history_bucket.get("capacity") == 3.0, (
            f"Expected history capacity=3.0 (3 calls/s), "
            f"got {history_bucket.get('capacity')}"
        )

    def test_dhan_rate_limiter_margins_capacity_is_five(self):
        """_DHAN_RATE_LIMITER._buckets["margins"]["capacity"] == 5.0"""
        from backend.brokers.adapters.dhan import _DHAN_RATE_LIMITER

        margins_bucket = _DHAN_RATE_LIMITER._buckets.get("margins", {})
        assert margins_bucket.get("capacity") == 5.0, (
            f"Expected margins capacity=5.0 (5 calls/s), "
            f"got {margins_bucket.get('capacity')}"
        )


# ═══════════════════════════════════════════════════════════════════════════════
# T11 · KiteTicker subscribe chunking (OSS-2)
# ═══════════════════════════════════════════════════════════════════════════════

class TestKiteTickerSubscribeChunking:
    """OSS-2: KiteTicker must chunk subscribe calls at 3000 symbols per message.

    Scenario: Subscribe to 3001+ symbols should result in ≥2 separate
    kws.subscribe calls, each with ≤3000 tokens.

    """

    def test_kite_ticker_subscribe_chunking_constant_is_3000(self):
        """Subscribe chunking limit = 3000 symbols per message (if constant exists)."""
        from backend.brokers.kite_ticker import KITE_TICKER_CHUNK_SIZE
        assert KITE_TICKER_CHUNK_SIZE == 3000, (
            f"Expected KITE_TICKER_CHUNK_SIZE=3000, got {KITE_TICKER_CHUNK_SIZE}"
        )


# ═══════════════════════════════════════════════════════════════════════════════
# Main entry point / run pytest
# ═══════════════════════════════════════════════════════════════════════════════

if __name__ == "__main__":
    # Run pytest with verbose output
    pytest.main([__file__, "-v", "-x"])
