"""The market cycles and their stages, declared once, in trigger order. One cycle per
country (ISO 3166-1 alpha-2); only IN exists.

A stage name (`<usual time>-<market>-<event>`) is a fixed label: the run time comes from
`at` and the calendar (an MCX close may run at 23:55), so never parse it; stages run in
declaration order.
`cycle_date` is the IST date on which "0530-all-start" triggers."""
from datetime import date, datetime, timedelta

from backend.api.algo import market_cycle_calendar
from backend.api.algo.market_cycle_types import EVERY_DAY, Cycle, next_day
from backend.shared.helpers import market_times as _mt
from backend.shared.helpers.date_time_utils import INDIAN_TIMEZONE

# IN's day: its market day runs 05:30 to 05:30, and these are its day rules
DAY_STARTS_AT = timedelta(hours=5, minutes=30)
NSE_OPEN, MCX_OPEN, EITHER_OPEN = "nse_open", "mcx_open", "either_open"
CDS_OPEN = "cds_open"                 # currency: its own calendar and hours
EXCHANGES_OF = {EVERY_DAY: (), NSE_OPEN: ("NSE",), MCX_OPEN: ("MCX",), EITHER_OPEN: ("NSE", "MCX"),
                CDS_OPEN: ("CDS",)}
# done markers under the keys their writers already use
MARKERS = {
    "calendar_refresh": "task_markers.holiday_refresh_date",
    "market_status_report": "task_markers.market_status_report_date",
    "content_giveup": "task_markers.daily_content_giveup_alert_date",
    "prev_close_marker": "task_markers.prev_close_fix_date",     # the P&L sync gate reads it
}

CYCLE = Cycle("market", code="IN", tz=INDIAN_TIMEZONE, calendar=market_cycle_calendar,
              day_starts_at=DAY_STARTS_AT, day_rules=EXCHANGES_OF, markers=MARKERS,
              waits_for="market_hydration", wait_s=60)
CYCLES = {CYCLE.code: CYCLE}

start = CYCLE.stage(
    "0530-all-start",
    at=CYCLE.at(lambda: _mt.holiday_refresh_time()),
    until=CYCLE.at(lambda: _mt.SESSION_RESET),
)

# the 08:00 session reset; nothing may write the day's marker after midnight
all_open = CYCLE.stage("0800-all-open", at=CYCLE.at(lambda: _mt.SESSION_RESET),
                       until=CYCLE.end_of_day(0))


def _close_of(market: str):
    """The close of the date, overrides included; the configured close while the schedule
    is not loaded, so the trigger always resolves."""
    def resolve(d: date) -> datetime:
        try:
            return CYCLE.close_of(market)(d)
        except LookupError:
            return CYCLE.close_of(market, regular=True)(d)
    return resolve


_NEXT_RESET = next_day(CYCLE.at(lambda: _mt.SESSION_RESET))
nse_close = CYCLE.stage("1530-nse-close", at=_close_of("NSE"), until=_NEXT_RESET)
nfo_close = CYCLE.stage("1545-nfo-close", at=_close_of("NFO"), until=_NEXT_RESET)
cds_close = CYCLE.stage("1700-cds-close", at=_close_of("CDS"), until=_NEXT_RESET)
mcx_close = CYCLE.stage("2330-mcx-close", at=_close_of("MCX"), until=_NEXT_RESET)
# 02:00 after the cycle date; the window runs to the end of that day, so a restart at any
# daytime hour still runs what the night missed
maint = CYCLE.stage("0200-all-maint", at=next_day(CYCLE.at(lambda: _mt.POST_MIDNIGHT_GUARD)),
                    until=CYCLE.end_of_day(1), defer=True)

TASK_MODULES = ("market_cycle_start", "market_cycle_open", "market_cycle_session",
                "market_cycle_pnl",
                "market_cycle_close", "market_cycle_day_end", "market_cycle_snapshots",
                "market_cycle_maint")
