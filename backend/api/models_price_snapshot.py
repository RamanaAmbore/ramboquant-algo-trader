"""`price_snapshot`: one stored closing price per (exchange, symbol, session_date), #141.

`symbol` is the resolved contract (never a virtual root). `price` NULL means "in the set
of this session, not yet priced". Branch-local table, kept 30 days."""
from __future__ import annotations

from datetime import date, datetime
from typing import Optional

from sqlalchemy import Boolean, Date, DateTime, Index, Numeric, String, false
from sqlalchemy.orm import Mapped, mapped_column

from backend.api.database import Base


class PriceSnapshot(Base):
    __tablename__ = "price_snapshot"
    __table_args__ = (Index("ix_price_snapshot_session", "session_date"),)

    exchange: Mapped[str] = mapped_column(String(16), primary_key=True)
    symbol: Mapped[str] = mapped_column(String(64), primary_key=True)
    session_date: Mapped[date] = mapped_column(Date, primary_key=True)
    price: Mapped[Optional[float]] = mapped_column(Numeric(16, 4))
    captured_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    settled: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=false())
    source: Mapped[Optional[str]] = mapped_column(String(16))
