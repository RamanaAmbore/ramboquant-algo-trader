"""#31: a deterministic digest dated today must not end the AI attempts."""
from __future__ import annotations

from datetime import datetime
from unittest.mock import AsyncMock

import backend.api.background_tasks.market_content as mc


def _patch(monkeypatch, hour, by):
    monkeypatch.setattr(mc, "timestamp_indian", lambda: datetime(2026, 12, 24, hour, 30))
    monkeypatch.setattr("backend.api.background_tasks.claude_market.timestamp_indian",
                        lambda: datetime(2026, 12, 24, hour, 30))
    monkeypatch.setattr(mc, "_market_needs_refresh_today", AsyncMock(return_value=False))
    monkeypatch.setattr(mc, "_market_row_today_info", AsyncMock(return_value=(True, by)))
    monkeypatch.setattr(mc, "claude_gate_active", AsyncMock(return_value=False))
    gem = AsyncMock(return_value=True)
    monkeypatch.setattr(mc, "_perform_market_refresh_once", gem)
    return gem


async def test_digest_row_before_deadline_still_attempts_gemini(monkeypatch):
    gem = _patch(monkeypatch, 5, "digest")
    assert await mc._dc_market_step(False) == (True, False)
    gem.assert_awaited_once()


async def test_digest_row_failed_attempt_is_not_done(monkeypatch):
    gem = _patch(monkeypatch, 6, "digest")
    gem.return_value = False
    monkeypatch.setattr(mc, "_daily_content_note_quota_failure", AsyncMock(return_value=False))
    assert await mc._dc_market_step(False) == (False, False)


async def test_digest_row_at_giveup_stays_done_without_attempt(monkeypatch):
    gem = _patch(monkeypatch, 8, "digest")
    assert await mc._dc_market_step(False) == (True, False)
    gem.assert_not_called()


async def test_ai_row_today_is_done_without_attempt(monkeypatch):
    gem = _patch(monkeypatch, 5, "ai")
    assert await mc._dc_market_step(False) == (True, False)
    gem.assert_not_called()
