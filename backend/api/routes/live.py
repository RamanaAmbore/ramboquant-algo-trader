"""
Live mode status — `/api/live/*`.

Dedicated status endpoint for the execution-mode toggles. Sprint 6
(D1) — on prod `effective_mode` is now strictly "HALT" or "LIVE"; on
dev it stays "DEV (paper-forced)", unchanged.

Endpoints
  GET  /api/live/status    — effective execution mode (HALT / LIVE / DEV)
"""

from __future__ import annotations

import msgspec
from litestar import Controller, get
from litestar.exceptions import HTTPException

from backend.api.auth_guard import admin_guard
from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger(__name__)


class LiveStatus(msgspec.Struct):
    branch: str               # current deploy_branch value
    enabled: bool             # True only on the main (prod) branch
    paper_trading_mode: bool  # current value of the master toggle (dev only, informational)
    effective_mode: str       # "HALT" or "LIVE" on prod; "DEV (paper-forced)" on dev
    shadow_mode: bool         # current value of shadow toggle (dev only, informational)
    # Sprint 6 (D1) — the prod kill switch, surfaced here the same way
    # Sprint 4 added it to `ExecutionModeResponse`. This route has no
    # frontend consumer today (confirmed via a repo-wide grep for
    # `api/live` in `frontend/src`), so this is additive for any future
    # caller/monitoring script, never a breaking field rename.
    halt_live_trading: bool = False


class LiveController(Controller):
    path = "/api/live"
    guards = [admin_guard]

    @get("/status")
    async def status(self) -> LiveStatus:
        """Sprint 6 (D1) — on prod, `effective_mode` is now a strict
        two-outcome string: "HALT" or "LIVE", never "PAPER"/"SHADOW".
        `paper_trading_mode`/`shadow_mode` are no longer consulted to
        DECIDE `effective_mode` on prod at all (mirrors
        `execution.py:_get_current_mode`'s own prod branch) — they're
        still read and returned as informational fields only, since
        they remain meaningful on dev (where `effective_mode` stays the
        pre-existing "DEV (paper-forced)" string, completely unchanged
        by this sprint)."""
        from backend.shared.helpers.utils import is_prod_branch, resolved_deploy_branch
        from backend.shared.helpers.settings import get_bool

        branch = resolved_deploy_branch() or "dev"
        is_prod = is_prod_branch()

        paper_trading_mode = get_bool("execution.paper_trading_mode", False)
        shadow_mode        = get_bool("execution.shadow_mode", False)
        halt_live_trading  = get_bool("execution.halt_live_trading", False) if is_prod else False

        if not is_prod:
            effective_mode = "DEV (paper-forced)"
        elif halt_live_trading:
            effective_mode = "HALT"
        else:
            effective_mode = "LIVE"

        return LiveStatus(
            branch=branch,
            enabled=is_prod,
            paper_trading_mode=paper_trading_mode,
            effective_mode=effective_mode,
            shadow_mode=shadow_mode,
            halt_live_trading=halt_live_trading,
        )
