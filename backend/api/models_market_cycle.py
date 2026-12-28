"""`market_cycle_runs`: one row per (cycle_code, cycle_date, task), the framework's durable
restart contract (docs/features/market-cycle-framework.md B.1). Branch-local table."""
from __future__ import annotations

from datetime import date, datetime
from typing import Optional

from sqlalchemy import Date, DateTime, Index, Integer, String, Text, func, text
from sqlalchemy.orm import Mapped, mapped_column

from backend.api.database import Base


class MarketCycleRun(Base):
    __tablename__ = "market_cycle_runs"
    __table_args__ = (
        Index("ix_mcr_open", "cycle_date", "status", postgresql_where=text(
            "status IN ('pending','waiting','running','not_applicable','blocked')")),
        Index("ix_mcr_stage", text("cycle_date DESC"), "stage"),
    )

    cycle_code: Mapped[str] = mapped_column(String(2), primary_key=True, server_default="IN")
    cycle_date: Mapped[date] = mapped_column(Date, primary_key=True)
    task: Mapped[str] = mapped_column(String(64), primary_key=True)
    stage: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default="pending")
    wait_reason: Mapped[Optional[str]] = mapped_column(String(24))
    blocked_by: Mapped[Optional[str]] = mapped_column(String(64))
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    trigger_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    window_end_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    first_started_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    last_started_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    last_finished_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    last_success_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    next_attempt_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    last_duration_ms: Mapped[Optional[int]] = mapped_column(Integer)
    last_error: Mapped[Optional[str]] = mapped_column(Text)
    detail: Mapped[Optional[str]] = mapped_column(Text)
    alerted_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    resume_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    interruptions: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


# A table built before the cycle code existed (dev database only). Rows are kept as IN.
# The key is swapped only when the code is not in it, so every start may run both.
_UPGRADE = (
    "ALTER TABLE market_cycle_runs "
    "ADD COLUMN IF NOT EXISTS cycle_code VARCHAR(2) NOT NULL DEFAULT 'IN'",
    """DO $$
DECLARE pk text;
BEGIN
  SELECT c.conname INTO pk FROM pg_constraint c
   WHERE c.conrelid = 'market_cycle_runs'::regclass AND c.contype = 'p'
     AND NOT EXISTS (SELECT 1 FROM pg_attribute a WHERE a.attrelid = c.conrelid
                     AND a.attnum = ANY (c.conkey) AND a.attname = 'cycle_code');
  IF pk IS NOT NULL THEN
    EXECUTE format('ALTER TABLE market_cycle_runs DROP CONSTRAINT %I, '
                   'ADD PRIMARY KEY (cycle_code, cycle_date, task)', pk);
  END IF;
END $$""",
)


async def upgrade_run_table(conn) -> None:
    """Idempotent; after `create_all`, in the same transaction."""
    for statement in _UPGRADE:
        await conn.execute(text(statement))
