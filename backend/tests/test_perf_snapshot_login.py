"""Perf-snapshot runtime capture: login from secrets.yaml only, no built-in default."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from backend.tests.bg_source import BG_SOURCE


# ---------------------------------------------------------------------------
# Runtime-capture login: secrets.yaml only, no built-in default
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("secrets", [
    {},
    {"playwright_user": "u-sentinel"},
    {"playwright_pass": "p-sentinel"},
    {"playwright_user": "", "playwright_pass": "p-sentinel"},
    {"playwright_user": "u-sentinel", "playwright_pass": "   "},
    {"playwright_user": None, "playwright_pass": None},
])
def test_runtime_credentials_none_unless_both_set(secrets):
    from backend.api.background_tasks.perf_snapshot import _runtime_credentials

    assert _runtime_credentials(secrets) is None


def test_runtime_credentials_returns_configured_pair():
    from backend.api.background_tasks.perf_snapshot import _runtime_credentials

    secrets = {"playwright_user": "u-sentinel", "playwright_pass": "p-sentinel"}
    assert _runtime_credentials(secrets) == ("u-sentinel", "p-sentinel")


def test_runtime_login_has_no_literal_fallback():
    src = BG_SOURCE.read_text(encoding="utf-8")
    assert not re.search(r"""get\(\s*["']playwright_\w+["']\s*(,|\)\s*or)\s*["'][^"']+["']""", src)
    body = src[src.index("async def _run_runtime"):]
    assert body.index("if creds is None") < body.index("create_subprocess_exec")


@pytest.mark.asyncio
async def test_runtime_skipped_with_warning_when_login_missing(monkeypatch):
    """Runtime enabled, one key only: no subprocess, static rows still inserted."""
    import asyncio
    from unittest.mock import AsyncMock, MagicMock

    from backend.api import database
    from backend.api.background_tasks import perf_snapshot as mod
    from backend.api.background_tasks import perf_snapshot_login as login
    from backend.shared.helpers import settings, utils

    monkeypatch.setattr(utils, "secrets", {"playwright_pass": "p-sentinel"})
    monkeypatch.setattr(settings, "get_bool", lambda *a, **k: True)
    monkeypatch.setattr(settings, "get_int", lambda _key, default=0: default)

    session = MagicMock()
    session.__aenter__ = AsyncMock(return_value=session)
    session.__aexit__ = AsyncMock(return_value=False)
    session.execute = AsyncMock()
    session.execute.return_value.scalar_one = MagicMock(return_value=1)
    session.commit = AsyncMock()
    monkeypatch.setattr(database, "async_session", lambda: session)

    # Only the static step may launch a process; fake it with a minimal snapshot.
    launched = []

    async def _fake_exec(*args, **kwargs):
        launched.append(args)
        proc = MagicMock(returncode=0)
        proc.communicate = AsyncMock(return_value=(b"", b""))
        return proc

    monkeypatch.setattr(asyncio, "create_subprocess_exec", _fake_exec)
    monkeypatch.setattr(Path, "glob", lambda self, pattern: [Path("perf_baseline_x.json")])
    monkeypatch.setattr(Path, "stat", lambda self, **k: MagicMock(st_mtime=0))
    monkeypatch.setattr(Path, "exists", lambda self, **k: True)
    monkeypatch.setattr(Path, "read_text", lambda self, **k: "{}")
    monkeypatch.setattr(mod, "_parse_perf_snapshot_rows", lambda snap: [object()])

    # Sleeps: startup delay, wait for 04:00, then the one that ends the loop.
    monkeypatch.setattr(
        asyncio, "sleep", AsyncMock(side_effect=[None, None, asyncio.CancelledError()])
    )
    log = MagicMock()
    monkeypatch.setattr(mod, "logger", log)
    monkeypatch.setattr(login, "logger", log)

    with pytest.raises(asyncio.CancelledError):
        await mod._task_perf_snapshot()

    assert len(launched) == 1 and not any("perf_capture_run.sh" in str(a) for a in launched[0])
    session.add_all.assert_called_once()
    warnings = [str(c) for c in log.warning.call_args_list]
    assert any("playwright_user / playwright_pass not set" in w for w in warnings)
    assert "p-sentinel" not in str(log.mock_calls)
