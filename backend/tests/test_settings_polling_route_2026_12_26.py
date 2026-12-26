"""#91: trader / partner could not read polling.* and fell back to code defaults."""
from unittest.mock import patch

import pytest

from backend.api.rbac import CAPS
from backend.api.routes.settings_polling import PollingSettingsController
from backend.tests.test_settings_route_wave1_w7 import _make_setting_row, _mock_session_for_rows


def test_guard_admits_trader_and_partner_while_full_list_does_not():
    for role in ("trader", "partner"):
        assert role in CAPS["view_aggregate"]
        assert role not in CAPS["view_settings_readonly"]


def test_registered_on_the_app_and_path():
    from backend.api.app import app
    assert any(r.path.startswith("/api/settings/polling") for r in app.routes)


@pytest.mark.asyncio
async def test_list_polling_returns_polling_rows():
    import backend.api.routes.settings_polling as mod
    rows = [_make_setting_row("polling.slow_ms", "60000", category="polling")]
    controller = PollingSettingsController.__new__(PollingSettingsController)
    with patch.object(mod, "async_session", _mock_session_for_rows(rows)):
        result = await PollingSettingsController.list_polling.fn(controller)
    assert [r.key for r in result] == ["polling.slow_ms"]
