"""
Per-role / per-user account lookups for fan-out live actions.

Moved verbatim from actions_live.py (no behaviour change); actions_live re-exports
every name. The orchestrating _al_resolve_scope_accounts stays in actions_live so
patches of the lookups resolve there. This module never imports from actions_live.
"""

from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger("backend.api.algo.actions_live")


async def _al_accounts_for_trader_role() -> "list[str]":
    """Every account assigned to a trader-role user, deduped. `trader` is
    the only role with a real per-user `assigned_accounts` list — every
    other role is firm-wide and sees all accounts regardless of list
    contents (`_FIRM_WIDE_ROLES` in `rbac.py`), so "accounts for role=X"
    has no well-defined answer for any role other than trader."""
    from sqlalchemy import select as _sql_select
    from backend.api.database import async_session
    from backend.api.models import User
    async with async_session() as s:
        rows = (await s.execute(
            _sql_select(User.assigned_accounts).where(User.role == "trader")
        )).scalars().all()
    accts: set[str] = set()
    for lst in rows:
        for a in (lst or []):
            if a:
                accts.add(str(a))
    return sorted(accts)


async def _al_accounts_for_trader_user(username: str) -> "list[str]":
    """One trader-role user's own `assigned_accounts`. Raises ValueError
    for an unknown user or a user whose role isn't trader — same
    well-definedness reasoning as `_al_accounts_for_trader_role`: a
    firm-wide role's `assigned_accounts` list is unused/irrelevant to
    that user's real visibility, so narrowing to it would silently
    under- or over-scope relative to what the operator actually sees."""
    from sqlalchemy import select as _sql_select
    from backend.api.database import async_session
    from backend.api.models import User
    async with async_session() as s:
        row = (await s.execute(
            _sql_select(User.role, User.assigned_accounts)
            .where(User.username == username)
        )).first()
    if row is None:
        raise ValueError(f"scope=user: no such user {username!r}")
    role, assigned = row
    if (role or "").strip().lower() != "trader":
        raise ValueError(
            f"scope=user is only well-defined for a trader-role user — "
            f"{username!r} has role={role!r}, which is firm-wide and has "
            "no per-user account list to narrow to"
        )
    return sorted({str(a) for a in (assigned or []) if a})
