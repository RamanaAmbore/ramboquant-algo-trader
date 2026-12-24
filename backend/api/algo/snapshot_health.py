"""Post-close snapshot health check (GAP-20, #25).

Runs after each `<exch>:close_settled` snapshot. Two checks over the session's
`daily_book` positions rows for the closing gate:

1. Missing batch: an account with snapshot rows (any kind) in the previous
   LOOKBACK_DAYS but none at all for today's session. Per account, so a
   flattened segment is not a finding.
2. prev_close ~ ltp: most rows carry prev_close equal to ltp, so the next
   session's Day P&L would read ~0 (the prev_close pin or the close capture
   went wrong).

Findings go through `calendar_alert` (an alert-tagged CRITICAL record); this
module never routes channels. Pure
evaluation is separated from the DB read so it is testable without a DB.
"""
from __future__ import annotations

from datetime import date, timedelta

from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger(__name__)

LOOKBACK_DAYS = 7
FLAT_RATIO_MIN_ROWS = 5
FLAT_RATIO_THRESHOLD = 0.8

_KINDS = "('positions', 'positions_empty', 'holdings', 'funds')"
_FLAT_SQL = """
    SELECT account, exchange, COUNT(*) AS n,
           SUM(CASE WHEN ltp > 0 AND prev_close > 0
                     AND ABS(prev_close - ltp) <= ltp * 0.000001 THEN 1 ELSE 0 END) AS flat
    FROM daily_book WHERE kind = 'positions' AND date = :d
    GROUP BY account, exchange
"""
# Presence is per ACCOUNT over every snapshot kind (positions, the confirmed-empty
# marker, holdings, funds): an account that simply flattened a segment has no
# positions rows there, which is not a missing batch.
_PRESENT_SQL = f"SELECT DISTINCT account FROM daily_book WHERE kind IN {_KINDS} AND date = :d"
_EXPECTED_SQL = (f"SELECT DISTINCT account FROM daily_book WHERE kind IN {_KINDS} "
                 "AND date >= :lo AND date < :d")


def _gate(exchange) -> str:
    from backend.shared.exchanges import is_commodity_exchange
    return "MCX" if is_commodity_exchange(exchange) else "NON-MCX"


def evaluate(gate: str, flat_rows, present_accounts, expected_accounts) -> list[str]:
    """Findings for one gate. flat_rows: (account, exchange, n, flat) of today's
    positions rows; present/expected: iterables of account ids."""
    findings: list[str] = []
    for acct in sorted(set(expected_accounts) - set(present_accounts)):
        findings.append(f"no snapshot rows at all for account {acct} in today's session")
    n_tot = sum(int(n) for a, e, n, f in flat_rows if _gate(e) == gate)
    flat = sum(int(f or 0) for a, e, n, f in flat_rows if _gate(e) == gate)
    if n_tot >= FLAT_RATIO_MIN_ROWS and flat / n_tot >= FLAT_RATIO_THRESHOLD:
        findings.append(f"{flat}/{n_tot} {gate} position rows have prev_close == ltp (Day P&L would read ~0)")
    return findings


async def _load(session_date: date):
    from sqlalchemy import text
    from backend.api.database import async_session
    async with async_session() as s:
        flat = (await s.execute(text(_FLAT_SQL), {"d": session_date})).fetchall()
        present = (await s.execute(text(_PRESENT_SQL), {"d": session_date})).fetchall()
        exp = (await s.execute(text(_EXPECTED_SQL), {
            "d": session_date, "lo": session_date - timedelta(days=LOOKBACK_DAYS)})).fetchall()
    return [tuple(r) for r in flat], [r[0] for r in present], [r[0] for r in exp]


async def check_close_snapshot(exchange: str, event_type: str = "close_settled") -> list[str]:
    """Lifecycle handler. Never raises; returns the findings (empty = healthy)."""
    if exchange.lower() == "cds":
        return []
    try:
        from backend.api.algo.expiry_freeze import session_date_of
        from backend.api.algo.snapshot_replay_guard import gate_of_exchange
        from backend.shared.helpers.date_time_utils import timestamp_indian
        sd = session_date_of(timestamp_indian())
        gate = gate_of_exchange(exchange)
        flat, present, expected = await _load(sd)
        findings = evaluate(gate, flat, present, expected)
        if findings:
            from backend.api.helpers.calendar_alert import emit_calendar_alert
            emit_calendar_alert("close_snapshot_health", "Close snapshot health",
                                findings, f"Close snapshot ({exchange})")
        return findings
    except Exception as e:
        logger.warning(f"snapshot_health[{exchange}:{event_type}] check failed: {e}")
        return []
