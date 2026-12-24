"""`trade_fills` — append-only, one row per real broker fill.

Every fill the broker reports through its trade book (platform agent,
manual-in-platform, or placed directly in the broker app) lands here once,
with origin attribution. Writers (all through `algo/trade_fills.py`): the `trades()` poll
(source='poll'), the Console-tradebook reconcile (`algo/trade_fill_reconcile.py`,
source='reconcile') and the Groww derived-from-order path (`algo/trade_fill_derived.py`,
source='derived_from_order'); read by the history route and MCP tool.

Account key: `account_key` holds the MASKED account string (`mask_account()`),
and only for an account registered via `register_accounts()` — a registered
mask is provably unique across accounts. An unregistered account is never
written (its scalar mask may collide with another account's, and
`ON CONFLICT DO NOTHING` would then silently drop real fills). The raw account
id is used only in-memory to resolve origin and is never stored.

SSOT guard: this table is a fill LOG, not a P&L / NAV source. No NAV, position,
holding or snapshot module may import it (`test_trade_fills_2026_12_20.py`).
"""
from __future__ import annotations

from datetime import date, datetime, timezone
from typing import Optional

from sqlalchemy import JSON, Date, DateTime, Index, Integer, Numeric, String, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from backend.api.database import Base


class TradeFill(Base):
    __tablename__ = "trade_fills"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    broker: Mapped[str] = mapped_column(String(16), nullable=False)          # kite | dhan | groww
    account_key: Mapped[str] = mapped_column(String(16), nullable=False)     # MASKED, registered accounts only
    trade_id: Mapped[str] = mapped_column(String(64), nullable=False)
    order_id: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    # Exchange-side order id (Kite `exchange_order_id`, Dhan `exchangeOrderId`, Console tradebook
    # order id). NULL when the broker payload does not carry it; never invented. Rows written
    # before 2026-12-24 stay NULL. Deliberately unindexed (GAP-42).
    exchange_order_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    exchange: Mapped[str] = mapped_column(String(8), nullable=False, default="")
    symbol: Mapped[str] = mapped_column(String(64), nullable=False)
    product: Mapped[str] = mapped_column(String(8), nullable=False, default="")
    side: Mapped[str] = mapped_column(String(4), nullable=False)             # BUY | SELL
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    price: Mapped[float] = mapped_column(Numeric(16, 4), nullable=False)
    filled_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    session_date: Mapped[date] = mapped_column(Date, nullable=False)
    # 'agent:<name>' | 'manual-platform' | 'broker-direct' | 'unknown'
    origin: Mapped[str] = mapped_column(String(96), nullable=False, default="unknown")
    algo_order_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)   # no FK, by design
    source: Mapped[str] = mapped_column(String(24), nullable=False, default="poll")      # poll|reconcile|derived_from_order
    quality: Mapped[str] = mapped_column(String(12), nullable=False, default="live")     # live|delayed|backfilled
    context: Mapped[Optional[dict]] = mapped_column(JSONB().with_variant(JSON(), "sqlite"), nullable=True)
    captured_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )

    __table_args__ = (
        UniqueConstraint("broker", "account_key", "trade_id", name="uq_trade_fills_broker_acct_trade"),
        Index("ix_trade_fills_session_date", "session_date"),
        Index("ix_trade_fills_symbol", "symbol"),
        Index("ix_trade_fills_order_id", "order_id"),
    )
