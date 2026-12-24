"""Missing ``exchange_schedule`` gate membership (GAP-29, #25).

* A CURRENCY gate (CDS, BCD) whose hours come from the ``currency_hours``
  config (no literals), so those exchanges no longer ride the NON-MCX 15:30
  close.
* NCO inside the MCX gate (commodity exchanges from the registry).

Idempotent: the gate row is ``INSERT ... ON CONFLICT DO NOTHING`` (an existing,
possibly operator-edited, row is never rewritten) and the MCX membership
update only touches the ``source='system'`` default row, adding what is missing.
The CURRENCY gate's snapshot is owned by the lifecycle (``cds:close_settled``),
so ``sessions_with_snapshot_time_now`` skips it (``LIFECYCLE_SNAPSHOT_GATES``).
"""
from __future__ import annotations

from datetime import time

from backend.shared import exchanges as _exchanges

CURRENCY_GATE = "CURRENCY"
LIFECYCLE_SNAPSHOT_GATES = frozenset({CURRENCY_GATE})


def _hhmm(s) -> "time | None":
    try:
        h, m = str(s).split(":")[:2]
        return time(int(h), int(m))
    except (ValueError, TypeError):
        return None


def currency_seed_row(cfg: "dict | None" = None, reset_time: "time | None" = None) -> "dict | None":
    """The CURRENCY gate row from ``currency_hours``; None when the config has no
    complete session (nothing is invented)."""
    if cfg is None:
        from backend.shared.helpers.utils import config
        cfg = config.get("currency_hours", None)
    sessions = (cfg or {}).get("sessions") or [{"start": (cfg or {}).get("hours_start"),
                                                  "end": (cfg or {}).get("hours_end")}]
    opens = _hhmm(sessions[0].get("start"))
    closes = _hhmm(sessions[-1].get("end"))
    if not (opens and closes and _exchanges.CURRENCY_HOURS_EXCHANGES):
        return None
    return {
        "gate": CURRENCY_GATE, "exchanges": list(_exchanges.CURRENCY_HOURS_EXCHANGES),
        "session_name": "regular", "is_open": True, "open_time": opens, "close_time": closes,
        "snapshot_time": None,  # derived close + 15 (17:15)
        "snapshot_reset_time": reset_time, "weekdays": [0, 1, 2, 3, 4], "source": "system",
    }


_INSERT_SQL = """
    INSERT INTO exchange_schedule
        (gate, exchanges, date, weekdays, session_name, is_open, open_time, close_time,
         snapshot_time, snapshot_reset_time, reason, source)
    VALUES
        (:gate, :exchanges, NULL, :weekdays, :session_name, :is_open, :open_time, :close_time,
         :snapshot_time, :snapshot_reset_time, NULL, :source)
    ON CONFLICT ON CONSTRAINT uq_exchange_schedule_gate_date_session DO NOTHING
"""

_MCX_MEMBERS_SQL = """
    UPDATE exchange_schedule
    SET exchanges = exchanges || ARRAY(
        SELECT x FROM unnest(CAST(:wanted AS varchar[])) AS x WHERE x <> ALL(exchanges))
    WHERE gate = 'MCX' AND date IS NULL AND session_name = 'regular' AND source = 'system'
      AND NOT (CAST(:wanted AS varchar[]) <@ exchanges)
"""


async def seed_missing_gates(session, reset_time: "time | None" = None) -> None:
    """Run inside the caller's ``session.begin()`` block (seed_and_warm)."""
    from sqlalchemy import text as _text
    row = currency_seed_row(reset_time=reset_time)
    if row is not None:
        await session.execute(_text(_INSERT_SQL), row)
    await session.execute(_text(_MCX_MEMBERS_SQL), {"wanted": list(_exchanges.COMMODITY_EXCHANGES)})
