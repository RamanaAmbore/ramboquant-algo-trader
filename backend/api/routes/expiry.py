"""Expiry close plan endpoint (#110, #126).

GET /api/expiry/close-plan?exchange=ALL|MCX|NFO
    The backend close plan the Expiry-close grid renders: per exchange the
    resolved close, every option leg expiring today with its moneyness
    (incl. ITM+buffer), netting pair, quantity still to close, reason and
    close-order status. See `backend/api/algo/expiry_close_plan.py`.

Accounts are always masked in the plan; rows are joined on `leg_key`
(`backend/api/helpers/leg_key.py`), which the positions payload carries too.
A trader sees only the accounts in scope.

With `underlying` (and optionally `expiry`, `accounts`; comma-separated) the
response is the read-only PREVIEW of that selection as if its expiry were
today (`backend/api/algo/expiry_close_preview.py`, #146).
"""

from __future__ import annotations

from functools import partial

from litestar import Controller, Request, get
from litestar.exceptions import HTTPException

from backend.api.cache import get_or_fetch
from backend.api.rbac import cap_guard
from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger(__name__)

PLAN_CACHE_KEY = "expiry_close_plan"
PLAN_TTL_SECONDS = 10


class ExpiryController(Controller):
    path = "/api/expiry"
    guards = [cap_guard("view_all_books")]

    @get("/close-plan")
    async def close_plan(self, request: Request, exchange: str = "ALL", underlying: str | None = None,
                         expiry: str | None = None, accounts: str | None = None) -> dict:
        from backend.api.algo.expiry_close_plan import build_plan, exchanges_for, present
        try:
            exchanges_for(exchange)
        except ValueError:
            raise HTTPException(status_code=400, detail=f"exchange must be ALL, MCX or NFO, not {exchange!r}")
        allowed = await _allowed_accounts(request)
        if not (underlying or "").strip():
            plan = await get_or_fetch(PLAN_CACHE_KEY, build_plan, PLAN_TTL_SECONDS)
            return present(plan, exchange, allowed)
        from backend.api.algo.expiry_close_preview import build_preview, parse_selection
        root, dates = parse_selection(underlying, expiry)
        plan = await get_or_fetch(f"{PLAN_CACHE_KEY}:{root}:{','.join(dates)}",
                                  partial(build_preview, root, dates), PLAN_TTL_SECONDS)
        return present(plan, exchange, _narrow(allowed, accounts, plan))


def _narrow(allowed: list[str] | None, picked: str | None, plan: dict) -> list[str] | None:
    """The viewer's scope narrowed to the page's account filter. A picked
    account never widens the scope. A masked pick (`Z1####`) matches its mask."""
    want = {a.strip().upper() for a in (picked or "").split(",") if a.strip()}
    if not want:
        return allowed
    from backend.api.algo.expiry_close_plan import REAL_ACCOUNT
    from backend.shared.helpers.utils import mask_account
    pool = allowed if allowed is not None else [
        leg.get(REAL_ACCOUNT) for ex in plan.get("exchanges") or [] for leg in ex["legs"]]
    return [a for a in pool if str(a).upper() in want or mask_account(str(a)).upper() in want]


async def _allowed_accounts(request) -> list[str] | None:
    """None = every account; a trader gets the accounts in scope."""
    from backend.api.rbac import (
        normalise_role, resolve_role_from_connection, user_scope_for_connection)
    if normalise_role(resolve_role_from_connection(request)) != "trader":
        return None
    allowed, _ = await user_scope_for_connection(request)
    return list(allowed or [])
