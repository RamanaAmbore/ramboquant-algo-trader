"""Shared fakes of the maintenance tests: a recording DB session (every statement, in
order), the settings every retention body reads, and the expected nightly statements."""
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, MagicMock, patch

from backend.api import database

DAYS = {
    "retention.algo_events_days": 30, "retention.algo_order_events_days": 90,
    "retention.auth_tokens_days": 7, "retention.audit_log_days": 365,
    "retention.visitor_log_days": 90, "retention.impersonation_events_days": 365,
    "retention.admin_email_events_days": 90, "retention.perf_snapshots_days": 365,
    "mcp.audit_retention_days": 90, "simulator.iteration_retention_days": 30,
}


def _older(table: str, column: str, days: int) -> str:
    return f"DELETE FROM {table} WHERE {column} < now() - interval '{days} days'"


# table -> (statement prefix every nightly pass must issue)
EXPECTED = {
    "persistence": [
        _older("ohlcv_daily", "date", 1825), _older("instruments_snapshot", "date", 7),
        _older("intraday_bars", "date", 90), _older("movers_snapshots", "date", 7),
        "DELETE FROM price_snapshot WHERE session_date < :d",
        _older("algo_events", "timestamp", 30), _older("algo_order_events", "ts", 90),
        "DELETE FROM auth_tokens WHERE expires_at < now() - interval '7 days'",
    ],
    "audit_log": [_older("audit_log", "created_at", 365)],
    "visitor_log": [_older("visitor_log", "created_at", 90)],
    "impersonation": [_older("impersonation_events", "started_at", 365)],
    "admin_email": [_older("admin_email_events", "created_at", 90)],
    "perf_snapshots": [_older("perf_snapshots", "captured_at", 365)],
    "mcp_audit": [_older("mcp_audit", "created_at", 90)],
    "sim": ["DELETE FROM algo_orders WHERE algo_orders.mode =",
            "DELETE FROM agent_events WHERE agent_events.sim_mode IS",
            "DELETE FROM sim_iterations WHERE sim_iterations.started_at <"],
    "app_messages": ["DELETE FROM app_messages WHERE retain_until IS NOT NULL "
                     "AND retain_until <= :today"],
}


class Db:
    """`statements` holds (sql, commits seen when issued); `fail` makes a matching one raise."""

    def __init__(self):
        self.statements, self.commits, self.fail = [], 0, ""

    def factory(self):
        session = MagicMock()

        async def execute(stmt, params=None):
            sql = " ".join(str(stmt).split())
            if self.fail and self.fail in sql:
                raise RuntimeError("db down")
            self.statements.append(sql)
            return MagicMock(rowcount=1)

        async def commit():
            self.commits += 1

        session.execute = execute
        session.commit = commit

        @asynccontextmanager
        async def cm():
            yield session

        return cm()

    def matching(self, prefix: str) -> list:
        return [s for s in self.statements if s.startswith(prefix)]


@asynccontextmanager
async def recording(days: "dict | None" = None):
    db, values = Db(), dict(DAYS if days is None else days)
    with patch.object(database, "async_session", db.factory), \
            patch("backend.shared.helpers.settings.get_int",
                  lambda key, default=0: values.get(key, default)):
        yield db


def task_clock(key: str) -> str:
    """HH:MM at which the market cycle starts `key` (the night after 28 Dec 2026)."""
    from datetime import date
    from backend.api.algo import market_cycle as mc
    return f"{mc.engine().cycle.tasks[key].at(date(2026, 12, 28)):%H:%M}"
