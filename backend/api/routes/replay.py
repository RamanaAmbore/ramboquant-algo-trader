"""
Replay / backtest control plane — `/api/replay/*`.

Feeds historical Kite OHLCV candles through the agent engine at an
accelerated playback rate. Available on both dev and prod branches
(gated by `cap_in_<branch>.replay`).

Endpoints
  GET  /api/replay/status         — driver snapshot
  POST /api/replay/start          — begin a replay run
  POST /api/replay/stop           — halt the replay
  GET  /api/replay/results        — agent fire results from the run
  GET  /api/replay/orders/recent  — recent mode='replay' algo orders
  POST /api/replay/clear          — wipe replay rows from agent_events + algo_orders
"""

from __future__ import annotations

from datetime import date
from typing import Optional

from backend.shared.helpers.utils import resolved_deploy_branch
import msgspec
from litestar import Controller, Request, get, post
from litestar.exceptions import HTTPException
from sqlalchemy import delete as sql_delete, desc, select

from backend.api.algo.replay.driver import get_replay_driver
from backend.api.auth_guard import admin_guard, auth_or_demo_guard
from backend.api.database import async_session
from backend.api.models import AgentEvent, AlgoOrder
from backend.api.routes.execution import ModeSessionConflict, ensure_session_actor_allowed
from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger(__name__)


# ---------------------------------------------------------------------------
# Schemas
# ---------------------------------------------------------------------------

class ReplayStartRequest(msgspec.Struct):
    symbols: list[str]
    date_from: str        # ISO date string YYYY-MM-DD
    date_to: str          # ISO date string YYYY-MM-DD
    interval: str = "5minute"
    rate_ms: int = 100
    agent_ids: Optional[list[int]] = None
    spread_pct: float = 0.10
    # Sprint 14 (D3) — admin/designated-only (`execution._FORCE_ROLES`)
    # override to take over the system-wide sim/replay session lock from
    # whoever currently holds it.
    force: bool = False


class ReplayStatusResponse(msgspec.Struct):
    active: bool
    started_at: Optional[str]
    tick_index: int
    total_ticks: int
    rate_ms: int
    date_from: Optional[str]
    date_to: Optional[str]
    interval: str
    agent_ids: Optional[list[int]]
    symbols: list[str]
    results_count: int
    enabled: bool
    branch: str


class ReplayResultRow(msgspec.Struct):
    tick_index: int
    timestamp: Optional[str]
    agent_slug: str
    agent_name: str
    event_type: str
    detail: Optional[str]


# ---------------------------------------------------------------------------
# Controller
# ---------------------------------------------------------------------------

class ReplayController(Controller):
    path = "/api/replay"
    guards = [admin_guard]

    @get("/status", guards=[auth_or_demo_guard])
    async def status(self) -> dict:
        from backend.shared.helpers.utils import is_enabled, config
        drv = get_replay_driver()
        snap = drv.snapshot()
        snap["enabled"] = is_enabled("replay")
        snap["branch"] = resolved_deploy_branch() or "dev"
        return snap

    @post("/start")
    async def start(self, data: ReplayStartRequest, request: Request) -> dict:
        try:
            d_from = date.fromisoformat(data.date_from)
            d_to = date.fromisoformat(data.date_to)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=f"Invalid date: {e}")

        payload = getattr(request.state, "token_payload", {}) or {}
        drv = get_replay_driver()
        try:
            return await drv.start(
                symbols=data.symbols,
                date_from=d_from,
                date_to=d_to,
                interval=data.interval,
                rate_ms=data.rate_ms,
                agent_ids=data.agent_ids,
                spread_pct=data.spread_pct,
                force=bool(data.force),
                user=payload.get("sub"),
                role=payload.get("role"),
            )
        except (RuntimeError, ValueError) as e:
            raise HTTPException(status_code=400, detail=str(e))
        except ModeSessionConflict as e:
            raise HTTPException(
                status_code=409,
                detail=(f"{e.mode} session owned by {e.owner} since "
                        f"{e.started_at}; stop it or pass force=true (admin/designated)"),
            )

    @post("/stop")
    async def stop(self, request: Request) -> dict:
        """
        G5 (audit iteration 2) — ownership gate, mirroring the identical
        fix on `SimulatorController.stop()`. `admin_guard` already
        admits exactly `_FORCE_ROLES` (`admin`/`designated`) on this
        whole controller, so every caller that can reach this route over
        HTTP is force-capable by construction — this is defense in
        depth should that guard ever widen, not a reachable 409 in
        production today. See `execution.ensure_session_actor_allowed()`
        for the full rule.
        """
        drv = get_replay_driver()
        payload = getattr(request.state, "token_payload", {}) or {}
        try:
            ensure_session_actor_allowed(
                drv._session_value, payload.get("sub"), payload.get("role"),
            )
        except ModeSessionConflict as e:
            raise HTTPException(
                status_code=409,
                detail=(f"{e.mode} session owned by {e.owner} since "
                        f"{e.started_at}; ask them to stop it, or use an "
                        f"admin/designated account"),
            )
        return await drv.stop()

    @get("/results")
    async def results(self) -> list[dict]:
        drv = get_replay_driver()
        return drv.results()

    @get("/orders/recent")
    async def recent_orders(self, limit: int = 50) -> list[dict]:
        limit = min(max(1, limit), 200)
        async with async_session() as s:
            rows = (await s.execute(
                select(AlgoOrder)
                .where(AlgoOrder.mode == "replay")
                .order_by(desc(AlgoOrder.created_at))
                .limit(limit)
            )).scalars().all()
        return [
            {
                "id": r.id,
                "account": r.account,
                "symbol": r.symbol,
                "exchange": r.exchange,
                "side": r.transaction_type,
                "quantity": r.quantity,
                "initial_price": r.initial_price,
                "status": r.status,
                "mode": r.mode,
                "detail": r.detail,
                "created_at": r.created_at.isoformat() if r.created_at else None,
            }
            for r in rows
        ]

    @post("/clear")
    async def clear(self) -> dict:
        async with async_session() as s:
            r1 = await s.execute(
                sql_delete(AlgoOrder).where(AlgoOrder.mode == "replay")
            )
            await s.commit()
        return {"deleted_orders": r1.rowcount}
