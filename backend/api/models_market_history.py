"""Append-only dated history of the Market summary and Market outlook.

`market_report` / `market_outlook` stay single id=1 "latest" rows (every reader
unchanged). These tables keep one row per `cycle_date` so each day's text survives
for later pattern analysis. Written only by `backend/api/helpers/market_history.py`.
`input_hash` is a sha256 of the prompt inputs (never the text itself).
"""
from __future__ import annotations

from datetime import date, datetime, timezone
from typing import Optional

from sqlalchemy import Date, DateTime, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from backend.api.database import Base


class _HistoryMixin:
    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    cycle_date: Mapped[date] = mapped_column(Date, nullable=False, unique=True)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    generated_by: Mapped[str] = mapped_column(String(16), nullable=False, default="ai")  # ai | digest | fallback
    model: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="ok")
    input_hash: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc))


class MarketReportHistory(_HistoryMixin, Base):
    __tablename__ = "market_report_history"


class MarketOutlookHistory(_HistoryMixin, Base):
    __tablename__ = "market_outlook_history"
