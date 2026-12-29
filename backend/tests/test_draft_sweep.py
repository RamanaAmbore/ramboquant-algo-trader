"""
Item 2 (2026-10-22) — sweep unpromoted draft positions at the next
market-open 08:00 IST cycle.

Drafts (`AlgoOrder` rows, `mode='draft'`, `status='OPEN'`) have no
lifecycle today — nothing expires them. A draft's whole premise is "what
if I enter *now*": its `avg_cost` is frozen at creation-time LTP, so a
day-old draft no longer answers that question. `_sweep_stale_drafts()` /
`_run_draft_sweep()` (the market cycle's `draft_sweep` task) auto-clear any draft
surviving to the next 08:00 IST trading-day boundary after its creation.

Does NOT mock broker API calls — uses a real in-process SQLite
`algo_orders` table (the real `AlgoOrder` model has no JSONB columns, so
it compiles cleanly on SQLite) instead of a DB mock, so the sweep's own
WHERE clause (mode/status/created_at) is exercised for real.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from unittest.mock import AsyncMock, patch

import pytest
import pytest_asyncio

pytestmark = pytest.mark.asyncio

IST = ZoneInfo("Asia/Kolkata")


@pytest_asyncio.fixture
async def sqlite_session_factory():
    """Async session factory backed by an in-process SQLite DB, seeded
    with the real `algo_orders` table only (AlgoOrder has no JSONB
    columns so it compiles cleanly on SQLite)."""
    from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker, AsyncSession
    from backend.api.models import AlgoOrder

    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(AlgoOrder.__table__.create)

    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    yield factory
    await engine.dispose()


async def _insert_order(factory, **overrides) -> int:
    from backend.api.models import AlgoOrder

    defaults = dict(
        account="ZG0790", symbol="GOLD26OCT142000PE", exchange="MCX",
        transaction_type="BUY", quantity=10, product="NRML",
        status="OPEN", mode="draft",
        created_at=datetime.now(timezone.utc),
    )
    defaults.update(overrides)
    async with factory() as s:
        row = AlgoOrder(**defaults)
        s.add(row)
        await s.commit()
        await s.refresh(row)
        return row.id


class TestSweepStaleDrafts:
    async def test_draft_before_cutoff_is_swept(self, sqlite_session_factory):
        from backend.api.background import _sweep_stale_drafts

        cutoff = datetime(2026, 10, 22, 8, 0, tzinfo=IST)
        old_created = cutoff - timedelta(hours=2)
        draft_id = await _insert_order(sqlite_session_factory, created_at=old_created)

        with patch("backend.api.database.async_session", sqlite_session_factory), \
             patch("backend.api.helpers.exchange_clock.settlement_cutoff_for", AsyncMock(return_value=cutoff)):
            n = await _sweep_stale_drafts()

        assert n == 1
        async with sqlite_session_factory() as s:
            from sqlalchemy import select
            from backend.api.models import AlgoOrder
            remaining = (await s.execute(select(AlgoOrder).where(AlgoOrder.id == draft_id))).scalar_one_or_none()
        assert remaining is None

    async def test_draft_created_after_cutoff_survives(self, sqlite_session_factory):
        from backend.api.background import _sweep_stale_drafts

        cutoff = datetime(2026, 10, 22, 8, 0, tzinfo=IST)
        new_created = cutoff + timedelta(hours=2)
        draft_id = await _insert_order(sqlite_session_factory, created_at=new_created)

        with patch("backend.api.database.async_session", sqlite_session_factory), \
             patch("backend.api.helpers.exchange_clock.settlement_cutoff_for", AsyncMock(return_value=cutoff)):
            n = await _sweep_stale_drafts()

        assert n == 0
        async with sqlite_session_factory() as s:
            from sqlalchemy import select
            from backend.api.models import AlgoOrder
            remaining = (await s.execute(select(AlgoOrder).where(AlgoOrder.id == draft_id))).scalar_one_or_none()
        assert remaining is not None

    async def test_non_draft_row_never_touched_regardless_of_age(self, sqlite_session_factory):
        """A live/paper AlgoOrder row, however old, must survive the sweep
        unconditionally — the WHERE clause AND `_draft_delete_by_id`'s own
        guard both gate on mode=='draft'."""
        from backend.api.background import _sweep_stale_drafts

        cutoff = datetime(2026, 10, 22, 8, 0, tzinfo=IST)
        ancient = cutoff - timedelta(days=30)
        live_id = await _insert_order(
            sqlite_session_factory, mode="live", status="OPEN", created_at=ancient,
        )
        filled_draft_id = await _insert_order(
            sqlite_session_factory, mode="draft", status="FILLED", created_at=ancient,
        )

        with patch("backend.api.database.async_session", sqlite_session_factory), \
             patch("backend.api.helpers.exchange_clock.settlement_cutoff_for", AsyncMock(return_value=cutoff)):
            n = await _sweep_stale_drafts()

        # Neither row matches mode='draft' AND status='OPEN' together.
        assert n == 0
        async with sqlite_session_factory() as s:
            from sqlalchemy import select
            from backend.api.models import AlgoOrder
            live_row = (await s.execute(select(AlgoOrder).where(AlgoOrder.id == live_id))).scalar_one_or_none()
            draft_row = (await s.execute(select(AlgoOrder).where(AlgoOrder.id == filled_draft_id))).scalar_one_or_none()
        assert live_row is not None
        assert draft_row is not None

    async def test_query_failure_raises_so_it_is_not_recorded_as_done(self):
        from backend.api.background import _sweep_stale_drafts

        cutoff = datetime(2026, 10, 22, 8, 0, tzinfo=IST)
        broken_session = AsyncMock()
        broken_session.__aenter__ = AsyncMock(side_effect=RuntimeError("db down"))
        with patch("backend.api.database.async_session", return_value=broken_session), \
             patch("backend.api.helpers.exchange_clock.settlement_cutoff_for", AsyncMock(return_value=cutoff)):
            with pytest.raises(RuntimeError):
                await _sweep_stale_drafts()


class TestDraftSweepRun:
    """`_run_draft_sweep`, the body of the cycle's `draft_sweep` task. Which days and what
    time: `test_market_cycle_open_characterisation_2026_12_29.py`."""

    async def test_a_failing_sweep_raises_so_the_run_is_recorded_as_failed(self):
        from backend.api.background import _run_draft_sweep

        with patch("backend.api.background._sweep_stale_drafts",
                   AsyncMock(side_effect=RuntimeError("db down"))):
            with pytest.raises(RuntimeError):
                await _run_draft_sweep()

    async def test_notifies_only_when_drafts_cleared(self):
        """2026-11 alert-agent audit fix — this no longer calls
        `alert_utils._send_telegram_info()` directly (that was a
        parallel notification pipeline outside `event_agents.py`'s
        control). It now logs ONE tagged record through the module's
        own `logger`, carrying `alert_event='draft_sweep'` so the new
        seeded `draft-sweep-alert` agent (event_agents.py) can pick it
        up and dispatch it on the `telegram_info` channel — see
        `alert_routing._PER_SLUG_OVERRIDES['draft-sweep-alert']`."""
        from backend.api.background import _run_draft_sweep

        with patch("backend.api.background._sweep_stale_drafts", AsyncMock(return_value=3)), \
             patch("backend.shared.helpers.alert_utils._send_telegram_info") as mock_tg, \
             patch("backend.api.background.logger") as mock_logger:
            await _run_draft_sweep()

        # No direct-send bypass remains.
        mock_tg.assert_not_called()

        info_calls = [
            c for c in mock_logger.info.call_args_list
            if c.kwargs.get("extra", {}).get("alert_event") == "draft_sweep"
        ]
        assert len(info_calls) == 1
        extra = info_calls[0].kwargs["extra"]
        assert "alert" in extra["tags"]
        assert extra["source_type"] == "process"
        assert extra["source_name"] == "Draft sweep"
        assert "3" in extra["body"]

    async def test_no_notify_when_nothing_swept(self):
        from backend.api.background import _run_draft_sweep

        with patch("backend.api.background._sweep_stale_drafts", AsyncMock(return_value=0)), \
             patch("backend.shared.helpers.alert_utils._send_telegram_info") as mock_tg, \
             patch("backend.api.background.logger") as mock_logger:
            await _run_draft_sweep()
        mock_tg.assert_not_called()
        info_calls = [
            c for c in mock_logger.info.call_args_list
            if c.kwargs.get("extra", {}).get("alert_event") == "draft_sweep"
        ]
        assert len(info_calls) == 0
