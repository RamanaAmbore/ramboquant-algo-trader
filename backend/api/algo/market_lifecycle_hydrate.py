"""Restart-hydration helpers for market_lifecycle (the facade
market_lifecycle.py re-exports the names)."""
from __future__ import annotations

from datetime import datetime

from backend.shared.helpers.ramboq_logger import get_logger
from backend.shared.helpers.session_anchor import session_date_of

logger = get_logger("backend.api.algo.market_lifecycle")


def drop_ended_session_replay(lifecycle, exch: str, now: datetime) -> bool:
    """True when *exch*'s pending close is a restart replay whose session has
    already ended: running it now would write the old close (and its settle)
    into the new session (#164)."""
    if exch not in lifecycle._replay_close:
        return False
    opened = lifecycle._replay_opened_at.get(exch)
    if opened is None or session_date_of(opened) == session_date_of(now):
        return False
    lifecycle._replay_close.discard(exch)
    logger.warning(f"market_lifecycle: not replaying {exch}:close "
                   "— that session has ended")
    return True


def _hydrate_lifecycle_from_rows(
    rows: "list[tuple[str, str, datetime]]",
) -> "tuple[dict[str, datetime], dict[str, bool], set[str]]":
    """Pure helper — replay ``(exchange, event_type, fired_at)`` rows in
    ASCENDING ``fired_at`` order and reconstruct ``(last_close_at,
    settled_fired, open_pending)``. Split out from ``_hydrate_from_audit``
    (the DB-querying wrapper) so this can be unit-tested with plain
    tuples — no DB session needed, mirroring ``agent_engine.py``'s
    ``_hydrate_latch_from_rows`` convention.

    Replay semantics per exchange:
      - ``"open"``          — clears ``last_close_at``/``settled_fired``
                               (a fresh cycle begins; the close episode
                               before it is over) and marks the exchange
                               ``open_pending`` (its last-known transition
                               in this window is "open", with no close
                               seen yet).
      - ``"close"``         — sets ``last_close_at``, clears
                               ``settled_fired`` (a new close episode),
                               and clears ``open_pending`` (a close WAS
                               recorded for this open).
      - ``"close_settled"`` — sets ``settled_fired = True`` for the
                               CURRENT close episode and clears
                               ``open_pending`` defensively (implies a
                               close already happened).

    ``open_pending`` (P1-A companion fix, 2026-11-29 audit) — the set of
    exchanges whose LAST recorded event in the window is "open" with no
    subsequent "close"/"close_settled". The caller uses this to seed
    in-memory state so the real close transition — missed across a
    restart where the process crashed mid-close-handler, or never
    observed the transition at all — fires for real on the next poll,
    instead of being silently swallowed by the cold-start seeding path.
    See `_hydrate_from_audit`'s own comment for the full rationale.

    Rows must already be filtered to a bounded lookback window by the
    caller (no date/time logic here — purely the state-machine replay).
    """
    last_close: dict[str, datetime] = {}
    settled: dict[str, bool] = {}
    open_pending: set[str] = set()
    for exch, event_type, fired_at in rows:
        if not exch or fired_at is None:
            continue
        if event_type == "open":
            last_close.pop(exch, None)
            settled[exch] = False
            open_pending.add(exch)
        elif event_type == "close":
            last_close[exch] = fired_at
            settled[exch] = False
            open_pending.discard(exch)
        elif event_type == "close_settled":
            settled[exch] = True
            open_pending.discard(exch)
    return last_close, settled, open_pending
