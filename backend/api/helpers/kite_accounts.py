"""Single definition of "which broker accounts are Kite".

Replaces three hand-copied `broker_id in ('zerodha_kite', 'kite')` filters
(`background._pnl_gap_kite_accounts`, `entry_baseline_reconcile._tr_kite_accounts`,
`scripts/kite_console_pnl_sync.load_active_kite_accounts`).
"""
from __future__ import annotations

KITE_BROKER_IDS: tuple[str, ...] = ("zerodha_kite", "kite")


def is_kite_broker_id(broker_id: "str | None") -> bool:
    return broker_id in KITE_BROKER_IDS


def active_kite_select():
    """SELECT of active Kite `BrokerAccount` rows (SQL-side filter)."""
    from sqlalchemy import select
    from backend.api.models import BrokerAccount

    return select(BrokerAccount).where(
        BrokerAccount.is_active.is_(True),
        BrokerAccount.broker_id.in_(KITE_BROKER_IDS),
    )


async def active_kite_accounts(session) -> "tuple[list[str], int]":
    """`(sorted raw Kite account codes, count of non-Kite active accounts)`."""
    from sqlalchemy import select
    from backend.api.models import BrokerAccount

    rows = (await session.execute(
        select(BrokerAccount).where(BrokerAccount.is_active.is_(True))
    )).scalars().all()
    kite = sorted({r.account for r in rows if is_kite_broker_id(r.broker_id)})
    return kite, len(rows) - sum(1 for r in rows if is_kite_broker_id(r.broker_id))
