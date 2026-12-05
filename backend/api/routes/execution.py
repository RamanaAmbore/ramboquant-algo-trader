"""
Execution-mode endpoint — `/api/admin/execution/*`.

Single source of truth for the mode picker: what mode is the system in right
now, and which modes are available on the current branch.

Endpoints
  GET  /api/admin/execution/mode  — current mode + allowed_modes
  POST /api/admin/execution/mode  — switch mode (updates settings flags)

Admin-guarded. On dev branches idle/paper/shadow/sim/replay are valid
targets; on prod, live/halt are the only two (Sprint 6/7 made prod
live-only; Sprint 8 moved shadow to dev-only — see `_DEV_MODES` /
`_PROD_MODES` below).
"""

from __future__ import annotations

import asyncio
import json
import uuid
from datetime import datetime, timezone

import msgspec
from litestar import Controller, Request, get, post
from litestar.exceptions import HTTPException

from backend.api.auth_guard import admin_guard
from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger(__name__)

# ═════════════════════════════════════════════════════════════════════════
#  Sprint 14 (D3) — system-wide sim/replay session ownership
# ═════════════════════════════════════════════════════════════════════════
#
# Only ONE non-live session (sim OR replay) may be active system-wide at a
# time. Backed by the `execution.active_session` settings row (seeded "" =
# free in `backend/shared/helpers/settings.py:_seed_execution_flags`).
# Occupied value is a JSON blob: {mode, owner, owner_role, started_at,
# boot_id}.
#
# `SimDriver` (backend/api/algo/sim/driver.py) and `ReplayDriver`
# (backend/api/algo/replay/driver.py) are the only two engines this applies
# to. It does NOT apply to `SimReplayDriver`
# (backend/api/algo/sim/replay_driver.py) — a wholly different feature
# (recorded sim-scenario playback alongside a live sim run) with its own
# routes under SimulatorController's `/replay/*` sub-paths. Do not wire
# session ownership into that class.
#
# Sprint 15 — `set_mode()`'s `paper`/`shadow` branches now acquire this
# SAME `execution.active_session` row via the primitives below (unchanged
# from Sprint 14), and `idle`/`live`/`halt` release it. Design decision
# (see `set_mode`'s own docstring for the full reasoning): paper/shadow
# share ONE unified exclusivity domain with sim/replay — there is only
# ever one non-live session active system-wide, never a separate
# paper-or-shadow slot alongside a separate sim-or-replay slot. This
# matches the module-level framing two paragraphs up ("Only ONE non-live
# session ... may be active system-wide at a time") and
# `release_stale_sessions_on_boot()`'s own pre-existing comment, which
# already described a `paper`/`shadow` row living in this exact row
# (just not yet written there before this sprint).
#
# NOTE on the in-process settings cache (`_CACHE` in
# backend/shared/helpers/settings.py): this module deliberately never
# touches it. `_CACHE` only backs `get_bool/get_int/get_float/get_string()`
# reads; nothing in this mechanism (or anywhere else) reads
# `execution.active_session` through that path — every reader goes through
# `current_mode_session()`/`_cas_acquire()`'s own fresh, uncached DB read.
# Reaching into settings.py's private `_CACHE` here would add a fragile
# cross-module dependency for zero functional benefit.

# Process-boot identifier — generated once at import time. Used by
# `release_stale_sessions_on_boot()` to distinguish "this process's own
# live session" from a session row left behind by a crashed/restarted
# process (sim/replay drivers are purely in-memory, so a session whose
# `boot_id` doesn't match THIS process's own boot can never still be
# legitimately running).
BOOT_ID = str(uuid.uuid4())

_SESSION_KEY = "execution.active_session"

# Belt-and-braces same-process serialization. The REAL cross-process /
# cross-worker safety net is the atomic `UPDATE ... WHERE value=''` in
# `_cas_acquire()` below — Postgres re-evaluates an UPDATE's WHERE clause
# against the latest committed row before applying it, which gives correct
# compare-and-set semantics with no extra locking. This lock only protects
# against two coroutines racing inside the SAME process/worker (e.g. two
# almost-simultaneous requests hitting the same uvicorn worker).
_SESSION_LOCK = asyncio.Lock()


class ModeSessionConflict(Exception):
    """Raised by `acquire_mode_session()`/`_cas_acquire()` when the
    sim/replay session is already held by someone else and the caller
    didn't pass a valid admin `force=True`.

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


def _parse_session_value(raw: "str | None") -> "dict | None":
    """Parse the stored JSON string. Never raises — malformed/absent/
    non-dict input returns None (treated as "no session"), so a corrupt
    row can never make sim/replay permanently unusable."""
    if not raw:
        return None
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError) as e:
        logger.warning(
            f"[execution] corrupt {_SESSION_KEY!r} value, treating as free: {e}"
        )
        return None
    if not isinstance(parsed, dict):
        logger.warning(
            f"[execution] {_SESSION_KEY!r} value is not a JSON object, "
            f"treating as free"
        )
        return None
    return parsed


async def _cas_acquire(
    mode: str, user: "str | None", role: "str | None", *, force: bool = False,
) -> dict:
    """Lock-free, pure-DB compare-and-set acquire.

    Exposed as its own function (rather than inlined into
    `acquire_mode_session`) specifically so a concurrency test can prove
    real cross-connection DB atomicity by calling this directly, bypassing
    the process-local `_SESSION_LOCK` which would otherwise serialize a
    10-way `asyncio.gather()` and hide a non-atomic implementation.

    Returns the new session dict (plus an internal `_raw_value` key — the
    exact JSON string written, so the caller can release with an
    exact-match CAS later) on success. Raises `ModeSessionConflict` when
    occupied and not force-overridden.
    """
    from sqlalchemy import select, update
    from backend.api.database import async_session
    from backend.api.models import Setting

    new_value_str = json.dumps(_session_dict(mode, user, role))

    async with async_session() as s:
        stmt = (
            update(Setting)
            .where(Setting.key == _SESSION_KEY, Setting.value == "")
            .values(value=new_value_str)
        )
        result = await s.execute(stmt)
        if result.rowcount > 0:
            await s.commit()
            return {**_session_dict(mode, user, role), "_raw_value": new_value_str}

        # Not free (or the row has never been seeded) — read it fresh.
        row = (await s.execute(
            select(Setting).where(Setting.key == _SESSION_KEY)
        )).scalar_one_or_none()

        if row is None:
            # Row absent entirely — should not happen outside an unseeded
            # test DB (prod/dev always seed it via _seed_execution_flags
            # at boot). Insert it directly as occupied; a concurrent
            # first-ever acquire racing on the same absent row hits the
            # table's UNIQUE(key) constraint and falls into the except
            # branch below, correctly failing as a conflict rather than
            # risking two rows.
            from backend.api.models import Setting as _Setting
            s.add(_Setting(
                category="execution", key=_SESSION_KEY, value_type="string",
                value=new_value_str, default_value="",
                description="Session ownership row (see settings.py seed comment).",
            ))
            try:
                await s.commit()
            except Exception:
                await s.rollback()
                raise ModeSessionConflict(owner=None, mode=None, started_at=None)
            return {**_session_dict(mode, user, role), "_raw_value": new_value_str}

        if force and role == "admin":
            prior = _parse_session_value(row.value) or {}
            row.value = new_value_str
            await s.commit()
            logger.warning(
                f"[execution] FORCE takeover of active session — "
                f"{user!r} (role={role}) is taking the {mode!r} session "
                f"from {prior.get('owner')!r} "
                f"(started {prior.get('started_at')!r})"
            )
            return {**_session_dict(mode, user, role), "_raw_value": new_value_str}

        parsed = _parse_session_value(row.value)
        await s.rollback()
        if parsed is None:
            raise ModeSessionConflict(owner=None, mode=None, started_at=None)
        raise ModeSessionConflict(
            owner=parsed.get("owner"), mode=parsed.get("mode"),
            started_at=parsed.get("started_at"), owner_role=parsed.get("owner_role"),
        )


async def acquire_mode_session(
    user: "str | None", role: "str | None", mode: str, *, force: bool = False,
) -> dict:
    """Acquire the system-wide sim/replay session lock for `mode`.

    Raises `ModeSessionConflict` when already held, unless `force=True`
    AND `role == "admin"` (OD-8), in which case the prior session is
    overwritten unconditionally and a WARNING is logged naming both the
    taking-over user and the prior owner.
    """
    async with _SESSION_LOCK:
        return await _cas_acquire(mode, user, role, force=force)


async def release_mode_session(
    user: "str | None" = None, *, mode: "str | None" = None,
    expected_value: "str | None" = None,
) -> bool:
    """Release the system-wide sim/replay session lock.

    Never raises — returns False on any no-op/failure, True on an actual
    release.

    Two release modes:
      - `expected_value` given (preferred — every driver call site passes
        this, using the exact `_raw_value` its own `acquire_mode_session()`
        call returned): an exact-match CAS release. This can never clear a
        DIFFERENT session that raced in after this caller's own session
        ended — e.g. replay A's stop() racing replay B's fresh acquire.
      - `expected_value` omitted, `mode` given: read-then-CAS using the
        value just read as the exact-match guard (so the tiny window
        between the read and the CAS still can't clear a session that
        changed in between) — a session whose stored `mode` doesn't match
        is left untouched and this returns False.
    """
    from sqlalchemy import select, update
    from backend.api.database import async_session
    from backend.api.models import Setting

    async with async_session() as s:
        if expected_value is not None:
            stmt = (
                update(Setting)
                .where(Setting.key == _SESSION_KEY, Setting.value == expected_value)
                .values(value="")
            )
            result = await s.execute(stmt)
            ok = result.rowcount > 0
            await s.commit()
            return ok

        row = (await s.execute(
            select(Setting).where(Setting.key == _SESSION_KEY)
        )).scalar_one_or_none()
        if row is None or not row.value:
            await s.rollback()
            return False
        parsed = _parse_session_value(row.value)
        if mode is not None and (parsed is None or parsed.get("mode") != mode):
            await s.rollback()
            return False
        stmt = (
            update(Setting)
            .where(Setting.key == _SESSION_KEY, Setting.value == row.value)
            .values(value="")
        )
        result = await s.execute(stmt)
        ok = result.rowcount > 0
        await s.commit()
        return ok


async def current_mode_session() -> "dict | None":
    """Fresh (never cached) read of the current session, parsed, or None
    when empty/absent/malformed."""
    from sqlalchemy import select
    from backend.api.database import async_session
    from backend.api.models import Setting

    async with async_session() as s:
        row = (await s.execute(
            select(Setting).where(Setting.key == _SESSION_KEY)
        )).scalar_one_or_none()
    if row is None:
        return None
    return _parse_session_value(row.value)


async def release_stale_sessions_on_boot() -> None:
    """Boot-time recovery — called from `app.py`'s `on_startup` list,
    after `init_db` (so the settings row the session lives in has already
    been seeded).

    A `sim`/`replay` session row whose `boot_id` doesn't match THIS
    process's own `BOOT_ID` can only be a stale leftover from a
    crashed/restarted process — both drivers are purely in-memory, so
    neither can have survived a restart. Such a row is cleared
    unconditionally.

    A `paper`/`shadow` row (Sprint 15's scope) is left untouched — those
    modes are settings-backed and CAN legitimately survive a restart per
    D3's own text. This function does not yet acquire/release for
    paper/shadow at all (that wiring is Sprint 15's job); it only needs to
    correctly leave such a row alone, which the `mode not in
    ("sim", "replay")` check below already does.
    """
    session = await current_mode_session()
    if session is None:
        return
    mode = session.get("mode")
    if mode not in ("sim", "replay"):
        return
    if session.get("boot_id") == BOOT_ID:
        # Structurally near-impossible (a fresh process can't already own
        # a session at the moment this runs) — kept as a defensive no-op.
        return
    released = await release_mode_session(mode=mode)
    if released:
        logger.warning(
            f"[execution] cleared stale {mode!r} session from a previous "
            f"process on boot (owner={session.get('owner')!r}, "
            f"started={session.get('started_at')!r})"
        )

# Navbar dropdown lists ONLY the persistent master-toggle modes
# (LIVE / PAPER / SHADOW). SIM and REPLAY are transient workspaces —
# they live on /admin/execution as tabs and surface as banners under
# the navbar when active. Mixing transient and persistent modes in
# one dropdown was the root cause of the "what does REPLAY mean?"
# confusion. Industry convention (IB TWS, ThinkOrSwim, QuantConnect,
# NinjaTrader) keeps the mode picker for persistent state and routes
# sim/backtest to dedicated workspaces.
#
# `_get_current_mode` below still returns 'sim'/'replay' when those
# drivers are active so the chip auto-flips to a read-only indicator
# during a run — operators see what's running without it cluttering
# the picker.
# Every mode the operator can navigate to from the navbar dropdown.
# Settings-toggle modes (paper/live/shadow) commit the corresponding
# setting via setExecutionMode; driver-active modes (sim/replay)
# don't toggle a setting — clicking them navigates to
# /admin/execution?mode=<slug> where the operator starts the driver.
# Dev branch forces paper for the LIVE pick (clicking it would be a
# silent no-op), so LIVE stays excluded from the dev list. Sprint 8 —
# SHADOW moves the other way: it used to be prod-only (a real broker
# margin-check call with no fill/position tracked); now that prod is
# live-only (Sprint 6/7), SHADOW's only reachable home is dev, where
# all non-live validation now lives. Added to the dev list; see
# `_get_current_mode`'s dev branch and `set_mode`'s `shadow` target
# below for the matching read/write sides of this flip.
_DEV_MODES  = ["idle", "paper", "shadow", "sim", "replay"]
# Sprint 6 (D1) — prod is now live-only. `paper`/`shadow`/`sim`/`replay`
# are REMOVED from this list (they were ADD-only through Sprint 4/5,
# with the removal deliberately deferred to this sprint — see the
# removed comment this replaces). `set_mode()`'s own `target not in
# allowed` 403 is therefore the ONLY code needed to refuse a navbar
# POST of any of those four targets on prod — no new branch inside
# `set_mode` itself. Sim/replay's own CODE-level prod refusal
# (`assert_enabled()` / `ReplayDriver.start()` raising before
# `is_enabled()`) is Sprint 7, separate scope — this list change alone
# already makes `POST /mode` 403 them; Sprint 7 closes the matching
# `/api/simulator/start` / `/api/replay/start` routes.
_PROD_MODES = ["live", "halt"]


class SessionInfo(msgspec.Struct):
    """Sprint 15 — who currently holds the system-wide non-live session,
    surfaced on `GET /mode` so the navbar can render an ownership banner.
    Mirrors the subset of `current_mode_session()`'s dict shape the UI
    actually needs; deliberately omits `owner_role`/`boot_id` to keep the
    wire payload minimal."""
    mode: str
    owner: "str | None"
    started_at: "str | None"


class ExecutionModeResponse(msgspec.Struct):
    mode: str                 # current effective mode
    branch: str               # raw deploy_branch value
    allowed_modes: list[str]  # branch-filtered list
    # Sprint 4 (D1) — surfaces the raw kill-switch flag alongside the
    # resolved `mode` so a caller can distinguish "halted because the
    # switch is on" from every other way `mode` can read `halt` in a
    # future sprint. Defaults False so existing callers that construct
    # this struct positionally/by-keyword without the field (none exist
    # outside this module today, but this is additive either way) don't
    # break.
    halt_live_trading: bool = False
    # Sprint 15 (D3 follow-on) — who holds the system-wide non-live
    # session right now, or None when free. Additive/defaulted so no
    # existing caller breaks. Populated on GET; POST deliberately leaves
    # this None (the navbar re-reads via GET after a successful switch —
    # see `set_mode`'s own docstring for why POST doesn't also pay for
    # the extra read).
    session: "SessionInfo | None" = None


class ExecutionModeRequest(msgspec.Struct):
    mode: str
    # Sprint 15 — admin-only override to take over the system-wide
    # session lock from whoever currently holds it (paper/shadow via the
    # navbar). Mirrors `SimStartRequest.force`/`ReplayStartRequest.force`
    # from Sprint 14. Ignored (treated as a normal conflict) for any
    # caller whose resolved role isn't "admin" — see `acquire_mode_
    # session()`'s own force+role check.
    force: bool = False


def _get_current_mode(is_prod: bool) -> str:
    """Compute the effective execution mode from live settings."""
    from backend.shared.helpers.settings import get_bool

    # Check replay driver.
    try:
        from backend.api.algo.replay.driver import get_replay_driver
        if get_replay_driver().active:
            return "replay"
    except Exception:
        pass

    # Check sim driver. Available on both branches now that sim is a
    # navbar mode option on prod too.
    try:
        from backend.api.algo.sim.driver import get_driver
        if get_driver().active:
            return "sim"
    except Exception:
        pass

    if not is_prod:
        # Dev: IDLE when the engine kill-switch is off (default state on
        # boot); PAPER once the operator picks PAPER from the navbar, or
        # SHADOW once the operator picks SHADOW. Sim/replay drivers were
        # already short-circuited above.
        # UNCHANGED by Sprint 6 — this branch is dev-only and the whole
        # sprint is a prod-only removal; see test_execution_mode.py's
        # dedicated dev-byte-identical regression test.
        if not get_bool("execution.dev_active", False):
            return "idle"
        # Sprint 8 — SHADOW is now a dev-only destination (prod is
        # live-only as of Sprint 6/7). Checked ahead of the `paper`
        # fallback, mirroring `set_mode`'s own `shadow` target, which
        # writes `paper_trading_mode=false, shadow_mode=true` — so the
        # two flags are mutually exclusive by construction and this
        # check order never actually matters in practice, but it keeps
        # the read side legible as "shadow wins if set".
        if get_bool("execution.shadow_mode", False):
            return "shadow"
        return "paper"

    # Sprint 6 (D1) — prod is now a strict two-outcome chip: HALT or
    # LIVE, nothing else. `execution.shadow_mode`/`execution.paper_
    # trading_mode` are no longer read here AT ALL — Sprint 4/5 had them
    # ahead of this check (shadow > paper > live); that whole precedence
    # is retired. A leftover `shadow_mode=true`/`paper_trading_mode=true`
    # row from before this sprint deployed has zero effect on the chip
    # from here on (the one-shot prod migration in `paper.py` forces
    # `halt_live_trading=true` at the moment of cutover if either was
    # still set, so this is never a silent safety regression — see that
    # migration's own docstring for the full rationale). This read-site
    # intentionally keeps the cached `get_bool()` — see `get_bool_fresh()`'s
    # own docstring: cross-worker chip staleness here is a cosmetic lag
    # the plan accepts; the safety-critical read-through is `execute()`'s
    # job (and the manual-ticket/basket gates), not the navbar display.
    if get_bool("execution.halt_live_trading", False):
        return "halt"
    return "live"


def _sm_resolve_identity(request: "Request | None") -> "tuple[str | None, str | None]":
    """`set_mode()` helper — resolve the caller's identity the same way
    the Sprint 14 simulator/replay routes already do (see
    `SimulatorController.start()` / `ReplayController.start()`) —
    `token_payload` is stashed on `request.state` by the auth
    middleware. `request` defaults to None so a direct, non-HTTP call
    (as every pre-Sprint-15 test in this module makes) still works; such
    a caller simply resolves to an anonymous user/role, which is fine
    for every target except a genuine `force=true` admin takeover."""
    payload: dict = {}
    if request is not None:
        payload = getattr(request.state, "token_payload", {}) or {}
    return payload.get("sub"), payload.get("role")


async def _sm_apply_target(
    target: str, is_prod: bool, data: "ExecutionModeRequest",
    user: "str | None", role: "str | None",
) -> "tuple[dict[str, str], str | None, str | None]":
    """`set_mode()` helper — the per-target branch logic, factored out of
    the route handler itself to keep that function's own cyclomatic
    complexity under the project's D-grade gate (`radon cc -n D`).

    Returns `(updates, acquired_session_value, acquired_session_mode)`.
    The latter two are non-None only for a successful `paper`/`shadow`
    acquire — `set_mode()`'s own `except Exception` clause uses them to
    know what (if anything) to release on a downstream failure (e.g. a
    `set_bool`/`reload_cache` error in `_sm_apply_updates()`). Lets
    `ModeSessionConflict` from a failed `acquire_mode_session()` call
    propagate as-is; the route handler maps it to HTTP 409.
    """
    from backend.shared.helpers.settings import set_bool

    updates: dict[str, str] = {}
    acquired_session_value: "str | None" = None
    acquired_session_mode:  "str | None" = None

    # Dev-only target — turn the engine OFF. KiteTicker (if running)
    # stops; background tasks short-circuit; no broker calls until
    # operator picks another mode. Prod can't reach this branch
    # (target validated against _PROD_MODES which excludes 'idle').
    if target == "idle":
        updates["execution.dev_active"] = "false"
        await _stop_drivers()
        # Sprint 15 — release the system-wide session unconditionally
        # (no mode filter), mirroring the pre-existing unconditional
        # `_stop_drivers()` call above: IDLE already stops whatever
        # driver is running with zero ownership check, so releasing
        # whatever non-live session (sim/replay — already released by
        # `_stop_drivers()`'s own driver.stop(), this is a harmless
        # no-op there — or paper/shadow, which has no driver object
        # and needs this explicit release) is currently held is the
        # same pre-existing "IDLE always wins" behaviour, just now
        # also clearing the settings-backed row.
        await release_mode_session()
        _stop_ticker_if_running()

    elif target == "paper":
        session = await acquire_mode_session(user, role, "paper", force=data.force)
        acquired_session_value = session.get("_raw_value")
        acquired_session_mode  = "paper"
        # Sprint 15 — release-on-failure safety net for everything AFTER
        # a successful acquire, scoped to this branch (mirrors
        # `SimDriver.start()`'s own try/except around its post-acquire
        # body). A failure here happens BEFORE this function returns, so
        # `set_mode()`'s own outer `except Exception` — which only fires
        # once this function's return value has been unpacked — would
        # otherwise never see `acquired_session_value` and leak the lock.
        try:
            updates["execution.paper_trading_mode"] = "true"
            updates["execution.shadow_mode"]        = "false"
            # On dev, picking paper also flips the engine ON.
            if not is_prod:
                updates["execution.dev_active"] = "true"
            # Stop any running sim/replay — including, on a forced
            # takeover, the one whose session row this acquire just
            # overwrote (see `set_mode`'s docstring's "force-taking-over"
            # note).
            await _stop_drivers()
        except Exception:
            await release_mode_session(
                expected_value=acquired_session_value, mode=acquired_session_mode,
            )
            raise

    elif target == "shadow":
        session = await acquire_mode_session(user, role, "shadow", force=data.force)
        acquired_session_value = session.get("_raw_value")
        acquired_session_mode  = "shadow"
        # Sprint 15 — same release-on-failure safety net as the `paper`
        # branch above.
        try:
            updates["execution.paper_trading_mode"] = "false"
            updates["execution.shadow_mode"]        = "true"
            # Sprint 8 — shadow is dev-only now, so mirror the `paper`
            # branch above: flip the engine on. Without this, picking
            # SHADOW directly from IDLE (dev_active still False) would
            # write shadow_mode=true but `_get_current_mode`'s outer
            # `dev_active` gate would still return "idle" on the very
            # next read — the shadow flag would be set but invisible.
            # No-op on prod (never reached there; `shadow` is absent
            # from `_PROD_MODES`).
            if not is_prod:
                updates["execution.dev_active"] = "true"
            await _stop_drivers()
        except Exception:
            await release_mode_session(
                expected_value=acquired_session_value, mode=acquired_session_mode,
            )
            raise

    elif target == "live":
        await reset_to_live_mode(reason="navbar mode chip")
        # reset_to_live_mode already upserted the settings and stopped
        # drivers directly (it's also called from login, which has no
        # `updates` dict to batch through) — nothing left to add here.
        # Sprint 4 (D1) — picking LIVE from the navbar is an explicit
        # operator action and DOES clear the halt switch (distinct
        # from D2's rule that a plain LOGIN never clears it — see
        # `reset_to_live_mode`'s own docstring, which this branch
        # deliberately does NOT route the halt-clear through, so an
        # admin/designated login never clears halt as a side effect
        # of calling the shared helper).
        # Sprint 15 — also release any held paper/shadow session.
        # `reset_to_live_mode()`'s own `_stop_drivers()` already
        # released a sim/replay session (Sprint 14); this call is a
        # harmless no-op in that case and the only thing that
        # actually clears a settings-backed paper/shadow row (which
        # has no driver object of its own to release it).
        # Deliberately NOT added inside `reset_to_live_mode()`
        # itself — that function is also called from `auth.py`'s
        # login handler, which is out of this sprint's scope.
        await release_mode_session()
        await set_bool(
            "execution.halt_live_trading", False, category="execution",
            description="Set by /api/admin/execution/mode (navbar mode chip).",
        )

    elif target == "halt":
        # Sprint 4 (D1) — prod kill switch. Stop any running
        # sim/replay driver FIRST (same ordering `reset_to_live_mode`
        # and the paper/shadow branches above already use) so an
        # active driver's own check in `_get_current_mode` (which
        # runs before the halt check) can never shadow the chip —
        # without this, picking HALT while a sim/replay driver is
        # still running on prod would leave the chip reading
        # SIM/REPLAY instead of HALT.
        await _stop_drivers()
        # Sprint 15 — same unconditional release as `idle`/`live`
        # above; paper/shadow are dev-only so this is normally a
        # no-op on prod, but kept for symmetry/defensiveness (e.g. a
        # leftover row from before a branch flip).
        await release_mode_session()
        updates["execution.halt_live_trading"] = "true"

    elif target in ("sim", "replay"):
        # The driver is started separately; we just validate and
        # return. Stop the opposite driver if it is running.
        # On dev, also flip the engine ON so SimDriver writes flow
        # through the same code paths the live engine uses.
        #
        # Sprint 15 — deliberately does NOT acquire the session
        # here. The navbar's sim/replay targets never actually
        # start a driver (that happens via a separate
        # /api/simulator/start or /api/replay/start call, which
        # already does its own acquire/release — see
        # `SimDriver.start()`/`ReplayDriver.start()`); acquiring a
        # session here that nothing ever releases (no matching
        # driver run to release it) would leak the lock.
        if not is_prod:
            updates["execution.dev_active"] = "true"
        await _stop_drivers(exclude=target)

    return updates, acquired_session_value, acquired_session_mode


async def _sm_apply_updates(updates: "dict[str, str]", is_prod: bool, target: str) -> None:
    """`set_mode()` helper — upsert the settings flags `_sm_apply_target()`
    collected, rehydrate the ticker when relevant, and reload the cache.
    No-op when `updates` is empty (the `live` target never populates it —
    it writes its own flags directly inside `_sm_apply_target()`)."""
    from backend.shared.helpers.settings import reload_cache, set_bool

    if not updates:
        return
    # Upsert — these rows are intentionally not in SEEDS (the seeder
    # auto-prunes them and the navbar combobox is the only writer),
    # so a plain UPDATE would no-op silently when the row is absent.
    # set_bool() does the actual upsert (same `settings` table, same
    # shape as before this was factored out) — see
    # backend/shared/helpers/settings.py:upsert_setting.
    for key, val in updates.items():
        await set_bool(
            key, val == "true", category="execution",
            description="Set by /api/admin/execution/mode (navbar mode chip).",
        )
    # Rehydrate the KiteTicker when leaving IDLE on dev — the
    # ticker was either skipped at boot (engine was idle) or
    # explicitly stopped when the operator picked IDLE earlier.
    # The set_mode handler now also brings it back up so the
    # operator gets live LTPs the moment they pick a working
    # mode (no service restart needed). Prod's ticker is
    # already up from boot; this short-circuits there because
    # is_engine_idle() returns False before our call.
    if not is_prod and target in ("paper", "shadow", "sim", "replay"):
        await _maybe_rehydrate_ticker()
    # Await the reload synchronously — invalidate_cache schedules
    # a background task, but _get_current_mode below reads the
    # cache and would race against the reload.
    await reload_cache()


class ExecutionController(Controller):
    path = "/api/admin/execution"
    guards = [admin_guard]

    @get("/mode")
    async def get_mode(self) -> ExecutionModeResponse:
        from backend.shared.helpers.utils import is_prod_branch, resolved_deploy_branch
        from backend.shared.helpers.settings import get_bool

        branch  = resolved_deploy_branch() or "dev"
        is_prod = is_prod_branch()
        mode    = _get_current_mode(is_prod)
        allowed = _PROD_MODES if is_prod else _DEV_MODES
        # Cached read — see `_get_current_mode`'s own comment on why the
        # navbar display intentionally doesn't pay for `get_bool_fresh()`.
        halt    = get_bool("execution.halt_live_trading", False) if is_prod else False

        # Sprint 15 — fresh (never cached) read so the ownership banner
        # can never show a stale owner after a release.
        raw_session = await current_mode_session()
        session = (
            SessionInfo(
                mode=str(raw_session.get("mode") or ""),
                owner=raw_session.get("owner"),
                started_at=raw_session.get("started_at"),
            )
            if raw_session else None
        )

        return ExecutionModeResponse(
            mode=mode,
            branch=branch,
            allowed_modes=allowed,
            halt_live_trading=halt,
            session=session,
        )

    @post("/mode")
    async def set_mode(
        self, data: ExecutionModeRequest, request: "Request | None" = None,
    ) -> ExecutionModeResponse:
        """
        Switch execution mode.

        paper  → paper_trading_mode=True, shadow_mode=False
        shadow → paper_trading_mode=False, shadow_mode=True    (dev only,
                 Sprint 8 — was prod-only through Sprint 7; prod is now
                 live-only and has no shadow destination left at all)
        live   → paper_trading_mode=False, shadow_mode=False, halt_live_trading=False
                 (prod only; also runs reset_to_live_mode())
        halt   → halt_live_trading=True                        (prod only, Sprint 4/D1)
        sim    → start sim driver if not running              (dev only)
        replay → start replay driver if not running           (both)

        For sim/replay the caller is expected to configure the driver
        separately via /api/simulator/start or /api/replay/start. The
        POST here only validates the mode is reachable and returns the
        resulting state.

        Sprint 15 (D3 follow-on) — `paper`/`shadow` now acquire the SAME
        system-wide `execution.active_session` lock Sprint 14 built for
        sim/replay, via `acquire_mode_session()` (the per-target branch
        logic itself lives in `_sm_apply_target()` below, factored out
        to keep this handler's own cyclomatic complexity under the
        project's D-grade gate). Raises HTTP 409 when another non-live
        session (sim, replay, paper OR shadow) is already held by
        someone else, unless the caller passes `force=true` AND resolves
        to role "admin" — same semantics as `/api/simulator/start` /
        `/api/replay/start`.

        Design decision — UNIFIED exclusivity domain, not a separate
        paper/shadow slot: this module's own top-of-file comment already
        framed the invariant as "Only ONE non-live session ... active
        system-wide at a time", and `release_stale_sessions_on_boot()`'s
        pre-existing comment already described a `paper`/`shadow` row
        living in this exact `execution.active_session` key (it just
        wasn't written there yet before this sprint). A second,
        independent CAS row for paper/shadow would let a sim run AND a
        paper run be "active" at once, which is exactly the ambiguity
        the navbar's single mode chip (and the ownership banner this
        sprint adds) is meant to prevent. Picking PAPER while someone
        else's SIM is running therefore now 409s (previously a silent
        `_stop_drivers()` kill with zero ownership check) unless the
        caller is an admin passing `force=true`.

        What "force-taking-over via the navbar" actually does to a LIVE
        `SimDriver`/`ReplayDriver` instance: `_stop_drivers()` already
        runs unconditionally in `_sm_apply_target()`'s `paper`/`shadow`
        branches (pre-existing behaviour, unchanged) — it stops
        whichever driver is actually running AND releases its session
        via the driver's own `stop()` (Sprint 14). So a force takeover
        doesn't just overwrite the settings row out from under a
        still-running driver: the driver itself is told to stop, in the
        same call, right after the forced acquire succeeds. Ordering is
        acquire (may force-overwrite the row) → apply flags →
        `_stop_drivers()` (stops the real driver object) — see
        `TestUnifiedDomainPaperVsLiveSimReplayDriver` in the test file
        for the proof.
        """
        from backend.shared.helpers.utils import is_prod_branch, resolved_deploy_branch
        from backend.shared.helpers.settings import get_bool

        branch  = resolved_deploy_branch() or "dev"
        is_prod = is_prod_branch()
        allowed = _PROD_MODES if is_prod else _DEV_MODES
        target  = (data.mode or "").lower().strip()

        if target not in allowed:
            raise HTTPException(
                status_code=403,
                detail=(f"Mode '{target}' is not available on the "
                        f"{'prod' if is_prod else 'dev'} branch. "
                        f"Allowed: {allowed}"),
            )

        user, role = _sm_resolve_identity(request)

        # Sprint 15 — the raw session value THIS call acquired (paper or
        # shadow only), for an exact-match release if anything below
        # fails after the acquire succeeded. None whenever this call
        # never acquired anything (idle/live/halt/sim/replay, or a
        # paper/shadow acquire that itself raised ModeSessionConflict —
        # in which case there's nothing to release).
        acquired_session_value: "str | None" = None
        acquired_session_mode:  "str | None" = None

        try:
            updates, acquired_session_value, acquired_session_mode = (
                await _sm_apply_target(target, is_prod, data, user, role)
            )
            await _sm_apply_updates(updates, is_prod, target)

            mode = _get_current_mode(is_prod)
            logger.info(f"[execution] mode switched to '{target}' (effective: '{mode}') "
                        f"on branch '{branch}'")

            halt = get_bool("execution.halt_live_trading", False) if is_prod else False
            return ExecutionModeResponse(
                mode=mode,
                branch=branch,
                allowed_modes=allowed,
                halt_live_trading=halt,
            )
        except ModeSessionConflict as e:
            # Route-handler-level 409 mapping — same message shape Sprint
            # 14 established in `routes/simulator.py` / `routes/replay.py`.
            # Nothing to release here: a conflicting acquire never wrote
            # anything (`_cas_acquire` leaves the occupying row untouched
            # on a failed, non-forced acquire).
            raise HTTPException(
                status_code=409,
                detail=(f"{e.mode} session owned by {e.owner} since "
                        f"{e.started_at}; stop it or pass force=true (admin)"),
            )
        except Exception:
            # A failure after a paper/shadow acquire succeeded (e.g. a
            # `set_bool`/`reload_cache` DB error) must not leave the
            # system-wide lock held by a mode switch that never actually
            # completed — same release-on-failure safety net
            # `SimDriver.start()`/`ReplayDriver.start()` already use
            # (`_sd_release_own_session()` / its replay counterpart).
            if acquired_session_value is not None:
                await release_mode_session(
                    expected_value=acquired_session_value, mode=acquired_session_mode,
                )
            raise


async def reset_to_live_mode(reason: str) -> None:
    """Force the system back to LIVE mode.

    Same two settings flips + driver stop that the navbar's `live` target
    in `set_mode` already performs (see the `elif target == "live":`
    branch above) — pulled out into a standalone, reusable function so a
    second call site (currently: `auth.py`'s login handler, resetting a
    forgotten paper/shadow toggle from a prior session on admin/designated
    sign-in) doesn't have to duplicate the settings-upsert + driver-stop
    logic.

    `reason` is threaded into the settings-audit `description` so a manual
    navbar click and an automatic login-triggered reset are distinguishable
    in the settings history, instead of both reading as the generic navbar
    description.

    Awaits `reload_cache()` itself — unlike `set_mode`'s `elif` branches,
    which batch their updates into a shared `updates` dict and reload once
    after the whole if/elif chain, this function is also called standalone
    from `auth.py` with no such batching wrapper around it.

    Order matters and matches the pre-refactor `live` branch exactly:
    `_stop_drivers()` runs BEFORE the settings are written, not after. A
    running sim driver's own `stop()` calls `_revert_settings()`
    (`sim/driver.py`), which restores any setting the sim mutated via its
    `set_setting` action straight into the settings `_CACHE` — including,
    in principle, these same two execution flags. Writing the flags first
    and stopping the driver second would let that revert silently
    overwrite the `False` this function just wrote, defeating the whole
    reset. Stopping first means any such revert lands before, and is then
    superseded by, our own writes.

    Sprint 4 (D1/D2) — deliberately NEVER touches
    `execution.halt_live_trading`. This function's two call sites are
    the navbar's explicit `live` pick AND `auth.py`'s admin/designated
    LOGIN handler; D2 requires a plain login to never clear the halt
    kill switch as a side effect (a forgotten halt from a prior incident
    must survive a fresh sign-in). The navbar `live` branch clears halt
    itself, via its own separate `set_bool()` call AFTER this function
    returns — see `set_mode`'s `elif target == "live":` branch — so the
    one explicit operator action that DOES mean "go live, clear the
    kill switch" stays distinct from the shared helper every login also
    calls.
    """
    from backend.shared.helpers.settings import reload_cache, set_bool

    await _stop_drivers()

    description = f"Reset to live: {reason}"
    await set_bool(
        "execution.paper_trading_mode", False, category="execution",
        description=description,
    )
    await set_bool(
        "execution.shadow_mode", False, category="execution",
        description=description,
    )
    await reload_cache()


async def _stop_drivers(exclude: str | None = None) -> None:
    """Best-effort stop for sim and replay drivers.

    Sprint 14 — `SimDriver.stop()` / `ReplayDriver.stop()` became `async`
    (they now release the session-ownership lock as part of stopping), so
    this wrapper and every one of its own callers below had to become
    `async` too."""
    if exclude != "sim":
        try:
            from backend.api.algo.sim.driver import get_driver
            drv = get_driver()
            if drv.active:
                await drv.stop()
        except Exception:
            pass

    if exclude != "replay":
        try:
            from backend.api.algo.replay.driver import get_replay_driver
            drv = get_replay_driver()
            if drv.active:
                await drv.stop()
        except Exception:
            pass


def _stop_ticker_if_running() -> None:
    """Best-effort KiteTicker shutdown — used by the navbar IDLE
    pick on dev. Wraps the per-instance teardown so a callsite that
    doesn't care about the underlying socket state can request "stop
    if up" without exception bookkeeping."""
    try:
        from backend.brokers.kite_ticker import get_ticker
        ticker = get_ticker()
        if getattr(ticker, "_started", False):
            ticker.stop()
            logger.info("[execution] KiteTicker stopped (idle pick)")
    except Exception as e:
        logger.warning(f"[execution] could not stop ticker: {e}")


async def _maybe_rehydrate_ticker() -> None:
    """Start the KiteTicker if it isn't already running.

    Used by set_mode when the operator picks PAPER/SIM/REPLAY on dev —
    the boot-time _start_kite_ticker call may have skipped because the
    engine was idle, OR the operator may have explicitly toggled IDLE
    earlier in the session. Picking a working mode after that should
    bring the ticker back up without requiring a service restart.

    Idempotent: when the ticker is already up, this is a no-op. Errors
    are logged but never re-raised — set_mode's primary job (flipping
    the settings flags) shouldn't fail because of a transient
    sparkline-broker outage.
    """
    try:
        from backend.brokers.kite_ticker import get_ticker
        ticker = get_ticker()
        if getattr(ticker, "_started", False):
            return  # already up
        # Re-run the same boot-time startup function — it handles broker
        # selection (sparkline_broker), token resolution, and the
        # ensure_started() guard internally. The is_engine_idle() gate
        # at the top of _start_kite_ticker will pass now because dev_active
        # was set to True earlier in set_mode.
        from backend.api.app import _start_kite_ticker
        await _start_kite_ticker()
        logger.info("[execution] KiteTicker rehydrated after mode change")
    except Exception as e:
        logger.warning(f"[execution] ticker rehydrate failed: {e}")
