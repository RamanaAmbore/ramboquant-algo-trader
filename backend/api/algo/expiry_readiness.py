"""Expiry close blocked or not ready: say so (#116, MCX expiry audit G6).

Two cases used to leave only a log line:

1. HALT (`execution.halt_live_trading`) or an agent that is not
   `trade_mode='live'` turns an `expiry_auto_close` into a no-op, and HALT
   refuses the release of an already staged expiry close. Both now send one
   action-required alert per episode (per agent or per day). The release
   case is watched from the expiry watch loop, because `release_held_order`
   must refuse under HALT before any DB work.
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

from backend.api.algo.expiry_close_agents import OLD_ALERT_SLUGS, OLD_CLOSE_SLUGS, OLD_SLUGS

_CHECKED: dict[str, str] = {}  # exchange -> IST date the readiness check completed


def reset_readiness() -> None:
    _CHECKED.clear()


# ---- 1. blocked close -------------------------------------------------------

def alert_if_expiry_blocked(agent, action_type: str, context: dict | None) -> bool:
    """Called from the HALT branch of the action dispatcher. Alerts when the
    blocked action is an expiry auto-close, or an `expiry_close_cycle` call
    while one of its agent's exchanges is inside a close cycle (#127: that
    agent fires all session, so a block hours before the cycle is the
    readiness check's to report, not this one's). A Test Fire (`force_paper`)
    is not a blocked close and stays quiet. Never raises."""
    try:
        if action_type == "expiry_close_cycle":
            from backend.api.algo.expiry_close_cycle_action import agent_in_a_cycle
            if not agent_in_a_cycle(agent, context):
                return False
        elif action_type != "expiry_auto_close":
            return False
        if (context or {}).get("force_paper"):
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


async def _fetch_held_expiry_rows() -> list:
    from sqlalchemy import select
    from backend.api.database import async_session
    from backend.api.models import AlgoOrder
    async with async_session() as s:
        return list((await s.execute(select(AlgoOrder).where(
            AlgoOrder.status == "HELD",
            AlgoOrder.hold_json.like('%"category": "expiry_close"%'),
        ).limit(200))).scalars().all())


async def _halt_on() -> bool:
    from backend.shared.helpers.settings import get_bool_fresh
    return bool(await get_bool_fresh("execution.halt_live_trading", False))


async def expiry_release_halted_check_once(now_utc=None, *, is_prod=None, close_resolver=None,
                                           halt_on=_halt_on,
                                           fetch_held=_fetch_held_expiry_rows) -> bool:
    """HALT refuses the release of a held expiry close (`release_held_order`
    returns before any DB work, by design, so the alert cannot live there).
    This pass runs from the watch loop inside the last
    `expiry.release_halt_check_before_close_min` minutes before a resolved
    close, on prod only, and alerts once a day when HALT is on while expiry
    closes sit HELD. Returns True when an alert was sent."""
    from datetime import timezone
    if is_prod is None:
        from backend.shared.helpers.utils import is_prod_branch as is_prod
    if not is_prod():
        return False
    now_utc = now_utc or datetime.now(timezone.utc)
    if close_resolver is None:
        from backend.api.algo.expiry_cycle_offsets import resolved_close_utc as close_resolver
    from zoneinfo import ZoneInfo
    ist_now = now_utc.astimezone(ZoneInfo("Asia/Kolkata"))
    lead = timedelta(minutes=offset_minutes("expiry.release_halt_check_before_close_min"))
    closes = [close_resolver(x, ist_now.date()) for x in ("MCX", "NFO")]
    if not any(c - lead <= now_utc < c for c in closes) or not await halt_on():
        return False
    rows = await fetch_held()
    if not rows:
        return False
    from backend.shared.helpers.utils import mask_account
    lines = [f"  {mask_account(r.account)} {r.transaction_type} {r.quantity} {r.symbol} "
             f"order #{r.id}" for r in rows]
    body = (f"HALT is on, so {len(rows)} held expiry close(s) will NOT be released:\n"
            + "\n".join(lines)
            + "\nTurn HALT off or close these legs by hand before the market closes.")
    logger.error(f"[EXPIRY-BLOCKED] {body}")
    return send_expiry_action_alert("Expiry close release blocked by HALT", body,
                                    episode="release_halted", now=ist_now)


# ---- 2. morning readiness ---------------------------------------------------

def readiness_problems(agents: dict, halt: bool, sim_active: bool) -> list[str]:
    """`agents` maps slug -> (status, trade_mode) or None when the row is
    missing. Returns the reasons the automatic MCX expiry close will not run."""
    problems: list[str] = []
    # #127: a single agent (any slug that is not one of the old four) alerts and
    # closes; without one the old alert + auto-close pair is required.
    single = [(slug, True) for slug in agents if slug not in OLD_SLUGS]
    for slug, need_live in single or ((OLD_ALERT_SLUGS["MCX"], False), (OLD_CLOSE_SLUGS["MCX"], True)):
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
    """R12: the same special-session source as the close (`_widest_market_window`
    when the date has no override)."""
    from backend.api.algo.expiry_cycle_offsets import resolved_open_time
    return resolved_open_time("MCX", day)


def _fetch_mcx_legs_expiring(day) -> list:
    from backend.api.algo.expiry import ExpiryEngine
    from backend.api.algo.expiry_check_inputs import assert_instruments_loaded
    engine = ExpiryEngine()
    positions = engine._fetch_option_positions()
    assert_instruments_loaded(engine, "MCX")  # R10: an empty list is not "no legs"
    return [p for p in positions
            if (p.exchange or "").upper() == "MCX" and p.expiry == day and p.quantity]


async def _fetch_state() -> tuple[dict, bool, bool]:
    from backend.api.algo.expiry_close_agents import readiness_rows, refresh
    from backend.shared.helpers.settings import get_bool_fresh
    agents = readiness_rows(await refresh(force=True), "MCX")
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
    from backend.api.algo.expiry_check_inputs import InstrumentsNotLoaded, alert_check_blind
    try:
        if fetch_legs is None:
            import asyncio
            legs = await asyncio.to_thread(_fetch_mcx_legs_expiring, day)
        else:
            legs = await fetch_legs(day)   # any other failure raises and retries next pass
    except InstrumentsNotLoaded as e:
        alert_check_blind("readiness check", "MCX", e, now_ist)
        return None
    if not legs:
        _CHECKED["MCX"] = day.isoformat()
        return None
    agents, halt, sim_active = await fetch_state()
    from backend.api.algo.expiry_cycles import schedule_problems
    problems = readiness_problems(agents, halt, sim_active) + schedule_problems()
    if problems:
        body = (f"{len(legs)} open MCX option leg(s) expire today and the automatic close "
                f"is NOT ready:\n" + "\n".join(f"  - {p}" for p in problems)
                + "\nFix these before the close window, or plan to close by hand.")
        logger.error(f"[EXPIRY-READINESS] {body}")
        send_expiry_action_alert("MCX expiry day: automatic close not ready", body,
                                 episode="readiness:MCX", now=now_ist)
    else:
        logger.info(f"[EXPIRY-READINESS] MCX ready: {len(legs)} leg(s) expire today")
    _CHECKED["MCX"] = day.isoformat()  # R10: only after the alert decision
    return problems
