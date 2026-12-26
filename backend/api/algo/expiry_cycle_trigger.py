"""One-minute trigger of the expiry close cycles (#110 R6).

The cycles used to stage only when the auto-close agent fired: on the
5-minute performance tick, behind the agent's cooldown. A missed or late tick
moved a cycle by minutes. This runs from the 30 s expiry watch loop instead,
at most once a minute per exchange, at instants derived from the RESOLVED
close, and calls the same `run_close_cycles` the agent action calls.

Idempotent from the order rows (exchange + cycle + leg) and serialised with
the agent action by `run_close_cycles`' staging lock, so both may run and a
restart loses nothing. It stages under the exchange's own close agent (same
`agent_id`, so its rows are the agent's rows) and only when that agent could
have run live: prod, agent not inactive, trade mode live, HALT off, no
simulator. The readiness and dead-man checks alert on those conditions.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger(__name__)

CLOSE_AGENT_SLUGS = {"MCX": "expiry-day-mcx-itm-auto-close",
                     "NFO": "expiry-day-nse-itm-auto-close"}
MIN_INTERVAL = timedelta(seconds=55)        # one pass a minute on the 30 s loop
IDLE_INTERVAL = timedelta(minutes=5)        # nothing expiring on the exchange: look again later
_LAST_RUN: dict[str, datetime] = {}
_IDLE_UNTIL: dict[str, datetime] = {}


def reset_trigger() -> None:
    _LAST_RUN.clear()
    _IDLE_UNTIL.clear()


async def _load_state() -> SimpleNamespace:
    """Close agent per exchange plus the switches that stop a live fire."""
    from sqlalchemy import select
    from backend.api.database import async_session
    from backend.api.models import Agent
    from backend.shared.helpers.settings import get_bool_fresh
    from backend.api.background_tasks.perf_refresh import _bg_is_sim_active
    async with async_session() as s:
        rows = (await s.execute(select(Agent.id, Agent.slug, Agent.name, Agent.status,
                                       Agent.trade_mode).where(
            Agent.slug.in_(tuple(CLOSE_AGENT_SLUGS.values()))))).all()
    by_slug = {r.slug: SimpleNamespace(id=r.id, slug=r.slug, name=r.name, status=r.status,
                                       trade_mode=r.trade_mode) for r in rows}
    return SimpleNamespace(
        agents={x: by_slug.get(slug) for x, slug in CLOSE_AGENT_SLUGS.items()},
        halt=bool(await get_bool_fresh("execution.halt_live_trading", False)),
        sim_active=bool(_bg_is_sim_active()))


def blocked_reason(state, exchange: str) -> str | None:
    agent = state.agents.get(exchange)
    if agent is None:
        return f"agent {CLOSE_AGENT_SLUGS[exchange]} is missing"
    if (agent.status or "").lower() == "inactive":
        return f"agent {agent.slug} is inactive"
    if (agent.trade_mode or "").lower() != "live":
        return f"agent {agent.slug} trade mode is '{agent.trade_mode}', not 'live'"
    if state.halt:
        return "HALT is on"
    if state.sim_active:
        return "a simulator is running"
    return None


def _make_engine(agent):
    from backend.api.algo.expiry import ExpiryEngine
    return ExpiryEngine(agent_id=agent.id, agent_slug=agent.slug)


async def _scan(engine, agent, shim, exchange: str) -> tuple[list | None, bool]:
    """(legs to close on `exchange`, any option expiring there today)."""
    from backend.api.algo.derivatives import _load_instruments_items
    from backend.api.algo.expiry_frame_flags import report_degraded_position_frames
    from backend.api.algo.expiry_scan_retry import report_unknown_moneyness, scan_with_retry
    await _load_instruments_items()
    legs = await scan_with_retry(engine, agent, shim, {exchange})
    if legs is None:
        return None, True
    report_unknown_moneyness(agent, engine, shim, {exchange})
    report_degraded_position_frames(agent, engine, shim, {exchange})
    expiring = [p for p in (engine.state.positions or [])
                if (p.exchange or "").upper() == exchange]
    return [p for p in legs if (p.exchange or "").upper() == exchange], bool(expiring)


async def expiry_cycle_trigger_once(now_utc: datetime | None = None, *, is_prod=None,
                                    close_resolver=None, load_state=_load_state,
                                    make_engine=_make_engine, scan=_scan,
                                    run=None) -> dict[str, int | None]:
    """One pass. Returns {exchange: cycle staged under, or None} for the
    exchanges it scanned this pass."""
    if is_prod is None:
        from backend.shared.helpers.utils import is_prod_branch as is_prod
    if not is_prod():
        return {}
    from zoneinfo import ZoneInfo
    from backend.api.algo.expiry_cycles import current_cycle, run_close_cycles
    if close_resolver is None:
        from backend.api.algo.expiry_cycle_offsets import resolved_close_utc as close_resolver
    now_utc = now_utc or datetime.now(timezone.utc)
    ist_now = now_utc.astimezone(ZoneInfo("Asia/Kolkata"))
    out: dict[str, int | None] = {}
    state = None
    for exchange in CLOSE_AGENT_SLUGS:
        close_utc = close_resolver(exchange, ist_now.date())
        mins = (close_utc - now_utc).total_seconds() / 60.0
        if current_cycle(mins) is None:
            continue
        last = _LAST_RUN.get(exchange)
        if (last is not None and now_utc - last < MIN_INTERVAL) or \
                now_utc < _IDLE_UNTIL.get(exchange, now_utc):
            continue
        if state is None:
            state = await load_state()
        why = blocked_reason(state, exchange)
        if why:
            logger.info(f"[EXPIRY-TRIGGER] {exchange}: not staging, {why}")
            _LAST_RUN[exchange] = now_utc
            continue
        agent = state.agents[exchange]
        shim = SimpleNamespace(now=ist_now, segment_flags={}, position_rows=[])
        engine = make_engine(agent)
        legs, expiring = await scan(engine, agent, shim, exchange)
        _LAST_RUN[exchange] = now_utc
        out[exchange] = None
        if not expiring:
            _IDLE_UNTIL[exchange] = now_utc + IDLE_INTERVAL
        if not legs:
            continue
        ran = await (run or run_close_cycles)(
            agent, engine, legs, shim,
            minutes_resolvers={exchange: lambda ctx, row, m=mins: m},
            close_resolver=lambda e, d, c=close_utc: c)
        out[exchange] = ran.get(exchange)
    return out
