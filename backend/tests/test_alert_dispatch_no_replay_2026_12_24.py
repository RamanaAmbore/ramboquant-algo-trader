"""GAP-45 (#25): event-agent dispatch is driven only by freshly drained
in-memory log rows. Nothing reads log_events / app_messages back after a
restart, and a failed insert drops the batch rather than re-queueing it, so no
alert can be dispatched twice by a replay. These tests pin that contract."""
from __future__ import annotations

import ast
import pathlib
from unittest.mock import AsyncMock, patch

import pytest

from backend.shared.helpers import log_store


def _row(n):
    return {"ts": None, "level": "WARNING", "message": f"m{n}", "extra": {}}


@pytest.mark.asyncio
async def test_each_drained_row_is_dispatched_once_even_when_insert_fails():
    handler = log_store.LogStoreHandler()
    for i in range(3):
        handler._alerts.put_nowait(_row(i))
    dispatch = AsyncMock()
    with patch.object(log_store, "insert_rows", AsyncMock(side_effect=RuntimeError("db down"))):
        assert await log_store.flush_once(handler, dispatch=dispatch) == 0
        # a second flush must not see the failed batch again
        assert await log_store.flush_once(handler, dispatch=dispatch) == 0
    assert dispatch.await_count == 1
    assert len(dispatch.await_args.args[0]) == 3
    assert handler.dropped == 3
    assert not handler.pending()


def test_dispatch_module_never_reads_log_events_back():
    """event_agents / log_store must not SELECT from LogEvent (no restart replay)."""
    for rel in ("backend/api/algo/event_agents.py", "backend/shared/helpers/log_store.py"):
        tree = ast.parse((pathlib.Path(__file__).resolve().parents[2] / rel).read_text())
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "select":
                for a in node.args:
                    assert getattr(a, "id", "") != "LogEvent", f"{rel} reads LogEvent back"
