"""`market_cycle_runs`: one row per (cycle_date, activity), the framework's durable
restart contract (docs/features/market-cycle-framework.md B.1). Branch-local table."""
from __future__ import annotations

from datetime import date, datetime
from typing import Optional

from sqlalchemy import Date, DateTime, Integer, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column

from backend.api.database import Base


class MarketCycleRun(Base):
    __tablename__ = "market_cycle_runs"

    cycle_date: Mapped[date] = mapped_column(Date, primary_key=True)
    activity: Mapped[str] = mapped_column(String(64), primary_key=True)
    bucket: Mapped[str] = mapped_column(String(32), nullable=False)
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
    lease_owner: Mapped[Optional[str]] = mapped_column(String(96))
    lease_expires_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    heartbeat_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    child_pid: Mapped[Optional[int]] = mapped_column(Integer)
    resume_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    interruptions: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
