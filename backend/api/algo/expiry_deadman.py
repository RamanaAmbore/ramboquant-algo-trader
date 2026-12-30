"""Dead-man check on the expiry close cycles (#127, defence in depth).

The close cycles are run by the expiry auto-close agents. This check is
independent of them: a few minutes after a cycle's start (offset from the
resolved close) it runs its own scan and looks at the agents' order rows. If
legs still need closing and the agent staged nothing for them, the agent did
not run (inactive, cooldown, skipped tick, crash) and a critical
action-required alert names the legs. Read-only; prod only (dev is paper).

A leg counts as handled when it has a row staged in this cycle (whatever
became of it, an operator cancel included) or a HELD / OPEN row still being
worked from the earlier cycle.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from backend.api.algo.expiry_cycle_offsets import offset_minutes
from backend.api.algo.expiry_cycles import _leg_key, cycle_window_utc, legs_staged_in_cycle
from backend.api.algo.expiry_escalation import send_expiry_action_alert
from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger(__name__)

EXCHANGES = ("MCX", "NFO")
_CHECKED: dict[str, str] = {}  # "<exchange>:<cycle>" -> close date it was checked for


def reset_deadman() -> None:
    _CHECKED.clear()


async def _scan_legs(exchange: str, expiry_day=None, engine=None) -> list:
    """Legs the engine would close on `exchange` for `expiry_day` (default
    today; same scan the agent runs)."""
    import asyncio
    from backend.api.algo.derivatives import _load_instruments_items
    from backend.api.algo.expiry import ExpiryEngine
    from backend.api.algo.expiry_check_inputs import assert_instruments_loaded
    await _load_instruments_items()
    engine = engine or ExpiryEngine()
    to_close = await asyncio.to_thread(engine.scan_positions, expiry_day)
    assert_instruments_loaded(engine, exchange)  # R10: an empty list is not "no legs"
    return [p for p in to_close if (p.exchange or "").upper() == exchange]


def unhandled_legs(legs, rows, cycle: int, close_utc: datetime) -> list:
    staged = legs_staged_in_cycle(rows, cycle, close_utc)
    working = {(r.account, r.symbol, r.transaction_type) for r in rows
               if (r.status or "").upper() in ("HELD", "OPEN")}
    return [p for p in legs if _leg_key(p) not in staged and _leg_key(p) not in working]


async def expiry_deadman_check_once(now_utc: datetime | None = None, *, is_prod=None,
                                    close_resolver=None, scan=_scan_legs,
                                    fetch_rows=None) -> list[str]:
    """One pass. Returns the episodes alerted. The scan runs at most once per
    exchange and cycle, and only inside that cycle's window."""
    if is_prod is None:
        from backend.shared.helpers.utils import is_prod_branch as is_prod
    if not is_prod():
        return []
    now_utc = now_utc or datetime.now(timezone.utc)
    if close_resolver is None:
        from backend.api.algo.expiry_cycle_offsets import resolved_close_utc as close_resolver
    if fetch_rows is None:
        from backend.api.algo.expiry_terminal_check import _fetch_session_rows as fetch_rows
    from zoneinfo import ZoneInfo
    ist_now = now_utc.astimezone(ZoneInfo("Asia/Kolkata"))
    grace = timedelta(minutes=offset_minutes("expiry.deadman_after_cycle_start_min"))
    sent: list[str] = []
    from backend.api.algo.expiry_cycle_config import each_exchange  # #127: per-exchange params
    for exchange in each_exchange(EXCHANGES):
        close_utc = close_resolver(exchange, ist_now.date())
        for cycle in (1, 2):
            start, end = cycle_window_utc(cycle, close_utc)
            key = f"{exchange}:{cycle}"
            if not (start + grace <= now_utc < end) or _CHECKED.get(key) == str(ist_now.date()):
                continue
            from backend.api.algo.expiry_check_inputs import InstrumentsNotLoaded, alert_check_blind
            try:
                legs = await scan(exchange)      # any other failure raises: retried next pass
            except InstrumentsNotLoaded as e:
                alert_check_blind("dead-man check", exchange, e, ist_now)
                continue
            # R10: the done marker is set after the alert decision, so a failed
            # row read below is retried on the next pass instead of lost.
            missing = unhandled_legs(legs, await fetch_rows(now_utc), cycle, close_utc) \
                if legs else []
            if not missing:
                _CHECKED[key] = str(ist_now.date())
                continue
            from backend.shared.helpers.utils import mask_account
            mins = (close_utc - now_utc).total_seconds() / 60.0
            body = (f"{exchange} close cycle {cycle} started but the agent staged NOTHING for "
                    f"{len(missing)} leg(s) that still need closing ({mins:.0f} min to close). "
                    f"The automatic close is not running. Close by hand:\n"
                    + "\n".join(f"  {mask_account(p.account)} {p.tradingsymbol} "
                                f"qty {p.residual_qty}" for p in missing))
            logger.error(f"[EXPIRY-DEADMAN] {body}")
            episode = f"deadman:{exchange}:{cycle}"
            if send_expiry_action_alert(f"{exchange} expiry: close cycle {cycle} did not run",
                                        body, episode=episode, now=ist_now):
                sent.append(episode)
            _CHECKED[key] = str(ist_now.date())
    return sent
