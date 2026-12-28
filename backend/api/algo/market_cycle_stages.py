"""The market cycle and its stages, declared once, in trigger order.

A stage name (`<usual time>-<market>-<event>`) is a fixed label: the run time comes from
`at` and the calendar (an MCX close may run at 23:55), so never parse it; stages run in
declaration order. Planned, declared by the sprint that gives them tasks: "0800-all-open",
"1530-nse-close", "2330-mcx-close", "0200-all-maint". `cycle_date` is the IST date on which
"0530-all-start" triggers."""
from backend.api.algo.market_cycle_types import Cycle, at
from backend.shared.helpers import market_times as _mt

CYCLE = Cycle("market")

start = CYCLE.stage(
    "0530-all-start",
    at=at(lambda: _mt.holiday_refresh_time()),
    until=at(lambda: _mt.SESSION_RESET),
)

TASK_MODULES = ("market_cycle_start",)      # one tasks file per stage
