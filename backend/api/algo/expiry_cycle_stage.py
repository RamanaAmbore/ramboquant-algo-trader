"""Staging of one exchange's legs inside a close cycle (#110 R6).

Split out of `expiry_cycles.run_close_cycles`: the verdict for this instant
(stage, skip cycle 1, too late), the legs still to stage from the order rows,
and the two staging calls (fresh legs under the cycle's policy, cycle 2 legs
that ended without a fill again with a zero hold).
"""

from __future__ import annotations

from datetime import datetime

from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger(__name__)


def _allowed(agent, exchange: str, legs, mins: float, cycle: int, now) -> bool:
    """False when nothing may be staged now: cycle 1 without room (quiet,
    cycle 2 follows) or too late for any chase (action-required alert)."""
    from backend.api.algo.expiry_cycle_rules import decide
    from backend.api.algo.expiry_cycles import cycle_tier
    verdict, _hold = decide(cycle, mins)
    if verdict == "skip":
        logger.info(f"[EXPIRY-CYCLE] {exchange}: cycle 1 skipped at {mins:.0f} min to close, "
                    f"its chase would run into cycle 2 (which stages these legs)")
        return False
    if verdict == "late":
        from backend.api.algo.expiry_escalation import send_expiry_action_alert
        body = (f"{exchange}: {len(legs)} expiry leg(s) still need closing but only "
                f"{mins:.0f} min are left, less than the {cycle_tier(cycle)} chase needs. "
                f"Nothing was staged. Close by hand now.")
        logger.error(f"[EXPIRY-CYCLE] {body}")
        send_expiry_action_alert("Expiry close: too late for the automatic cycle", body,
                                 episode=f"too_late:{exchange}", agent=agent, now=now)
        return False
    return True


async def _rows_and_done(agent, exchange: str, cycle: int, close_utc: datetime, fetch_rows):
    from backend.api.algo.expiry_cycles import cycle_window_utc, legs_staged_in_cycle
    try:
        rows = await fetch_rows(getattr(agent, "id", None),
                                cycle_window_utc(1, close_utc, slack=True)[0])
        return rows, legs_staged_in_cycle(rows, cycle, close_utc)
    except Exception as e:  # fail toward staging: the in-flight guard still protects
        logger.warning(f"[EXPIRY-CYCLE] {exchange}: cycle lookup failed, staging: {e}")
        return [], set()


async def stage_exchange(agent, engine, exchange: str, legs, mins: float, cycle: int, now,
                         now_utc: datetime, fetch_rows, close_resolver) -> int | None:
    """Stage `legs` of `exchange` under `cycle`. Returns the cycle, or None
    when nothing may be staged at this instant."""
    from backend.api.algo.expiry_cycle_rules import restage_keys, zero_hold_fits
    from backend.api.algo.expiry_cycles import (
        _leg_key, cycle_release_policy, has_leg, resolve_cycle_close_utc)
    close_utc = resolve_cycle_close_utc(exchange, now_utc, mins, close_resolver)
    if cycle > 1:  # before any staging, and also when nothing can be staged
        from backend.api.algo.expiry_stale_hold import supersede_earlier_cycle_holds
        await supersede_earlier_cycle_holds(agent, exchange, cycle, close_utc,
                                            fetch_rows=fetch_rows)
    if not _allowed(agent, exchange, legs, mins, cycle, now):
        return None
    rows, done = await _rows_and_done(agent, exchange, cycle, close_utc, fetch_rows)
    retry = restage_keys(rows, cycle, close_utc, now_utc) if zero_hold_fits(cycle, mins) else set()
    from backend.api.algo.expiry_freeze_slice import cap_to_freeze  # R11: first slice only
    legs = cap_to_freeze(engine, legs)
    fresh = [p for p in legs if not has_leg(done, _leg_key(p))]
    again = [p for p in legs if has_leg(done, _leg_key(p)) and has_leg(retry, _leg_key(p))]
    logger.info(f"[EXPIRY-CYCLE] {exchange}: cycle {cycle} at {mins:.0f} min to close, "
                f"{len(fresh)} leg(s) to stage, {len(again)} to stage again (no fill), "
                f"{len(legs) - len(fresh) - len(again)} already staged this cycle "
                f"(agent={getattr(agent, 'slug', '?')})")
    if fresh:
        from backend.api.algo.expiry_stale_hold import supersede_stale_rows
        await supersede_stale_rows(rows, fresh, cycle, close_utc)  # D5
        await engine.close_positions(
            fresh, release_policy=cycle_release_policy(cycle, close_utc, now_utc))
    if again:  # R6: zero hold, straight into the chase on the next sweep
        await engine.close_positions(
            again, release_policy=cycle_release_policy(cycle, close_utc, now_utc, hold=0.0))
    return cycle
