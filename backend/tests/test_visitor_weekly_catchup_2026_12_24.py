"""GAP-51 (#25): the weekly visitor Telegram goes out once, across retries and restarts."""
from __future__ import annotations

from datetime import date
from unittest.mock import patch

import pytest

from backend.api.background_tasks import ops_tasks, visitor_weekly as vw

SUN = date(2026, 12, 20)   # a Sunday


def _marker(value):
    return patch("backend.shared.helpers.settings.get_string", return_value=value)


@pytest.mark.parametrize("marker,sent", [("", False), ("2026-12-13", False),
                                         ("2026-12-20", True), ("2026-12-27", True)])
def test_already_sent_reads_the_marker(marker, sent):
    with _marker(marker):
        assert vw.already_sent(SUN) is sent


def test_an_unreadable_marker_never_triggers_a_send():
    with patch("backend.shared.helpers.settings.get_string", side_effect=RuntimeError("x")):
        assert vw.already_sent(SUN) is True


@pytest.mark.asyncio
@pytest.mark.parametrize("marker,sends", [("", 1), ("2026-12-20", 0)])
async def test_a_retried_or_restarted_sunday_run_sends_once(marker, sends):
    """The cycle runs the missed Sunday report after a restart; the marker stops a
    second digest."""
    from unittest.mock import AsyncMock
    mark = AsyncMock()
    with _marker(marker), patch.object(vw, "mark_sent", mark), \
         patch("backend.shared.helpers.utils.is_enabled", return_value=True), \
         patch("backend.scripts.visitor_report.arun_daily", AsyncMock(return_value="r.md")), \
         patch("backend.scripts.visitor_report._summary_text", return_value="t"):
        await ops_tasks._visitor_log_once(SUN)
    assert mark.await_count == sends


@pytest.mark.asyncio
async def test_mark_sent_writes_report_day(monkeypatch):
    from unittest.mock import AsyncMock
    monkeypatch.delenv("PYTEST_RUNNING", raising=False)
    setter = AsyncMock()
    with patch("backend.shared.helpers.settings.set_string", setter):
        await vw.mark_sent(SUN)
    assert setter.await_args.args == (vw.MARKER_KEY, "2026-12-20")
