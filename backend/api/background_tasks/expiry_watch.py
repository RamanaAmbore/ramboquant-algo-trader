"""Expiry watch loop (#114): runs the close-cycle checks that must not
depend on the 5 minute performance tick or on an agent firing."""

from __future__ import annotations

import asyncio

from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger(__name__)

POLL_SECONDS = 30


async def expiry_watch_once() -> None:
    from backend.api.algo.expiry_terminal_check import expiry_terminal_check_once
    try:  # #127: agents and their cycle parameters, re-read at most once a minute
        from backend.api.algo.expiry_close_agents import refresh
        await refresh()
    except Exception as exc:
        logger.error(f"[EXPIRY-WATCH] close agents not refreshed: {exc}")
    try:  # after-close reports wait for the morning market status
        from backend.api.algo.expiry_report_hold import deliver_due
        await deliver_due()
    except Exception as exc:
        logger.error(f"[EXPIRY-WATCH] held report not delivered (retried next pass): {exc}")
    try:
        from backend.api.algo.expiry_terminal_legs import prod_live, prod_scan
        # D4: rows unioned with a fresh scan; #157: rows checked against the live book
        from backend.api.algo.expiry_held_sweep import kept_note
        await expiry_terminal_check_once(scan=prod_scan, live=prod_live, held_note=kept_note)
    except Exception as exc:
        logger.error(f"[EXPIRY-WATCH] terminal check failed: {exc}")
    try:  # no order stays HELD once its market has closed (also clears stranded rows)
        from backend.api.algo.expiry_held_sweep import sweep_held_rows
        await sweep_held_rows()
    except Exception as exc:
        logger.error(f"[EXPIRY-WATCH] held-order sweep failed (retried next pass): {exc}")
    from backend.api.algo.expiry_cycle_trigger import expiry_cycle_trigger_once
    try:  # R6: the close cycles stage from here, not from the 5-minute agent tick
        await expiry_cycle_trigger_once()
    except Exception as exc:
        logger.error(f"[EXPIRY-WATCH] close-cycle trigger failed (retried next pass): {exc}")
    from backend.api.algo.expiry_deadman import expiry_deadman_check_once
    from backend.api.algo.expiry_readiness import (
        expiry_readiness_check_once, expiry_release_halted_check_once)
    for check in (expiry_readiness_check_once, expiry_release_halted_check_once,
                  expiry_deadman_check_once):
        try:
            await check()
        except Exception as exc:
            logger.warning(f"[EXPIRY-WATCH] {check.__name__} failed (retried next pass): {exc}")


async def _task_expiry_watch() -> None:
    while True:
        await asyncio.sleep(POLL_SECONDS)
        await expiry_watch_once()


def start_tasks(supervised) -> list:
    """Spawn the watch task (retained). `supervised` is background.py's `_supervised`."""
    from backend.shared.helpers.tasks import spawn_retained
    return [spawn_retained(supervised(_task_expiry_watch, name="bg-expiry-watch"), name="bg-expiry-watch")]
