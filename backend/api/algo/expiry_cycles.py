"""Two close cycles on an expiry day (#112, admin design 2026-12-26).

Each cycle is: alert, stage a HELD close, wait for the operator to release
or cancel, auto-release when nothing was done, then an independent chase.

  cycle 1  alert T-75, place at close - `expiry.auto_close_before_close_min`
           (T-70), hold `expiry.close_hold_minutes` (30, auto-release T-40),
           chase tier `expiry.cycle1_chase_tier` (med: passive, never through
           the touch; ends about T-33)
  cycle 2  alert T-30, place at close - `expiry.cycle2_place_before_close_min`
           (T-25), hold `expiry.cycle2_hold_minutes` (10, auto-release T-15),
           chase tier `expiry.cycle2_chase_tier` (high: the final marketable
           attempts; ends about T-13)

The cycle is decided by the minutes left to the RESOLVED close, not by the
agent cooldown. The auto-close agent still fires every 15 minutes; a fire
inside a cycle that already staged a leg is a no-op for that leg (so the
T-55, T-40 and T-10 fires do nothing new), and a fire that was missed is
made up by the next one in the same cycle window. A cycle 1 hold staged late
is cut so its chase still ends before cycle 2's fresh scan
(`cycle_release_policy`); `schedule_problems` checks the configured numbers. Cycle 2 plans from a fresh scan,
so it sees what is still open after partial fills. An operator cancel stops
re-staging inside the cycle it was made in only; the next cycle stages the
leg again if it is still open. A cycle does not start when its chase could
not finish before the close; that sends an action-required alert instead.

The tier travels in the hold's release policy (`floor_tier`): it sets the
hold deadline floor and the `CHASE_<TIER>` price policy the release turns
back into the chase config.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from backend.api.algo.expiry_cycle_offsets import close_lead_minutes, offset_minutes
from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger(__name__)

_TIERS = ("low", "med", "high")
_DEFAULT_TIER = {1: "med", 2: "high"}


def cycle_starts() -> dict[int, float]:
    """Minutes before the close at which each cycle starts. Cycle 2 never
    starts before cycle 1."""
    c1 = close_lead_minutes()
    return {1: c1, 2: min(c1, offset_minutes("expiry.cycle2_place_before_close_min"))}


def current_cycle(minutes_to_close: float | None) -> int | None:
    """1 or 2 from the minutes left to the resolved close, None outside."""
    if minutes_to_close is None or minutes_to_close <= 0:
        return None
    starts = cycle_starts()
    if minutes_to_close <= starts[2]:
        return 2
    return 1 if minutes_to_close <= starts[1] else None


def cycle_tier(cycle: int) -> str:
    from backend.api.algo.expiry_cycle_config import agent_cycle  # #127: agent params first
    own = agent_cycle(cycle)
    if own is not None:
        return own.tier
    try:
        from backend.shared.helpers.settings import get_string
        tier = (get_string(f"expiry.cycle{cycle}_chase_tier", "") or "").strip().lower()
    except Exception:
        tier = ""
    return tier if tier in _TIERS else _DEFAULT_TIER[cycle]


def cycle_hold_minutes(cycle: int) -> float:
    from backend.api.algo.expiry_cycle_config import agent_cycle
    own = agent_cycle(cycle)
    if own is not None:
        return own.hold_minutes
    if cycle == 1:
        from backend.api.algo.expiry_hold_policy import expiry_hold_release_policy
        return float(expiry_hold_release_policy()["after_min"])
    return offset_minutes("expiry.cycle2_hold_minutes")


def cycle_autorelease(cycle: int) -> bool:
    """Whether the cycle's holds release themselves. Without agent parameters
    (the old settings path) they always did."""
    from backend.api.algo.expiry_cycle_config import agent_cycle
    own = agent_cycle(cycle)
    return True if own is None else own.autorelease


def chase_worst_case_minutes(tier: str) -> float:
    from backend.api.algo.chase_tiers import tier_numbers
    n = tier_numbers(tier)
    return float(n["interval_seconds"]) * float(n["max_attempts"]) / 60.0


def fits_before_close(cycle: int, minutes_to_close: float) -> bool:
    """The cycle's hold (cut to what is left), the release sweep and the chase
    all end before the close (R6; rules in `expiry_cycle_rules`)."""
    from backend.api.algo.expiry_cycle_rules import decide
    return decide(cycle, minutes_to_close)[0] != "late"


WINDOW_SLACK = timedelta(minutes=1)  # D1: the minutes-to-close value is whole minutes


def cycle_window_utc(cycle: int, close_utc: datetime,
                     slack: bool = False) -> tuple[datetime, datetime]:
    """[start, end) of a cycle. `slack=True` (row attribution, D1) moves each
    start one minute early: a fire is admitted on whole minutes to the close,
    so a row can be staged up to a minute before the nominal start and must
    still belong to its cycle. The schedule instants (dead-man, docs) are the
    nominal ones."""
    starts = cycle_starts()
    pad = WINDOW_SLACK if slack else timedelta(0)
    start = close_utc - timedelta(minutes=starts[cycle]) - pad
    end = (close_utc - timedelta(minutes=starts[2]) - pad) if cycle == 1 else close_utc
    return start, end


def resolve_cycle_close_utc(exchange: str, now_utc: datetime, mins: float,
                            close_resolver=None) -> datetime:
    """The close the cycle windows hang off (D1): the RESOLVED close of
    `exchange` for now's IST date, not `now + whole minutes` (that moved the
    windows by up to a minute between fires, so a leg staged in one fire
    could fall outside the cycle the next fire computed). `now + mins` is
    used only when the resolver fails or disagrees by more than a minute."""
    approx = now_utc + timedelta(minutes=float(mins))
    try:
        if close_resolver is None:
            from backend.api.algo.expiry_cycle_offsets import resolved_close_utc as close_resolver
        from zoneinfo import ZoneInfo
        close = close_resolver(exchange, now_utc.astimezone(ZoneInfo("Asia/Kolkata")).date())
        if close.tzinfo is None:
            close = close.replace(tzinfo=timezone.utc)
    except Exception as e:
        logger.warning(f"[EXPIRY-CYCLE] {exchange}: resolved close failed, using now + "
                       f"{mins} min: {e}")
        return approx
    # mins is floored, so the resolved close is at most a minute later.
    if abs((close - approx).total_seconds()) > 90:
        logger.warning(f"[EXPIRY-CYCLE] {exchange}: resolved close {close.isoformat()} "
                       f"disagrees with the {mins} min countdown; using the countdown")
        return approx
    return close.astimezone(timezone.utc)


def cycle_of_instant(when: datetime | None, close_utc: datetime) -> int | None:
    """Which cycle a row staged at `when` belongs to."""
    if when is None:
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    for cycle in (1, 2):
        start, end = cycle_window_utc(cycle, close_utc, slack=True)
        if start <= when < end:
            return cycle
    return None


def cycle_release_policy(cycle: int, close_utc: datetime,
                         now_utc: datetime | None = None, hold: float | None = None) -> dict:
    """Policy handed to `ExpiryEngine.close_positions` for this cycle. With
    `now_utc` the hold is cut to what is left (`expiry_cycle_rules`): cycle 1
    so hold + chase end before cycle 2's fresh scan, cycle 2 so the release is
    no later than T-8. `hold` overrides it (the zero-hold cycle 2 re-stage)."""
    if hold is None:
        hold = cycle_hold_minutes(cycle)
        if now_utc is not None:
            from backend.api.algo.expiry_cycle_rules import effective_hold
            hold = effective_hold(cycle, (close_utc - now_utc).total_seconds() / 60.0)
    return {"after_min": hold, "floor_tier": cycle_tier(cycle),
            "autorelease": cycle_autorelease(cycle), "cycle": cycle, "cycle_start": cycle_window_utc(cycle, close_utc, slack=True)[0]}


def schedule_problems() -> list[str]:
    """Why the configured two-cycle schedule cannot run as designed (empty =
    fine): the alert leads the staging, cycle 1's hold + chase end before
    cycle 2 starts, and cycle 2's hold + chase end before the close."""
    from backend.api.algo.expiry_cycle_offsets import alert_lead_minutes
    starts, out = cycle_starts(), []
    if alert_lead_minutes() < starts[1]:
        out.append(f"the pre-close alert (T-{alert_lead_minutes():g}) starts after the "
                   f"cycle 1 staging (T-{starts[1]:g})")
    end1 = starts[1] - cycle_hold_minutes(1) - chase_worst_case_minutes(cycle_tier(1))
    if end1 < starts[2]:
        out.append(f"cycle 1 (place T-{starts[1]:g}, hold {cycle_hold_minutes(1):g} min, "
                   f"{cycle_tier(1)} chase) ends at T-{end1:.0f}, after cycle 2 starts "
                   f"at T-{starts[2]:g}")
    end2 = starts[2] - cycle_hold_minutes(2) - chase_worst_case_minutes(cycle_tier(2))
    if end2 <= 0:
        out.append(f"cycle 2 (place T-{starts[2]:g}, hold {cycle_hold_minutes(2):g} min, "
                   f"{cycle_tier(2)} chase) does not end before the close")
    return out


def legs_staged_in_cycle(rows, cycle: int, close_utc: datetime) -> set[tuple]:
    """`leg_identity` of every leg that already has a row staged in
    this cycle, whatever became of it (filled, unfilled, cancelled). A hold
    withdrawn because the position changed does not count: the leg is staged
    again if it needs a close again."""
    from backend.api.algo.expiry_stale_hold import WITHDRAWN_MARK
    return {row_key(r) for r in rows
            if cycle_of_instant(r.created_at, close_utc) == cycle
            and WITHDRAWN_MARK not in (getattr(r, "detail", None) or "")}


async def _fetch_agent_rows(agent_id, since_utc: datetime) -> list:
    from sqlalchemy import select
    from backend.api.database import async_session
    from backend.api.models import AlgoOrder
    from backend.api.algo.expiry_close_agents import close_agent_ids
    ids = await close_agent_ids(extra=agent_id)  # #127: exchange + cycle + leg across agents
    async with async_session() as s:
        return list((await s.execute(select(AlgoOrder).where(
            AlgoOrder.agent_id.in_(ids), AlgoOrder.mode == "live",
            AlgoOrder.created_at >= since_utc))).scalars().all())


def _leg_key(pos) -> tuple:
    try:
        side = "SELL" if pos.residual_qty > 0 else "BUY"
    except TypeError:  # no usable residual: never matches a staged row, so it is staged
        side = None
    return leg_identity(pos.account, pos.tradingsymbol, side, getattr(pos, "product", None))


def leg_identity(account, symbol, side, product) -> tuple:
    """(account, symbol, side, product); no product part when none is known."""
    name = str(product or "").strip().upper()
    return (account, symbol, side) + ((name,) if name else ())


def row_key(row) -> tuple:
    return leg_identity(row.account, row.symbol, row.transaction_type,
                        getattr(row, "product", None))


def has_leg(keys, key: tuple) -> bool:
    """`key` is in `keys`. A row or a position with no product counts for every
    product: when unsure, the leg is taken as handled, never staged twice."""
    return any(k[:3] == key[:3] and (k == key or 3 in (len(k), len(key))) for k in keys)


_STAGE_LOCK = None  # one staging pass at a time: the 1-minute trigger and the agent action


def _stage_lock():
    global _STAGE_LOCK
    import asyncio
    if _STAGE_LOCK is None or getattr(_STAGE_LOCK, "_loop", None) not in (
            None, asyncio.get_running_loop()):
        _STAGE_LOCK = asyncio.Lock()
    return _STAGE_LOCK


async def run_close_cycles(agent, engine, to_close, shim, *, fetch_rows=_fetch_agent_rows,
                           minutes_resolvers=None, close_resolver=None) -> dict[str, int | None]:
    """Stage this fire's legs under the cycle each exchange is in; returns
    {exchange: cycle or None}. Idempotent from the order rows and serialised:
    the 1-minute trigger and the agent action both call it."""
    async with _stage_lock():
        return await _run_close_cycles(agent, engine, to_close, shim, fetch_rows,
                                       minutes_resolvers, close_resolver)


async def _run_close_cycles(agent, engine, to_close, shim, fetch_rows, minutes_resolvers,
                            close_resolver) -> dict[str, int | None]:
    if minutes_resolvers is None:
        from backend.api.algo.grammar_tokens.metric_is_expiry_preclose_alert_window import (
            _MINUTES_UNTIL_CLOSE_RESOLVERS as minutes_resolvers)
    now = getattr(shim, "now", None) or datetime.now(timezone.utc)
    now_utc = (now if now.tzinfo else now.replace(tzinfo=timezone.utc)).astimezone(timezone.utc)
    ran: dict[str, int | None] = {}
    from backend.api.algo.expiry_cycle_config import each_exchange  # #127: per-exchange params
    for exchange in each_exchange(sorted({(p.exchange or "").upper() for p in to_close})):
        legs = [p for p in to_close if (p.exchange or "").upper() == exchange]
        resolver = minutes_resolvers.get(exchange)
        mins = resolver(shim, None) if resolver else None
        cycle = current_cycle(mins)
        ran[exchange] = None
        if mins is None:
            # The caller's window gate put this exchange inside the close window. No
            # minutes value: fail toward staging under the cycle 1 policy (passive
            # tier); the in-flight guard in close_positions prevents a double order.
            logger.warning(f"[EXPIRY-CYCLE] {exchange}: minutes to close unknown, "
                           f"staging under the cycle 1 policy")
            ran[exchange] = 1
            from backend.api.algo.expiry_escalation import send_expiry_action_alert
            send_expiry_action_alert(  # brief section 9: an unknown countdown is never quiet
                f"{exchange} expiry: minutes to close unknown",
                f"{len(legs)} leg(s) were staged under the cycle 1 policy without a cycle "
                f"schedule. Watch the held closes and release by hand if needed.",
                episode=f"mins_unknown:{exchange}", agent=agent, now=now)
            await engine.close_positions(legs, release_policy={
                "after_min": cycle_hold_minutes(1), "floor_tier": cycle_tier(1),
                "autorelease": cycle_autorelease(1), "cycle": 1})
            continue
        if cycle is None:
            logger.info(f"[EXPIRY-CYCLE] {exchange}: no close cycle at {mins} min to close")
            continue
        from backend.api.algo.expiry_cycle_stage import stage_exchange
        ran[exchange] = await stage_exchange(agent, engine, exchange, legs, float(mins), cycle,
                                             now, now_utc, fetch_rows, close_resolver)
    return ran
