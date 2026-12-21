"""Execution-mode pure helpers: session dict/exception, identity/lock-role checks, replay/sim start helpers and session listing queries.

Extracted verbatim from the routes facade (no behaviour change); the facade re-exports every name.
"""
from __future__ import annotations
import uuid
from datetime import datetime, timezone
from litestar.exceptions import HTTPException


# Process-boot identifier — generated once at import time. Used by
# `release_stale_sessions_on_boot()` to distinguish "this process's own
# live session" from a session row left behind by a crashed/restarted
# process (sim/replay drivers are purely in-memory, so a session whose
# `boot_id` doesn't match THIS process's own boot can never still be
# legitimately running).
BOOT_ID = str(uuid.uuid4())


_SESSION_KEY = "execution.active_session"


# F3/P2-2 (audit iteration 1) — roles allowed to force-displace someone
# else's session. `admin_guard` (the guard actually protecting every
# route in this module) admits `role in ("designated", "admin")` —
# `designated` is the firm-owner tier ABOVE `admin`, not a separate,
# lesser one. Every force/override check in this module reads this one
# tuple rather than re-deriving its own, so a future privileged role
# only ever needs to be added here once.
_FORCE_ROLES = ("admin", "designated")


def _can_force(role: "str | None") -> bool:
    return role in _FORCE_ROLES


class ModeSessionConflict(Exception):
    """Raised by `acquire_mode_session()`/`_cas_acquire()` (and by the
    shared release-side gate `ensure_session_release_allowed()`/
    `_ensure_opposite_driver_release_allowed()`) when the session is
    held by someone ELSE and the caller didn't pass a valid
    `force=True` from an `admin`/`designated` role (`_FORCE_ROLES`).

    Deliberately subclasses plain `Exception` — NOT `RuntimeError`,
    `ValueError`, or `SimGuardError` (the pre-existing sim-driver
    precondition-failure exception). Several route handlers already map
    `RuntimeError`/`ValueError`/`SimGuardError` to HTTP 400; if this
    subclassed any of those, the 409 this exception is meant to produce
    would be silently swallowed into a 400. Route handlers must add an
    explicit `except ModeSessionConflict` branch.
    """

    def __init__(
        self, *, owner: "str | None", mode: "str | None",
        started_at: "str | None", owner_role: "str | None" = None,
    ) -> None:
        self.owner = owner
        self.mode = mode
        self.started_at = started_at
        self.owner_role = owner_role
        super().__init__(f"{mode} session owned by {owner} since {started_at}")


def _session_dict(
    mode: str, user: "str | None", role: "str | None",
    *, boot_id: "str | None" = None, started_at: "str | None" = None,
) -> dict:
    return {
        "mode": mode,
        "owner": user,
        "owner_role": role,
        "started_at": started_at or datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "boot_id": boot_id if boot_id is not None else BOOT_ID,
    }


def _sm_resolve_identity(request: "Request | None") -> "tuple[str | None, str | None]":
    """`set_mode()` helper — resolve the caller's identity the same way
    the Sprint 14 simulator/replay routes already do (see
    `SimulatorController.start()` / `ReplayController.start()`) —
    `token_payload` is stashed on `request.state` by the auth
    middleware. `request` defaults to None so a direct, non-HTTP call
    (as every pre-Sprint-15 test in this module makes) still works; such
    a caller simply resolves to an anonymous user/role, which is fine
    for every target except a genuine `force=true` admin takeover, or
    (iteration 3) an attempt to toggle LIVE/HALT — see
    `_can_toggle_live_lock()`."""
    payload: dict = {}
    if request is not None:
        payload = getattr(request.state, "token_payload", {}) or {}
    return payload.get("sub"), payload.get("role")


def _can_toggle_live_lock(role: "str | None") -> bool:
    """Iteration 3 — the ONE role check that decides whether a caller may
    lock (HALT) or unlock (LIVE) live trading. Shared by `set_mode()`'s
    own enforcement gate, `get_mode()`'s `can_toggle_live_lock` field and
    `set_mode()`'s own POST response, so the three can never disagree.

    Narrower than `admin_guard` (which still gates every route on this
    controller, including every dev-only target) and narrower than
    `_FORCE_ROLES` (admin+designated, used for session-ownership
    takeovers) — only `designated` may flip the prod kill switch."""
    return role == "designated"


def _sm_require_live_lock_role(target: str, role: "str | None") -> None:
    """`set_mode()` helper — refuses a non-`designated` caller BEFORE any
    session-acquire or settings-write side effect. Scoped to the `live`/
    `halt` targets only (both already prod-only, absent from
    `_DEV_MODES`); every dev-only target keeps using the controller-level
    `admin_guard` (admin+designated) unchanged — this does not widen or
    narrow anything for paper/shadow/sim/replay/idle."""
    if target in ("live", "halt") and not _can_toggle_live_lock(role):
        raise HTTPException(
            status_code=403,
            detail="Only the designated partner can lock or unlock live trading",
        )


async def _rs_fetch_row(session_id: int):
    """`replay_session()` helper — the `ModeSession` row by id, or
    `None`. A plain by-PK lookup, factored out so the route handler's
    own body stays short (CC gate)."""
    from sqlalchemy import select
    from backend.api.database import async_session
    from backend.api.models import ModeSession

    async with async_session() as s:
        return (await s.execute(
            select(ModeSession).where(ModeSession.id == session_id)
        )).scalar_one_or_none()


_RS_RESERVED_KEYS = ("force", "user", "role", "_session_held")


async def _rs_start_sim(
    params: dict, force: bool, user: "str | None", role: "str | None",
) -> dict:
    """`replay_session()` helper — re-run a stored sim session's params
    under the CALLING user's own identity (never the original owner's).
    Runs the exact same prewarm + market-hours gate `/api/simulator/
    start` runs, since this is a genuinely new start, not a resurrection.

    `_RS_RESERVED_KEYS` is popped defensively — `SimDriver.start()` never
    stores any of them in `start_params` (see that function's own
    comment), so this is forward-compatible insurance, not a normal
    code path. `record_mode`/`recording_label`/`recording_owner_user_id`
    are deliberately NEVER stored by the acquire side either (Sprint
    22b design decision — a replay-from-session re-runs the SCENARIO,
    not the original run's own recording bookkeeping), so they fall
    back to `SimDriver.start()`'s own defaults (no auto-recording) here.
    """
    from backend.api.algo.sim.driver import get_driver
    from backend.api.routes.simulator import (
        _market_hours_block_check, _sim_prewarm_special_sessions,
    )

    await _sim_prewarm_special_sessions()
    _market_hours_block_check()
    clean = {k: v for k, v in params.items() if k not in _RS_RESERVED_KEYS}
    return await get_driver().start(**clean, force=force, user=user, role=role)


async def _rs_start_replay(
    params: dict, force: bool, user: "str | None", role: "str | None",
) -> dict:
    """`replay_session()` helper — re-run a stored replay session's
    params under the CALLING user's own identity, reconstructing
    `date_from`/`date_to` from the ISO strings `ReplayDriver.start()`
    serialized them to at acquire time."""
    from datetime import date as _date
    from backend.api.algo.replay.driver import get_replay_driver

    clean = {k: v for k, v in params.items() if k not in _RS_RESERVED_KEYS}
    date_from_raw = clean.pop("date_from", None)
    date_to_raw = clean.pop("date_to", None)
    date_from = _date.fromisoformat(date_from_raw) if date_from_raw else None
    date_to = _date.fromisoformat(date_to_raw) if date_to_raw else None
    return await get_replay_driver().start(
        date_from=date_from, date_to=date_to,
        force=force, user=user, role=role,
        **clean,
    )


async def _list_sessions_rows(limit: int) -> list:
    """`list_sessions()` helper — the newest-first `ModeSession` rows."""
    from sqlalchemy import select, desc
    from backend.api.database import async_session
    from backend.api.models import ModeSession

    async with async_session() as s:
        result = await s.execute(
            select(ModeSession).order_by(desc(ModeSession.started_at)).limit(limit)
        )
        return list(result.scalars().all())


async def _list_sessions_counts(
    session_ids: list[int],
) -> "tuple[dict[int, int], dict[int, int]]":
    """`list_sessions()` helper — `{session_id: count}` for `AlgoOrder`
    and `AgentEvent` rows, in one grouped query each. Returns two empty
    dicts for an empty `session_ids` list (no round-trip needed)."""
    if not session_ids:
        return {}, {}
    from sqlalchemy import select, func
    from backend.api.database import async_session
    from backend.api.models import AlgoOrder, AgentEvent

    async with async_session() as s:
        order_rows = (await s.execute(
            select(AlgoOrder.session_id, func.count(AlgoOrder.id))
            .where(AlgoOrder.session_id.in_(session_ids))
            .group_by(AlgoOrder.session_id)
        )).all()
        event_rows = (await s.execute(
            select(AgentEvent.session_id, func.count(AgentEvent.id))
            .where(AgentEvent.session_id.in_(session_ids))
            .group_by(AgentEvent.session_id)
        )).all()
    order_counts = {sid: int(cnt) for sid, cnt in order_rows}
    event_counts = {sid: int(cnt) for sid, cnt in event_rows}
    return order_counts, event_counts
