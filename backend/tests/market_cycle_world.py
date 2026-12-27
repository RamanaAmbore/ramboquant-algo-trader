"""The outside world of the `0530-start` activities: network, DB and send calls mocked,
every activity body and framework step real. Shared by the body and restart tests."""
from unittest.mock import AsyncMock, MagicMock, patch

from backend.tests.market_cycle_helpers import DAY


class World:
    def __init__(self, today=DAY, *, nse_ok=True):
        self.today, self.nse_ok = today, nse_ok
        self.markers: dict = {}
        self.sent: list = []
        self.upserts: list = []
        self.mirrored: list = []

    def __enter__(self):
        from backend.api.background_tasks import holiday_calendar as hc

        async def upsert(exch, got, source):
            self.upserts.append(exch)
            return len(got)

        async def mark(d):
            self.markers[hc._MARKER_KEY] = d.isoformat()

        ba = "backend.brokers.broker_apis."
        self.patches = [
            patch(ba + "_fetch_holidays_from_nse", lambda e: {self.today} if self.nse_ok else set()),
            patch(ba + "_upsert_market_holidays_coro", upsert),
            patch(ba + "_mirror_to_holidays_store", lambda e, h: self.mirrored.append(e)),
            patch(ba + "_read_market_holidays_async", AsyncMock(return_value=set())),
            patch(ba + "_fetch_mcx_evening_closed_dates", MagicMock(return_value=set())),
            patch(ba + "_upsert_mcx_evening_closed_sessions_coro", AsyncMock(return_value=0)),
            patch(ba + "_sync_mcx_dst_close_time_coro", AsyncMock(return_value=None)),
            patch(ba + "warm_special_sessions_cache", AsyncMock()),
            patch("backend.api.helpers.mcx_full_holidays.refresh", AsyncMock()),
            patch("backend.api.helpers.mcx_schedule_assert.check_mcx_schedule_row", MagicMock()),
            patch("backend.api.helpers.special_session_reminder.check_special_session_coverage",
                  AsyncMock()),
            patch.object(hc.exchange_clock, "load_today_open_time", AsyncMock()),
            patch.object(hc, "_resolve_market_status_today", AsyncMock()),
            patch.object(hc, "conn_service_enabled", return_value=True),
            patch.object(hc, "_hr_mark_done", mark),
        ]
        for p in self.patches:
            p.start()
        return self

    def __exit__(self, *a):
        for p in self.patches:
            p.stop()
