"""Expiry close blocked or not ready: say so (#116, MCX expiry audit G6).

Two cases used to leave only a log line:

1. HALT (`execution.halt_live_trading`) or an agent that is not
   `trade_mode='live'` turns an `expiry_auto_close` into a no-op, and HALT
   refuses the release of an already staged expiry close. Both now send one
   action-required alert per episode (per agent or per day).
2. Nobody checked in the morning that the close can run at all. A readiness
   check runs `expiry.readiness_check_after_open_min` minutes after the
   resolved MCX open (offset, not a clock time) on a day an open MCX option
   leg expires, on prod only, and alerts when an MCX expiry agent is
   inactive or not live, HALT is on, or a simulator is running.

Read-only: nothing here places, releases or changes an order or a flag.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from backend.api.algo.expiry_cycle_offsets import offset_minutes
from backend.api.algo.expiry_escalation import send_expiry_action_alert
from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger(__name__)

ALERT_AGENT_SLUG = "expiry-day-mcx-preclose-alert"
CLOSE_AGENT_SLUG = "expiry-day-mcx-itm-auto-close"
_CHECKED: dict[str, str] = {}  # exchange -> IST date the readiness check completed


def reset_readiness() -> None:
    _CHECKED.clear()


# ---- 1. blocked close -------------------------------------------------------

def alert_if_expiry_blocked(agent, action_type: str, context: dict | None) -> bool:
    """Called from the HALT branch of the action dispatcher. Alerts when the
    blocked action is an expiry auto-close. A Test Fire (`force_paper`) is
    not a blocked close and stays quiet. Never raises."""
    try:
        if action_type != "expiry_auto_close" or (context or {}).get("force_paper"):
            return False
        slug = getattr(agent, "slug", "?")
        if (context or {}).get("halt_live_trading"):
            why = "HALT is on (execution.halt_live_trading)"
        else:
            why = f"the agent's trade mode is '{getattr(agent, 'trade_mode', None)}', not 'live'"
        body = (f"Agent {slug} fired but its expiry close was NOT run: {why}. "
                f"No leg was staged or closed. Turn HALT off / set the agent live, "
                f"or close the expiring in-the-money legs by hand.")
        return send_expiry_action_alert("Expiry close blocked", body,
                                        episode=f"blocked:{slug}:{why[:12]}", agent=agent,
                                        now=(context or {}).get("now"))
    except Exception as e:
        logger.error(f"[EXPIRY-BLOCKED] alert failed: {e}")
        return False


async def alert_if_expiry_release_halted(order_id: int, *, load_row=None) -> bool:
    """Called when HALT refuses a release. Alerts when the held row is an
    expiry close. Never raises."""
    try:
        row = await (load_row or _load_row)(order_id)
        from backend.api.algo.order_hold import parse_hold_record
        rec = parse_hold_record(getattr(row, "hold_json", None)) or {}
        if rec.get("category") != "expiry_close":
            return False
        from backend.shared.helpers.utils import mask_account
        body = (f"HALT is on, so the held expiry close #{order_id} "
                f"({mask_account(row.account)} {row.transaction_type} {row.quantity} "
                f"{row.symbol}) was NOT released. It stays held and is retried while HALT "
                f"is on. Turn HALT off or close the leg by hand before the market closes.")
        return send_expiry_action_alert("Expiry close release blocked by HALT", body,
                                        episode=f"release_halted:{row.account}:{row.symbol}")
    except Exception as e:
        logger.error(f"[EXPIRY-BLOCKED] release alert failed for order {order_id}: {e}")
        return False


async def _load_row(order_id: int):
    from backend.api.database import async_session
    from backend.api.models import AlgoOrder
    async with async_session() as s:
        return await s.get(AlgoOrder, order_id)


# ---- 2. morning readiness ---------------------------------------------------

def readiness_problems(agents: dict, halt: bool, sim_active: bool) -> list[str]:
    """`agents` maps slug -> (status, trade_mode) or None when the row is
    missing. Returns the reasons the automatic MCX expiry close will not run."""
    problems: list[str] = []
    for slug, need_live in ((ALERT_AGENT_SLUG, False), (CLOSE_AGENT_SLUG, True)):
        row = agents.get(slug)
        if row is None:
            problems.append(f"agent {slug} is missing")
            continue
        status, trade_mode = row
        if (status or "").lower() == "inactive":
            problems.append(f"agent {slug} is inactive")
        if need_live and (trade_mode or "").lower() != "live":
            problems.append(f"agent {slug} trade mode is '{trade_mode}', not 'live'")
    if halt:
        problems.append("HALT is on (execution.halt_live_trading)")
    if sim_active:
        problems.append("a simulator is running (the live agent cycle is skipped)")
    return problems


def in_readiness_window(now_ist: datetime, open_time) -> bool:
    start = datetime.combine(now_ist.date(), open_time, tzinfo=now_ist.tzinfo) + timedelta(
        minutes=offset_minutes("expiry.readiness_check_after_open_min"))
    end = start + timedelta(minutes=offset_minutes("expiry.readiness_check_window_min"))
    return start <= now_ist < end


def _mcx_open_time(day):
    from backend.shared.helpers.date_time_utils import _widest_market_window
    return _widest_market_window(day)[0]


def _fetch_mcx_legs_expiring(day) -> list:
    from backend.api.algo.expiry import ExpiryEngine
    return [p for p in ExpiryEngine()._fetch_option_positions()
            if (p.exchange or "").upper() == "MCX" and p.expiry == day and p.quantity]


async def _fetch_state() -> tuple[dict, bool, bool]:
    from sqlalchemy import select
    from backend.api.database import async_session
    from backend.api.models import Agent
    from backend.shared.helpers.settings import get_bool_fresh
    async with async_session() as s:
        rows = (await s.execute(select(Agent.slug, Agent.status, Agent.trade_mode).where(
            Agent.slug.in_((ALERT_AGENT_SLUG, CLOSE_AGENT_SLUG))))).all()
    agents = {slug: (status, mode) for slug, status, mode in rows}
    halt = bool(await get_bool_fresh("execution.halt_live_trading", False))
    from backend.api.background_tasks.perf_refresh import _bg_is_sim_active
    return agents, halt, bool(_bg_is_sim_active())


async def expiry_readiness_check_once(now_ist: datetime | None = None, *, is_prod=None,
                                      open_time=_mcx_open_time, fetch_legs=None,
                                      fetch_state=_fetch_state) -> list[str] | None:
    """One pass. Returns None when it did not run (not prod, outside the
    window, already done today, no MCX leg expiring today), else the list of
    problems (empty = ready)."""
    if is_prod is None:
        from backend.shared.helpers.utils import is_prod_branch as is_prod
    if not is_prod():
        return None
    if now_ist is None:
        from backend.shared.helpers.date_time_utils import timestamp_indian
        now_ist = timestamp_indian()
    day = now_ist.date()
    if _CHECKED.get("MCX") == day.isoformat() or not in_readiness_window(now_ist, open_time(day)):
        return None
    if fetch_legs is None:
        import asyncio
        legs = await asyncio.to_thread(_fetch_mcx_legs_expiring, day)
    else:
        legs = await fetch_legs(day)
    _CHECKED["MCX"] = day.isoformat()  # a failed fetch above raises and retries next pass
    if not legs:
        return None
    agents, halt, sim_active = await fetch_state()
    problems = readiness_problems(agents, halt, sim_active)
    if problems:
        body = (f"{len(legs)} open MCX option leg(s) expire today and the automatic close "
                f"is NOT ready:\n" + "\n".join(f"  - {p}" for p in problems)
                + "\nFix these before the close window, or plan to close by hand.")
        logger.error(f"[EXPIRY-READINESS] {body}")
        send_expiry_action_alert("MCX expiry day: automatic close not ready", body,
                                 episode="readiness:MCX", now=now_ist)
    else:
        logger.info(f"[EXPIRY-READINESS] MCX ready: {len(legs)} leg(s) expire today")
    return problems
