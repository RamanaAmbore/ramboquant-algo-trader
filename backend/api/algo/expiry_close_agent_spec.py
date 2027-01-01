"""Seed of the single expiry close agent (#127).

One agent, two `expiry_close_cycle` calls, replaces the four per-exchange
agents `expiry-day-{mcx,nse}-{preclose-alert,itm-auto-close}`. Those rows
stay in the table and in BUILTIN_AGENTS (so they are never pruned) and are
set inactive at boot while this agent is active
(`expiry_close_agents.retire_old_agents`). Rollback: deactivate this agent
and activate the old four.

The timing below is the agent's own; an operator changes it by editing the
agent's actions (validated on save). The actions of an existing row are
never overwritten at boot.
"""

from backend.api.algo.expiry_close_agents import SINGLE_AGENT_SLUG
from backend.api.algo.expiry_cycle_config import ACTION

CYCLE_CALLS = [
    {"type": ACTION, "params": {
        "exchange": "ALL", "cycle": 1, "start": 70, "alert": True, "alert_lead": 5,
        "autorelease": False, "hold_min": 30, "chase_min": 6.7, "tier": "med"}},
    {"type": ACTION, "params": {
        "exchange": "ALL", "cycle": 2, "start": 25, "alert": True, "alert_lead": 5,
        "autorelease": False, "hold_min": 10, "chase_min": 1.7, "tier": "high"}},
]

EXPIRY_CLOSE_CYCLES_AGENT = {
    "slug": SINGLE_AGENT_SLUG,
    "order_class": "expiry_close", "run_priority": 1,
    "name": "Expiry close cycles",
    "long_name": ("when:is_expiry_close_active==1   schedule:always/cooldown:0   "
                  "alert:critical/own cycle alerts   do:expiry-close-cycle(1)+expiry-close-cycle(2)"),
    "description": (
        "The one expiry close agent for MCX and NFO. On a day a held F&O position "
        "expires it runs two close cycles per exchange, each timed in minutes before "
        "that exchange's resolved close: cycle 1 alerts at T-75 and stages the closes HELD "
        "at T-70; cycle 2 alerts at T-30, re-scans and stages what is still open at T-25. "
        "Every close is staged HELD. With autorelease=true a hold is released by itself "
        "after hold_min minutes into the cycle's chase (cycle 1 passive med, cycle 2 "
        "crossing high); with autorelease=false (the default) it waits for the operator "
        "to release or cancel it. NFO closes "
        "every ITM, NTM and in-the-buffer leg; MCX closes what is left after netting. "
        "Staging runs from a one-minute trigger at instants derived from the resolved "
        "close and is idempotent per exchange, cycle and leg from the order rows. All "
        "timing is in this agent's two expiry_close_cycle calls: exchange (ALL, MCX or "
        "NFO), cycle, start, alert, alert_lead, autorelease, hold_min, chase_min, tier. "
        "Replaces expiry-day-{mcx,nse}-preclose-alert and expiry-day-{mcx,nse}-itm-"
        "auto-close, which are kept but set inactive while this agent is active."
    ),
    "schedule": "always",
    "cooldown_minutes": 0,
    "tier": "critical",
    "topic": "expiry_close_cycles",
    "status": "active",
    "trade_mode": "live",
    "actions": CYCLE_CALLS,
    "conditions": {"op": "==", "scope": "funds.total",
                   "metric": "is_expiry_close_active", "value": 1.0},
    "events": [
        {"channel": "telegram", "enabled": True},
        {"channel": "email",    "enabled": True},
        {"channel": "log",      "enabled": True},
        {"channel": "ntfy",     "enabled": True, "priority": "high"},
    ],
}
