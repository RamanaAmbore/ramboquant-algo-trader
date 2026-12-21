"""Shadow-mode resolver on dev vs prod (2026-12-21).

Covers the navbar's shadow path in `backend/api/routes/execution.py`:
  - dev branch: POST {mode: 'shadow'} resolves to 'shadow' (set_mode is
    NOT mocked for the resolve step — `_get_current_mode` reads the real
    `_CACHE` flags the write just set).
  - dev branch: POST {mode: 'paper'} after shadow clears
    `execution.shadow_mode` and resolves to 'paper'.
  - prod branch (main): POST {mode: 'shadow'} is refused with 403 and
    writes no flag (fail-closed); `_get_current_mode(is_prod=True)` never
    resolves 'shadow' even with a leftover `shadow_mode=true` row.

No broker mocking. Branch is driven the same way test_execution_mode.py
drives it: `_RESOLVED_DEPLOY_BRANCH` + `config` patched in
`backend.shared.helpers.utils`; settings writes go to an in-memory
`_CACHE` dict via patched `set_bool`/`reload_cache`.
"""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from litestar.exceptions import HTTPException

from backend.api.routes.execution import (
    ExecutionController,
    ExecutionModeRequest,
    _get_current_mode,
)


def _inactive_driver():
    drv = MagicMock()
    drv.active = False
    return drv


def _session_for(mode):
    return {
        "mode": mode, "owner": None, "owner_role": None,
        "started_at": "2026-01-01T00:00:00+00:00", "boot_id": "boot-x",
        "_raw_value": f"raw-{mode}-session",
    }


def _fake_settings_store(initial):
    cache = dict(initial)

    async def _set_bool(key, value, *, category=None, description=None):
        cache[key] = "true" if value else "false"

    return cache, AsyncMock(side_effect=_set_bool)


def _dev_patches(cache, set_bool_mock, acquire_result, release_mock=None):
    """Patch context for set_mode() on the dev branch with an in-memory cache."""
    stack = [
        patch("backend.shared.helpers.utils.config", {"deploy_branch": "dev"}),
        patch("backend.shared.helpers.utils._RESOLVED_DEPLOY_BRANCH", "dev"),
        patch("backend.shared.helpers.settings._CACHE", cache),
        patch("backend.shared.helpers.settings.set_bool", new=set_bool_mock),
        patch("backend.shared.helpers.settings.reload_cache", new=AsyncMock()),
        patch("backend.api.routes.execution._stop_drivers", new=AsyncMock()),
        patch("backend.api.routes.execution._maybe_rehydrate_ticker", new=AsyncMock()),
        patch("backend.api.routes.execution.acquire_mode_session",
              new=AsyncMock(return_value=acquire_result)),
        patch("backend.api.routes.execution.release_mode_session",
              new=release_mock or AsyncMock()),
        patch("backend.api.algo.replay.driver.get_replay_driver",
              return_value=_inactive_driver()),
        patch("backend.api.algo.sim.driver.get_driver",
              return_value=_inactive_driver()),
    ]
    return stack


def _enter(stack):
    for p in stack:
        p.start()
    return stack


def _exit(stack):
    for p in reversed(stack):
        p.stop()


async def _post_mode(mode):
    controller = ExecutionController.__new__(ExecutionController)
    return await ExecutionController.set_mode.fn(controller, ExecutionModeRequest(mode=mode))


@pytest.mark.asyncio
async def test_dev_shadow_post_resolves_to_shadow_and_sets_flags():
    cache, set_bool_mock = _fake_settings_store({
        "execution.dev_active": "false",
        "execution.shadow_mode": "false",
        "execution.paper_trading_mode": "true",
    })
    stack = _enter(_dev_patches(cache, set_bool_mock, _session_for("shadow")))
    try:
        resp = await _post_mode("shadow")
    finally:
        _exit(stack)

    assert resp.mode == "shadow"
    assert cache["execution.shadow_mode"] == "true"
    assert cache["execution.paper_trading_mode"] == "false"
    assert cache["execution.dev_active"] == "true"


@pytest.mark.asyncio
async def test_dev_get_current_mode_reads_shadow_from_flags():
    cache = {
        "execution.dev_active": "true",
        "execution.shadow_mode": "true",
        "execution.paper_trading_mode": "false",
    }
    with patch("backend.shared.helpers.settings._CACHE", cache), \
         patch("backend.api.algo.replay.driver.get_replay_driver",
               return_value=_inactive_driver()), \
         patch("backend.api.algo.sim.driver.get_driver",
               return_value=_inactive_driver()):
        assert _get_current_mode(is_prod=False) == "shadow"


@pytest.mark.asyncio
async def test_dev_paper_after_shadow_clears_flag_and_resolves_paper():
    cache, set_bool_mock = _fake_settings_store({
        "execution.dev_active": "true",
        "execution.shadow_mode": "true",
        "execution.paper_trading_mode": "false",
    })
    stack = _enter(_dev_patches(cache, set_bool_mock, _session_for("paper")))
    try:
        resp = await _post_mode("paper")
        assert resp.mode == "paper"
    finally:
        _exit(stack)

    assert cache["execution.shadow_mode"] == "false"
    assert cache["execution.paper_trading_mode"] == "true"


@pytest.mark.asyncio
async def test_prod_refuses_shadow_post_fail_closed_and_writes_nothing():
    cache, set_bool_mock = _fake_settings_store({
        "execution.dev_active": "true",
        "execution.shadow_mode": "false",
    })
    with patch("backend.shared.helpers.utils.config", {"deploy_branch": "main"}), \
         patch("backend.shared.helpers.utils._RESOLVED_DEPLOY_BRANCH", "main"), \
         patch("backend.shared.helpers.settings._CACHE", cache), \
         patch("backend.shared.helpers.settings.set_bool", new=set_bool_mock), \
         patch("backend.api.routes.execution.acquire_mode_session",
               new=AsyncMock()) as acquire_mock:
        with pytest.raises(HTTPException) as exc_info:
            await _post_mode("shadow")

    assert exc_info.value.status_code == 403
    assert "shadow" in str(exc_info.value.detail).lower()
    acquire_mock.assert_not_awaited()
    set_bool_mock.assert_not_awaited()
    assert cache["execution.shadow_mode"] == "false"


def test_prod_get_current_mode_never_resolves_shadow_from_leftover_flag():
    cache = {
        "execution.dev_active": "true",
        "execution.shadow_mode": "true",
        "execution.halt_live_trading": "false",
    }
    with patch("backend.shared.helpers.settings._CACHE", cache), \
         patch("backend.api.algo.replay.driver.get_replay_driver",
               return_value=_inactive_driver()), \
         patch("backend.api.algo.sim.driver.get_driver",
               return_value=_inactive_driver()):
        assert _get_current_mode(is_prod=True) in ("live", "halt")
