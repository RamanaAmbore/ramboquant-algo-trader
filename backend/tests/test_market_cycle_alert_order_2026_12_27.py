"""Once-a-day alerts are logged BEFORE their marker is written: a death between the two
repeats the alert after the restart instead of losing it."""
import asyncio
import logging
from unittest.mock import AsyncMock, patch

import pytest

from backend.api.background_tasks import market_backup_alert as ba
from backend.shared.helpers import genai_backup_diag as diag

pytestmark = pytest.mark.asyncio


async def test_backup_alert_is_logged_before_its_marker(caplog):
    caplog.set_level(logging.CRITICAL)
    with patch.object(diag, "last_backup_failure", return_value=next(iter(diag.ACTIONABLE))), \
         patch("backend.shared.helpers.settings.get_string", lambda k, d="": d), \
         patch("backend.shared.helpers.settings.set_string",
               AsyncMock(side_effect=asyncio.CancelledError())), \
         patch.object(ba.logger, "critical") as critical:
        with pytest.raises(asyncio.CancelledError):
            await ba.maybe_alert_backup_failure()
    critical.assert_called_once()
