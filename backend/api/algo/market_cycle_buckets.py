"""The market cycle and its buckets, declared once, in trigger order.

S1 declares `day_start` only; later sprints add their bucket here (close_reset,
session_open, equity_close, mcx_close, maintenance) with their activities.
`cycle_date` is the IST calendar date on which `day_start` triggers."""
from backend.api.algo.market_cycle_types import EVERY_DAY, Cycle, at
from backend.shared.helpers import market_times as _mt

CYCLE = Cycle("market")

day_start = CYCLE.bucket(
    "day_start",
    trigger=at(lambda: _mt.holiday_refresh_time()),
    day_rule=EVERY_DAY,
    window=at(lambda: _mt.SESSION_RESET),
)
