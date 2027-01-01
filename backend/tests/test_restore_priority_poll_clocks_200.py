"""#200: restore-priority lets both Dhan poll clocks (book and margins) run on
the next cycle, in the process that owns them."""
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.api.routes import brokers
from backend.brokers import broker_apis

ACCT = "TEST001"


async def _restore(conn_service: bool):
    session = AsyncMock()
    session.__aenter__.return_value = session
    session.execute.return_value = MagicMock()
    remote = AsyncMock()
    with patch.object(brokers, "shared_async_session", return_value=session), \
         patch.object(brokers, "_to_info"), patch.object(brokers, "_loaded_accounts", return_value=[]), \
         patch.object(broker_apis, "set_dhan_priority_cache"), \
         patch.object(broker_apis, "_use_conn_service", return_value=conn_service), \
         patch("backend.brokers.client.api.dhan_poll_reset_remote", remote):
        await brokers.BrokersController.restore_priority.fn(None, ACCT)
    return remote


@pytest.mark.asyncio
async def test_local_process_clears_both_clocks():
    clocks = (broker_apis._dhan_next_poll, broker_apis._dhan_margins_next_poll)
    for clock in clocks:
        clock[ACCT], clock["OTHER"] = 1e12, 1e12
    try:
        remote = await _restore(False)
        assert all(ACCT not in c and "OTHER" in c for c in clocks)
        remote.assert_not_awaited()
    finally:
        for clock in clocks:
            clock.pop(ACCT, None)
            clock.pop("OTHER", None)


@pytest.mark.asyncio
async def test_conn_service_mode_resets_only_that_account_remotely():
    remote = await _restore(True)
    remote.assert_awaited_once_with([ACCT])
