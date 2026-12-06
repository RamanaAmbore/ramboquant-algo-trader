"""
Execution-mode endpoint — `/api/admin/execution/*`.

Single source of truth for the mode picker: what mode is the system in right
now, and which modes are available on the current branch.

Endpoints
  GET  /api/admin/execution/mode      — current mode + allowed_modes
  POST /api/admin/execution/mode      — switch mode (updates settings flags)
  GET  /api/admin/execution/sessions  — session history (Sprint 22a)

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
# Only ONE non-live session (sim, replay, paper or shadow) may be active
# system-wide at a time. Backed by the `execution.active_session` settings row (seeded "" =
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
# session ... may be active system-wide at a time", covering all four
# modes) and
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

# ═════════════════════════════════════════════════════════════════════════
#  Sprint 22a — durable session history + the current-history-id accessor
# ═════════════════════════════════════════════════════════════════════════
#
# `_CURRENT_HISTORY_ID` is a plain module-level global holding the id of
# the `ModeSession` history row for whichever non-live (paper/shadow/sim/
# replay) session is active RIGHT NOW in THIS process, or `None` when no
# session is active. Set on a successful `acquire_mode_session()`, cleared
# on the matching `release_mode_session()`, and rehydrated from the stored
# CAS row's own `history_id` at boot (see `release_stale_sessions_on_boot()`
# below) so a restart mid-session doesn't lose track of it.
#
# This is deliberately NOT threaded through `context` dicts into every
# agent-action call site. A manual ticket or basket order placed directly
# on dev never flows through an agent's `context` at all, so threading it
# that way would silently miss exactly the call sites that most need the
# stamp. A plain module-level global is instead read directly, at the
# point an `AlgoOrder`/`AgentEvent` row is actually written (see
# `backend/api/algo/events.py:_log_event()` and the non-live `AlgoOrder(...)`
# constructor sites it's threaded into).
#
# Safety of a bare module-level global for this: paper/shadow/sim/replay
# exist EXCLUSIVELY on dev (see `_DEV_MODES`/`_PROD_MODES` below), and dev
# runs `--workers 1` (webhook/ramboq_dev_api.service), same as prod, so
# there is no cross-worker staleness to defend against here in practice on
# either branch today. `execution.halt_live_trading`'s own
# `get_bool_fresh()` read-through on the prod side (Sprint 4's halt-switch
# fix) is defense in depth for a hypothetical multi-worker future, not
# evidence prod currently runs more than one worker. Do NOT "fix" this by
# threading the value through `context` after all — that reintroduces
# exactly the gap (manual tickets/baskets) this design avoids.
_CURRENT_HISTORY_ID: "int | None" = None


def get_current_history_id() -> "int | None":
    """The `ModeSession.id` of whichever non-live session is active in
    THIS process right now, or `None` when no session is active."""
    return _CURRENT_HISTORY_ID


def _set_current_history_id(value: "int | None") -> None:
    global _CURRENT_HISTORY_ID
    _CURRENT_HISTORY_ID = value

# Belt-and-braces same-process serialization. The REAL cross-process /
# cross-worker safety net is the atomic `UPDATE ... WHERE value=''` in
# `_cas_acquire()` below — Postgres re-evaluates an UPDATE's WHERE clause
# against the latest committed row before applying it, which gives correct
# compare-and-set semantics with no extra locking. This lock only protects
# against two coroutines racing inside the SAME process/worker (e.g. two
# almost-simultaneous requests hitting the same uvicorn worker).
_SESSION_LOCK = asyncio.Lock()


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
    occupied by someone else and not force-overridden.

    F3/P2-2 (audit iteration 1) — the SAME caller re-acquiring their own
    already-held session is never a conflict against themselves:
      - identical mode re-pick (e.g. re-clicking PAPER while already
        holding PAPER) is a true no-op — the row is left untouched and
        the EXISTING session (with its own `history_id`, if any,
        rehydrated into `_CURRENT_HISTORY_ID`) is returned verbatim, so
        a harmless re-pick never opens a second `ModeSession` history
        row for a session that never actually changed.
      - a mode switch by the same owner (PAPER → SHADOW) overwrites the
        row exactly like a force takeover would, but logs at INFO (not
        a FORCE-takeover WARNING) and closes the prior history row with
        end_reason `"same_owner_switch"` rather than `"force_takeover"`
        — see `_ams_record_history()`'s `_displaced_end_reason` handling
        below.

    `force=True` only overrides a FOREIGN owner, and only for
    `role in _FORCE_ROLES` (`admin`/`designated` — the two tiers
    `admin_guard` itself admits on every route in this module).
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

        parsed_existing = _parse_session_value(row.value)
        same_owner = (
            user is not None
            and parsed_existing is not None
            and parsed_existing.get("owner") == user
        )

        # The true no-op fast path is restricted to `paper`/`shadow`.
        # `sim`/`replay` acquire exclusively through `SimDriver.start()`/
        # `ReplayDriver.start()`, both of which already refuse a second
        # start while `self.active` is True BEFORE ever reaching this
        # function — so a same-owner/same-mode sim/replay acquire can
        # only mean the row is stale relative to this process's own
        # driver state. Reusing the EXISTING `_raw_value`/`history_id`
        # there would attach a genuinely NEW run (with its own, possibly
        # different, `start_params`) to the OLD history row, and a
        # caller that later fails its own `start()` would release a row
        # it never actually wrote. `sim`/`replay` instead fall through
        # to the overwrite branch below, which always produces a FRESH
        # `_raw_value` this caller genuinely owns end-to-end.
        if same_owner and parsed_existing.get("mode") == mode and mode in ("paper", "shadow"):
            # True no-op re-pick — leave the row (and its history row)
            # exactly as-is. Capture `row.value` BEFORE `s.rollback()`
            # — rollback expires this ORM object by default, so reading
            # it afterward would trigger a lazy-load attempt outside
            # any active transaction (same hazard `release_mode_
            # session()`'s own comment already documents for `commit()`).
            existing_raw = row.value
            await s.rollback()
            existing_history_id = parsed_existing.get("history_id")
            if existing_history_id is not None:
                _set_current_history_id(existing_history_id)
            # `_noop_reacquire` is read (never popped) by `_sm_apply_
            # target()`'s `paper`/`shadow` branches: a caller must treat
            # this `_raw_value` as "nothing new was written" and must
            # NEVER release it on a later, unrelated failure — that
            # would destroy a session this call didn't create. See the
            # release-on-failure safety net in both branches below.
            return {
                **parsed_existing, "_raw_value": existing_raw,
                "_skip_history": True, "_noop_reacquire": True,
            }

        if same_owner or (force and _can_force(role)):
            prior = parsed_existing or {}
            row.value = new_value_str
            await s.commit()
            if same_owner:
                end_reason = "same_owner_switch"
                logger.info(
                    f"[execution] {user!r} switched their own session "
                    f"from {prior.get('mode')!r} to {mode!r}"
                )
            else:
                end_reason = "force_takeover"
                logger.warning(
                    f"[execution] FORCE takeover of active session — "
                    f"{user!r} (role={role}) is taking the {mode!r} session "
                    f"from {prior.get('owner')!r} "
                    f"(started {prior.get('started_at')!r})"
                )
            # Sprint 22a — surface the DISPLACED session's own history-row
            # id (if it had one) as an internal key, popped off by
            # `_ams_record_history()` and closed with `_displaced_
            # end_reason`. Never leaked to any caller beyond that.
            return {
                **_session_dict(mode, user, role), "_raw_value": new_value_str,
                "_displaced_history_id": prior.get("history_id"),
                "_displaced_end_reason": end_reason,
            }

        await s.rollback()
        if parsed_existing is None:
            raise ModeSessionConflict(owner=None, mode=None, started_at=None)
        raise ModeSessionConflict(
            owner=parsed_existing.get("owner"), mode=parsed_existing.get("mode"),
            started_at=parsed_existing.get("started_at"),
            owner_role=parsed_existing.get("owner_role"),
        )


def _ims_safe_start_params(mode: str, params: "dict | None") -> "dict | None":
    """`_insert_mode_session_history()` helper — a JSON round-trip
    sanity check (`default=str` so a non-trivial value like a `date`
    serializes rather than raising) on the caller's own `params` dict
    BEFORE it's handed to the ORM insert.

    Sprint 22b — this check must run (and degrade to `None` on failure)
    BEFORE the insert, never after: the insert itself is wrapped in a
    best-effort `except Exception: return None` that treats ANY failure
    — including a bad `start_params` value — as "the whole history row
    insert failed", which would silently regress Sprint 22a's own
    history bookkeeping (no row at all) over a Sprint-22b-only field
    that happens to be unserializable. Isolating the check here means a
    bad `params` value only ever costs this one field, never the row."""
    if params is None:
        return None
    import json as _json
    try:
        return _json.loads(_json.dumps(params, default=str))
    except (TypeError, ValueError) as e:
        logger.warning(
            f"[execution] start_params not JSON-safe (mode={mode!r}), "
            f"storing None instead: {e}"
        )
        return None


async def _insert_mode_session_history(
    mode: str, user: "str | None", role: "str | None",
    params: "dict | None" = None,
) -> "int | None":
    """Insert a new `ModeSession` history row for a freshly acquired
    session. Best-effort: ANY failure here (bad DB connection, migration
    not yet run, etc.) is logged at WARNING and returns `None` — history
    bookkeeping must never fail the acquire itself, which has already
    succeeded by the time this is called.

    Sprint 22b — `params` (the acquiring driver's own `start()` kwargs,
    `None` for paper/shadow and for `start_run()`'s multi-iteration
    acquire) is stored on the new `start_params` column via
    `_ims_safe_start_params()`'s pre-insert safety check — see that
    helper's own docstring for why the check must happen BEFORE this
    function's try/except, not inside it."""
    from backend.api.database import async_session
    from backend.api.models import ModeSession

    safe_params = _ims_safe_start_params(mode, params)
    try:
        async with async_session() as s:
            row = ModeSession(
                mode=mode, owner=user, owner_role=role, boot_id=BOOT_ID,
                start_params=safe_params,
            )
            s.add(row)
            await s.commit()
            await s.refresh(row)
            return row.id
    except Exception as e:
        logger.warning(f"[execution] history row insert failed (mode={mode!r}): {e}")
        return None


def _close_safe_summary(summary: "dict | None") -> "dict | None":
    """`_close_mode_session_history()` helper — a JSON round-trip sanity
    check on the caller's own `summary` dict, mirroring `_ims_safe_
    start_params()`'s exact precedent (same reason: this function's own
    DB write is wrapped in a best-effort `except Exception`, so a bad
    `summary` value must only ever cost this one field, never the whole
    `ended_at`/`end_reason` close)."""
    if summary is None:
        return None
    import json as _json
    try:
        return _json.loads(_json.dumps(summary, default=str))
    except (TypeError, ValueError) as e:
        logger.warning(f"[execution] summary not JSON-safe, storing None instead: {e}")
        return None


async def _close_mode_session_history(
    history_id: "int | None", end_reason: str, summary: "dict | None" = None,
) -> None:
    """Stamp `ended_at`/`end_reason` on a `ModeSession` row. No-op for
    `history_id=None` (a row that was never created, e.g. the insert
    above failed). Idempotent — only matches a row that's still open
    (`ended_at IS NULL`), so closing the same id twice is a harmless
    second no-op rather than overwriting a real end reason/timestamp.
    Never raises — a failure here must never block whatever release/
    takeover/boot-cleanup path called it.

    Sprint 27 — `summary` (default `None`) is stamped onto the new
    `ModeSession.summary` column alongside `ended_at`/`end_reason`, so a
    past sim/replay session's end-of-run P&L summary is visible after the
    run ends, not just in a live response. `None` leaves the column at
    its default `NULL` (every pre-Sprint-27 caller, and every caller with
    nothing to summarize)."""
    if history_id is None:
        return
    from sqlalchemy import update as sa_update
    from backend.api.database import async_session
    from backend.api.models import ModeSession

    try:
        async with async_session() as s:
            await s.execute(
                sa_update(ModeSession)
                .where(ModeSession.id == history_id, ModeSession.ended_at.is_(None))
                .values(
                    ended_at=datetime.now(timezone.utc),
                    end_reason=end_reason,
                    summary=_close_safe_summary(summary),
                )
            )
            await s.commit()
    except Exception as e:
        logger.warning(
            f"[execution] history row close failed (id={history_id}, "
            f"reason={end_reason!r}): {e}"
        )


async def _patch_session_history_id(raw_value: "str | None", history_id: int) -> "str | None":
    """Exact-match CAS rewrite of the stored `execution.active_session`
    JSON to add a `history_id` key, using `raw_value` (the exact string
    `_cas_acquire()` just wrote) as the exact-match guard.

    Returns the NEW, patched JSON string on success — callers must use
    this as their own `_raw_value` from here on, since every release path
    releases via an exact string match and the row's real value has now
    changed. Returns `None` when the patch doesn't land (the row no
    longer equals `raw_value` — e.g. a concurrent release/re-acquire
    already changed it), in which case the caller's session is already
    gone/invalid and there is nothing to patch."""
    if raw_value is None:
        return None
    try:
        parsed = json.loads(raw_value)
    except (TypeError, ValueError):
        return None
    if not isinstance(parsed, dict):
        return None
    parsed["history_id"] = history_id
    patched = json.dumps(parsed)

    from sqlalchemy import update as sa_update
    from backend.api.database import async_session
    from backend.api.models import Setting

    try:
        async with async_session() as s:
            stmt = (
                sa_update(Setting)
                .where(Setting.key == _SESSION_KEY, Setting.value == raw_value)
                .values(value=patched)
            )
            result = await s.execute(stmt)
            ok = result.rowcount > 0
            await s.commit()
            return patched if ok else None
    except Exception as e:
        logger.warning(f"[execution] history_id patch failed: {e}")
        return None


async def _ams_record_history(
    session: dict, mode: str, user: "str | None", role: "str | None",
    params: "dict | None" = None,
) -> dict:
    """`acquire_mode_session()` helper — best-effort durable history
    bookkeeping for a session the CAS acquire above has ALREADY
    successfully granted. Never raises; any failure in here leaves
    `session` unpatched (no `history_id`, `get_current_history_id()`
    stays at its prior value) rather than undoing or blocking the
    already-successful acquire.

    0. F3/P2-2 (audit iteration 1) — a true no-op same-owner/same-mode
       re-pick sets `_skip_history` on `session`; this function returns
       it unmodified (no new history row, no displaced-row close) since
       nothing about the session actually changed.
    1. Closes the DISPLACED session's history row (if this was a force
       takeover, or a same-owner mode switch, and that prior session had
       one) with whichever `_displaced_end_reason` `_cas_acquire()` chose
       (defaults to `"force_takeover"` for every pre-F3 caller that never
       set this key, preserving their exact prior behaviour).
    2. Inserts a fresh history row for the newly acquired session,
       carrying `params` on the new `start_params` column (Sprint 22b).
    3. Patches the stored JSON to carry the new row's id, so every
       exact-match release downstream (which reads `session["_raw_value"]`)
       uses the PATCHED string, not the pre-patch one `_cas_acquire()`
       originally wrote.
    4. Updates the process-local `_CURRENT_HISTORY_ID` accessor.
    """
    if session.pop("_skip_history", False):
        return session
    displaced_history_id = session.pop("_displaced_history_id", None)
    displaced_end_reason = session.pop("_displaced_end_reason", "force_takeover")
    if displaced_history_id is not None:
        await _close_mode_session_history(displaced_history_id, displaced_end_reason)

    history_id = await _insert_mode_session_history(mode, user, role, params)
    if history_id is None:
        return session

    raw_value = session.get("_raw_value")
    patched = await _patch_session_history_id(raw_value, history_id)
    if patched is None:
        # The row we just inserted has no matching session anymore (the
        # patch's exact-match CAS lost a race) — close it immediately
        # rather than leaving an orphaned, permanently-open history row.
        await _close_mode_session_history(history_id, "patch_race_lost")
        return session

    session["_raw_value"] = patched
    _set_current_history_id(history_id)
    return session


async def acquire_mode_session(
    user: "str | None", role: "str | None", mode: str, *, force: bool = False,
    params: "dict | None" = None,
) -> dict:
    """Acquire the system-wide non-live session lock for `mode`
    (sim, replay, paper or shadow — one shared `execution.active_session`
    row covers all four).

    Raises `ModeSessionConflict` when already held by someone else,
    unless `force=True` AND `role in _FORCE_ROLES` (`admin`/
    `designated` — OD-8, widened audit-1/F3/P2-2 to match everything
    `admin_guard` itself admits), in which case the prior session is
    overwritten unconditionally and a WARNING is logged naming both the
    taking-over user and the prior owner. The SAME caller re-acquiring
    their own already-held session is never a conflict against
    themselves — see `_cas_acquire()`'s own docstring.

    Sprint 22a — once the CAS acquire itself has succeeded (and
    `_SESSION_LOCK` has been released — the history bookkeeping below
    doesn't need same-process serialization; the DB CAS inside
    `_cas_acquire()` is the only real atomicity guarantee, and it has
    ALREADY run and committed by this point), records a durable
    `ModeSession` history row via `_ams_record_history()`. That
    bookkeeping is itself best-effort and cannot fail this acquire — see
    that helper's own docstring. `_cas_acquire()`'s own CAS statement is
    deliberately untouched by this sprint, so the real atomicity proof in
    `TestRealConcurrencyProof` (which calls `_cas_acquire()` directly,
    bypassing this wrapper and its history bookkeeping entirely) stays
    valid.

    Sprint 22b — `params` (default `None`, fully additive/backward-
    compatible: every pre-existing caller that omits it is unaffected)
    is the acquiring driver's own `start()` kwargs, stored on the new
    `ModeSession.start_params` column so a past sim/replay session can
    be re-run later. `paper`/`shadow` callers (`set_mode()`'s own
    `_sm_apply_target()`) never pass it — see `ModeSession.start_params`'s
    own docstring for why those two modes have nothing to replay.
    """
    async with _SESSION_LOCK:
        session = await _cas_acquire(mode, user, role, force=force)
    return await _ams_record_history(session, mode, user, role, params)


async def _rms_close_history(
    raw_value: "str | None", end_reason: str, summary: "dict | None" = None,
) -> None:
    """`release_mode_session()` helper — close the just-released session's
    `ModeSession` history row (parsed out of the raw JSON that was just
    cleared) and clear `_CURRENT_HISTORY_ID` IF that accessor still points
    at the id being closed (it may already point at a DIFFERENT, newer
    session's id — e.g. this release call is for a stale/displaced
    session, not the current process's active one — in which case the
    accessor is left alone). A row with no `history_id` (the insert at
    acquire time failed, or this is a pre-Sprint-22a leftover) is a
    silent no-op.

    Sprint 27 — `summary` (default `None`, fully additive) is the
    computed end-of-run P&L summary (`backend.api.algo.
    mode_session_summary.compute_session_summary()`'s own return value)
    a driver's own release call site passes through. `None` for every
    pre-existing caller that omits it (e.g. `release_stale_sessions_on_
    boot()`'s cleanup path, which has no live driver state to summarize)."""
    parsed = _parse_session_value(raw_value)
    if parsed is None:
        return
    history_id = parsed.get("history_id")
    if history_id is None:
        return
    await _close_mode_session_history(history_id, end_reason, summary)
    if get_current_history_id() == history_id:
        _set_current_history_id(None)


async def release_mode_session(
    user: "str | None" = None, *, mode: "str | None" = None,
    expected_value: "str | None" = None, end_reason: str = "released",
    summary: "dict | None" = None,
) -> bool:
    """Release the system-wide non-live session lock (sim, replay, paper
    or shadow).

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

    Sprint 22a — `end_reason` (default `"released"`, the ordinary
    operator/driver-initiated stop) is stamped on the closed `ModeSession`
    history row via `_rms_close_history()`, called only on an actual
    release (never on a no-op `False` return). `release_stale_sessions_on_
    boot()` passes `"stale_boot_cleanup"`.

    Sprint 27 — `summary` (default `None`, additive) is the driver's own
    computed end-of-run P&L summary, forwarded to `_rms_close_history()`
    only on the `expected_value` (preferred) release path — every driver
    call site uses that path. The read-then-CAS fallback below has no
    live driver state to summarize (it's used for a stale/third-party
    release), so it never passes one.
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
            if ok:
                await _rms_close_history(expected_value, end_reason, summary)
            return ok

        row = (await s.execute(
            select(Setting).where(Setting.key == _SESSION_KEY)
        )).scalar_one_or_none()
        if row is None or not row.value:
            await s.rollback()
            return False
        # Capture the raw value BEFORE the UPDATE/commit below — `s.commit()`
        # expires this ORM object by default, so reading `row.value` AFTER
        # commit would trigger a fresh SELECT and silently read back the
        # NEW (post-update, now-empty) value instead of the one we're
        # actually closing history for.
        old_value = row.value
        parsed = _parse_session_value(old_value)
        if mode is not None and (parsed is None or parsed.get("mode") != mode):
            await s.rollback()
            return False
        stmt = (
            update(Setting)
            .where(Setting.key == _SESSION_KEY, Setting.value == old_value)
            .values(value="")
        )
        result = await s.execute(stmt)
        ok = result.rowcount > 0
        await s.commit()
        if ok:
            await _rms_close_history(old_value, end_reason)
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


async def _read_session_raw() -> "tuple[str | None, dict | None]":
    """Fresh (never cached) raw-plus-parsed read of the current session
    row. `(None, None)` when the row is absent entirely, `("", None)`
    when free, or `(raw_json_string, parsed_dict)` when occupied.

    Exists so a caller that needs to both CHECK ownership and later
    RELEASE with an exact-match CAS (`ensure_session_release_allowed()`
    below) can do both from the SAME read, closing the gap between the
    check and the release rather than re-reading (and potentially
    racing) a second time."""
    from sqlalchemy import select
    from backend.api.database import async_session
    from backend.api.models import Setting

    async with async_session() as s:
        row = (await s.execute(
            select(Setting).where(Setting.key == _SESSION_KEY)
        )).scalar_one_or_none()
    if row is None:
        return None, None
    return row.value, _parse_session_value(row.value)


async def ensure_session_release_allowed(
    user: "str | None", role: "str | None", *, force: bool = False,
) -> "str | None":
    """F3/P2-3, F4/P2-4 (audit iteration 1) — shared ownership gate for
    every path that clears/overwrites the system-wide non-live session
    WITHOUT itself going through the normal `acquire_mode_session()`
    acquire flow: dev's `idle` navbar target (`_sm_apply_target()`) and
    `PATCH /api/admin/global-switches`'s `paper_trading_mode` writer
    (`admin.py:update_global_switches`), which flips the exact same
    settings `paper_trading_mode`/`shadow_mode` flags a navbar `paper`/
    `shadow` pick would, but with no acquire of its own.

    A free session, or one owned by `user` (the SAME caller), is always
    allowed through with no force needed — mirrors `_cas_acquire()`'s
    own same-owner carve-out on the acquire side. A session owned by
    someone else raises `ModeSessionConflict` UNLESS `force=True` AND
    `role` is in `_FORCE_ROLES` — the IDENTICAL escalation `_cas_
    acquire()` already uses, reused here rather than a second,
    independently-invented gate (same "conflict-then-force" shape
    `set_mode()`'s own 409 mapping already understands).

    Returns the session row's raw stored value (`""` when free, `None`
    when the row doesn't exist at all, or the occupying JSON string) so
    a caller that needs to release exactly what it just checked can do
    so with `release_mode_session(expected_value=<that value>)` instead
    of a second, separately-racing bare release.
    """
    raw, parsed = await _read_session_raw()
    if not parsed:
        return raw
    owner = parsed.get("owner")
    if user is not None and owner == user:
        return raw
    if force and _can_force(role):
        logger.warning(
            f"[execution] FORCE release of {parsed.get('mode')!r} session — "
            f"{user!r} (role={role}) is clearing it from {owner!r} "
            f"(started {parsed.get('started_at')!r})"
        )
        return raw
    raise ModeSessionConflict(
        owner=owner, mode=parsed.get("mode"),
        started_at=parsed.get("started_at"), owner_role=parsed.get("owner_role"),
    )


def ensure_session_actor_allowed(
    session_value: "str | None", user: "str | None", role: "str | None",
) -> None:
    """G5 (audit iteration 2) — ownership gate for a route that wants to
    stop/step a SPECIFIC driver's OWN in-flight session, given the exact
    raw value that driver's own acquire stored on `self._session_value`
    (e.g. `SimDriver._session_value` / `ReplayDriver._session_value`) —
    deliberately NOT a fresh read of the shared `execution.active_session`
    DB row the way `ensure_session_release_allowed()` above does. That
    row can be held by an unrelated `paper`/`shadow` session while THIS
    driver itself holds nothing (its own `_session_value` is `None`), and
    a fresh DB read there would wrongly raise a conflict for a harmless
    no-op stop/step that today's `SimDriver.stop()` /
    `ReplayDriver.stop()` already treat as a pass-through. Reading the
    driver's OWN recorded value instead makes "nothing running" a
    guaranteed no-op here too, with no special-casing needed by the
    caller.

    `session_value is None` (this driver currently holds no session) is
    always a no-op — never raises. A caller only needs to call this
    right before actually stopping/stepping a driver that reports an
    active run; the `None` branch means "there's nothing to protect".

    Allowed when the caller IS the recorded owner, or when `role` is a
    force-capable role (`_FORCE_ROLES` — `admin`/`designated`, the SAME
    escalation `acquire_mode_session()` / `ensure_session_release_
    allowed()` above already use). Deliberately does NOT require a
    separate `force=true` opt-in flag the way those two do for a NEW
    session's acquire/release — stopping or single-stepping ANOTHER
    operator's already-running sim/replay from an already-privileged
    admin/designated account is exactly the override `_FORCE_ROLES`
    exists to allow, and `/api/simulator/stop`, `/api/simulator/step`
    and `/api/replay/stop` take no request body today; requiring an
    explicit `?force=true` there (with no frontend change in scope for
    this fix) would make the override reachable only via a hand-crafted
    API call — a regression from today's unrestricted `stop()`/`step()`,
    not an improvement to it.

    Raises `ModeSessionConflict` (mapped to HTTP 409 by the caller,
    exactly like every other ownership conflict this module raises) when
    `user`/`role` may not act on it.

    Known, deliberate tradeoff — NOT fixed here: `SimDriver.start_run()`
    acquires its multi-iteration session anonymously
    (`user=None, role=None` — see that method's own docstring), so a
    `start_run()` session's recorded `owner` is always `None`. This
    function treats `owner=None` as FOREIGN, matching `_ensure_opposite_
    driver_release_allowed()`'s own identical convention just below
    (`user is not None and owner == user` can never be true for it). The
    practical effect: a non-admin/designated caller who started their
    OWN multi-iteration run via `/api/simulator/start-run` cannot stop it
    through this gate — only an admin/designated account can, because no
    identity was ever recorded for that run to match the caller against.
    Fixing this would mean threading `user`/`role` through `start_run()`'s
    own acquire, a change to that method's existing, documented Sprint 14
    design decision — out of scope for this fix.
    """
    if session_value is None:
        return
    parsed = _parse_session_value(session_value)
    owner = parsed.get("owner") if parsed else None
    if user is not None and owner == user:
        return
    if _can_force(role):
        return
    raise ModeSessionConflict(
        owner=owner, mode=(parsed.get("mode") if parsed else None),
        started_at=(parsed.get("started_at") if parsed else None),
        owner_role=(parsed.get("owner_role") if parsed else None),
    )


async def _ensure_opposite_driver_release_allowed(
    target: str, user: "str | None", role: "str | None", force: bool,
) -> None:
    """F3/P2-3 (audit iteration 1) — `_sm_apply_target()`'s `sim`/
    `replay` branch helper. `_stop_drivers(exclude=target)` stops
    whichever driver ISN'T `target` — so the only session that branch
    can actually destroy is one whose `mode` is the OPPOSITE of
    `target`. Gate on exactly that: picking SIM while someone ELSE's
    SIM is already running destroys nothing (`exclude="sim"` protects
    it), so that case must never 409 and block ordinary navbar
    navigation to the workspace for no safety reason — only picking SIM
    while someone else's REPLAY is active (or vice versa) is genuinely
    destructive and needs this gate.

    A session with `owner=None` (e.g. a `start_run()` multi-iteration
    session, which omits a human owner) is still treated as FOREIGN —
    `user is not None and owner == user` can never be true for it,
    exactly like `ensure_session_release_allowed()`'s own same-owner
    check.
    """
    other = "replay" if target == "sim" else "sim"
    session = await current_mode_session()
    if session is None or session.get("mode") != other:
        return
    owner = session.get("owner")
    if user is not None and owner == user:
        return
    if force and _can_force(role):
        logger.warning(
            f"[execution] FORCE release of {other!r} session via the "
            f"{target!r} navbar pick — {user!r} (role={role}) is "
            f"clearing it from {owner!r} "
            f"(started {session.get('started_at')!r})"
        )
        return
    raise ModeSessionConflict(
        owner=owner, mode=other,
        started_at=session.get("started_at"), owner_role=session.get("owner_role"),
    )


async def ensure_opposite_driver_stopped(
    target: str, user: "str | None", role: "str | None", force: bool,
) -> None:
    """G3 (audit iteration 2) — closes a confirmed cross-driver
    concurrency bug: `SimDriver.start()` / `ReplayDriver.start()`
    acquire the system-wide session lock directly via `_sd_acquire_
    session_or_raise()` / `_rd_acquire_session_or_raise()`, bypassing
    the navbar's own `_sm_apply_target()` `sim`/`replay` branch — the
    ONLY place that previously paired `_ensure_opposite_driver_release_
    allowed()` with an actual `_stop_drivers(exclude=target)` call.

    A same-owner (or forced) cross-mode switch — e.g. the same operator
    already owns a `sim` run and calls `ReplayDriver.start()` directly
    — resolved as a harmless `same_owner_switch` in `_cas_acquire()`'s
    own DB row: ownership is overwritten with ZERO effect on the
    previously-active driver's own in-memory `active`/`_run_active`
    state or its `_run_loop()` background task. Both engines then ran
    genuinely concurrently against the same shared dev state (e.g.
    `backend/api/algo/paper.py`'s paper-trading tables). A FORCED
    takeover of a DIFFERENT owner's opposite-mode driver had the
    identical gap — `_cas_acquire()`'s force branch overwrites the row
    but never touches the real driver object either.

    Called from `SimDriver._sd_acquire_session_or_raise()` and
    `ReplayDriver._rd_acquire_session_or_raise()`, BEFORE their own
    `acquire_mode_session()` call — stop-then-acquire, never the
    reverse. Acquiring first would let `_cas_acquire()` close the prior
    driver's history row as `same_owner_switch` with no summary before
    that driver's own `stop()` ever computes one (Sprint 27/28), and a
    fail-closed refusal below would then have an already-mutated DB row
    to roll back. Stopping first means a refusal here never touches the
    session row at all — `acquired_here` stays unset, nothing to
    release.

    Two steps:
      1. `_ensure_opposite_driver_release_allowed()` — the SAME
         ownership gate the navbar path already uses. A genuine
         conflict (a DIFFERENT owner, no force) raises
         `ModeSessionConflict`/409 exactly as before this fix, with NO
         change to that existing protection — `stop()` is never even
         reached in that case.
      2. If the opposite driver is genuinely running (`active` OR, for
         `SimDriver`'s multi-iteration `start_run()`, `_run_active` —
         `self.active` alone can read False BETWEEN iterations while
         the run is still genuinely in flight), call its real `stop()`.
         A `stop()` failure does not itself refuse the new start — this
         function re-checks the driver's own flags AFTER the `stop()`
         attempt and refuses (fails closed) only if the opposite driver
         still reads as running. `stop()`'s own internal teardown
         (recording flush, summary computation) can raise without the
         driver itself having failed to actually stop; re-checking the
         OBSERVED post-state, not the exception, avoids refusing a
         start that the stop actually completed.

    Never called for a same-mode start (sim→sim, replay→replay) — both
    drivers already refuse a second start via their own `self.active`/
    `self._run_active` pre-check (`start()`'s own guard, `start_run()`'s
    `_sd_validate_run_params()`) BEFORE ever reaching `_sd_acquire_
    session_or_raise()`/`_rd_acquire_session_or_raise()`, so this
    function is only ever reached on a genuine CROSS-mode acquire
    attempt.

    Raises `SimGuardError` (sim side) or `RuntimeError` (replay side)
    on a confirmed stop failure, matching each route's own existing
    exception-to-HTTP-400 mapping (`SimulatorController.start()` catches
    `SimGuardError`; `ReplayController.start()` catches `RuntimeError`)
    rather than a bare exception type one of the two routes wouldn't
    map, which would surface as an unexplained 500.
    """
    other = "replay" if target == "sim" else "sim"
    if other == "replay":
        from backend.api.algo.replay.driver import get_replay_driver
        drv = get_replay_driver()
    else:
        from backend.api.algo.sim.driver import get_driver
        drv = get_driver()

    def _is_running() -> bool:
        return bool(getattr(drv, "active", False)) or bool(
            getattr(drv, "_run_active", False)
        )

    if not _is_running():
        return

    # Ownership gate FIRST, before touching the driver at all — mirrors
    # `_sm_apply_target()`'s own "gate, then stop" ordering. Raises
    # ModeSessionConflict for a different, non-forcing owner.
    await _ensure_opposite_driver_release_allowed(target, user, role, force)

    try:
        await drv.stop()
    except Exception as e:
        logger.error(
            f"[execution] {other!r} driver's own stop() raised while "
            f"confirm-stopping it before starting {target!r}: {e}"
        )

    if _is_running():
        msg = (
            f"Could not confirm the active {other} session has stopped "
            f"before starting {target} — refusing to start concurrently."
        )
        if target == "sim":
            from backend.api.algo.sim.driver import SimGuardError
            raise SimGuardError(msg)
        raise RuntimeError(msg)


async def _restore_dev_active_after_session_end(
    reason: str = "sim/replay natural end (audit-1/F3/P2-5)",
) -> None:
    """F3/P2-5 (audit iteration 1) — sim/replay session-end helper.
    Originally called ONLY by `SimDriver._sd_release_own_session()` /
    `ReplayDriver._rd_release_own_session()` after their own `release_
    mode_session()` call has genuinely, successfully cleared the
    system-wide session lock (never on a no-op release — e.g. a forced
    takeover already overwrote the row with a DIFFERENT session before
    this driver's own release ran, in which case its release call is a
    harmless CAS no-op and touching `dev_active` here would incorrectly
    clear the flag the NEW session owner still needs; `_sm_apply_
    updates()` always applies the new owner's own `dev_active` value
    AFTER `_stop_drivers()` returns, so this function running first in
    that sequence is harmless too — see `_sm_apply_target()`'s `paper`/
    `shadow`/`sim`/`replay` branches for why the ordering always works
    out).

    G6 (audit iteration 2) — also called by `release_stale_sessions_on_
    boot()` after it clears a stale `sim`/`replay` row left over from a
    crashed/restarted process (see that function's own docstring). Same
    guard, same reasoning: there is only ONE system-wide session row, so
    if boot cleanup is clearing a `sim`/`replay` row there is, by
    construction, no concurrently-active `paper`/`shadow` row for this
    call to disturb — and `on_startup` finishes before Litestar serves
    any request, so nothing can race in and re-acquire the lock between
    the boot cleanup's own release and this function's own re-check
    below. The `current_mode_session() is not None` guard still applies
    unconditionally regardless of caller, so this is defense in depth,
    not something boot-time needed a special case for.

    `execution.dev_active` is set TRUE by `_sm_apply_target()`'s `paper`/
    `shadow`/`sim`/`replay` branches purely as a side effect — "so
    SimDriver/ReplayDriver writes flow through the same code paths the
    live engine uses" (see those branches' own comments) — it is NOT
    itself a record of "paper/shadow was explicitly chosen". Once the
    session that flag was set for has genuinely ended with nothing else
    having acquired it meanwhile, there is no remaining reason for the
    engine to stay "on": leaving it `true` is exactly P2-5's bug — the
    navbar keeps showing PAPER, `is_engine_idle()` (background.py's task
    gate) never goes back to idle, and agents keep writing paper
    `AlgoOrder` rows for a session that is actually empty. G6 closes the
    same gap for the boot-time cleanup path: without this call, a stale
    `sim`/`replay` row cleared on boot left `dev_active` stuck `true`
    forever (until some unrelated later event happened to flip it),
    because the prior fix only wired the two drivers' own NATURAL-end
    paths, never the boot-time STALE-cleanup path.

    `reason` (default: the original sim/replay natural-end wording) is
    folded into the persisted `Setting.description` only — purely
    cosmetic, never read back by any code path — so a boot-time caller
    can pass a description that doesn't misleadingly claim a natural
    end happened.

    Best-effort: never raises. Branch-agnostic rather than guarded by
    `is_prod_branch()` — every caller (sim/replay driver natural end,
    and now boot-time stale-session cleanup) is itself already
    unreachable on prod (`assert_enabled()`/`ReplayDriver.start()`
    refuse there, and `release_stale_sessions_on_boot()`'s own `mode not
    in ("sim", "replay")` early return means a stale row can only ever
    be `sim`/`replay`, which prod cannot have produced), so a stray call
    on prod would just be a no-op write to a flag prod's own `_get_
    current_mode()` never reads.
    """
    try:
        if await current_mode_session() is not None:
            # Something else acquired the lock in the tiny window since
            # our own release — leave dev_active alone; it's the NEW
            # owner's concern now.
            return
        from backend.shared.helpers.settings import set_bool, reload_cache
        await set_bool(
            "execution.dev_active", False, category="execution",
            description=(
                f"Reset by {reason} — the session that set this flag "
                "true has ended and the system-wide session lock is "
                "free."
            ),
        )
        await reload_cache()
    except Exception as e:
        logger.warning(f"[execution] dev_active reset after session end failed: {e}")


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
    paper/shadow here (the owned paper/shadow session wiring shipped in
    Sprint 15, via `set_mode`); this function only needs to
    correctly leave such a row alone, which the `mode not in
    ("sim", "replay")` check below already does.

    Sprint 22a — a surviving `paper`/`shadow` row's own `history_id` is
    rehydrated into `_CURRENT_HISTORY_ID` HERE, before the `mode not in
    ("sim", "replay")` early return — this is exactly the case that
    rehydration exists for: a `sim`/`replay` session never survives a
    restart (cleared below), so only `paper`/`shadow` ever reaches this
    point with a session genuinely still open from before the restart.

    G6 (audit iteration 2) — a genuine release below also resets
    `execution.dev_active` via `_restore_dev_active_after_session_end()`,
    mirroring `SimDriver`/`ReplayDriver`'s own natural-end release paths.
    See that helper's own docstring for the full reasoning and why this
    is always safe (there is only one session row, so clearing a stale
    `sim`/`replay` row here can never coincide with a genuinely active
    `paper`/`shadow` row needing the same flag).
    """
    session = await current_mode_session()
    if session is None:
        return
    mode = session.get("mode")
    if mode not in ("sim", "replay"):
        history_id = session.get("history_id")
        if history_id is not None:
            _set_current_history_id(history_id)
        return
    if session.get("boot_id") == BOOT_ID:
        # Structurally near-impossible (a fresh process can't already own
        # a session at the moment this runs) — kept as a defensive no-op.
        return
    released = await release_mode_session(mode=mode, end_reason="stale_boot_cleanup")
    if released:
        logger.warning(
            f"[execution] cleared stale {mode!r} session from a previous "
            f"process on boot (owner={session.get('owner')!r}, "
            f"started={session.get('started_at')!r})"
        )
        # G6 (audit iteration 2) — mirrors `SimDriver._sd_release_own_
        # session()` / `ReplayDriver._rd_release_own_session()`'s own
        # "only on a genuine release" call of this same helper. Without
        # this, `execution.dev_active` stayed stuck `true` forever after
        # a crash/restart cleared a stale sim/replay row, because the
        # prior fix (F3/P2-5) only wired the two drivers' own natural-end
        # paths, never this boot-time stale-cleanup path. See that
        # helper's own docstring for why this can never stomp a
        # different, still-genuinely-active session.
        await _restore_dev_active_after_session_end(
            reason="a stale sim/replay session cleared on boot (audit-2/G6)",
        )

# Navbar dropdown lists ONLY the persistent master-toggle modes
# (prod: LIVE / HALT. Dev: PAPER / SHADOW, Sprint 8). SIM and REPLAY are transient workspaces —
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
# Dev never resolves to live (`_get_current_mode`'s dev branch returns only
# idle/paper/shadow/sim/replay), so LIVE stays excluded from the dev list —
# picking it there would be a silent no-op. Sprint 8 —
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


class ModeSessionInfo(msgspec.Struct):
    """Sprint 22a — one row of `GET /api/admin/execution/sessions`'s
    history list. Mirrors a `ModeSession` DB row plus the two counts a
    consumer needs without a second round-trip."""
    id: int
    mode: str
    owner: "str | None"
    started_at: str
    ended_at: "str | None"
    end_reason: "str | None"
    order_count: int
    event_count: int
    # Sprint 22b — additive/defaulted so no existing caller breaks. Lets
    # the frontend decide whether a row's "Replay" button is enabled
    # without guessing from `mode` alone (paper/shadow never have
    # `start_params`, but a pre-Sprint-22b sim/replay row doesn't either).
    # Deliberately never the params payload itself — `custom_positions`/
    # `accounts` can carry raw account codes, and this list endpoint has
    # no reason to ship that over the wire for a row the operator hasn't
    # asked to replay yet.
    has_start_params: bool = False
    # Sprint 29 — `ModeSession.summary` verbatim (the end-of-run P&L
    # summary `compute_session_summary()` already computes and stamps
    # onto the row at session-close time, Sprint 27/28, now carrying a
    # downsampled `equity_curve` key too). Exposed as ONE dict field
    # rather than flattened into several `ModeSessionInfo` fields,
    # because a detail/chart view needs several of its keys together at
    # once, and a single field absorbs a future shape change to
    # `compute_session_summary()`'s own return dict with zero schema
    # churn here. `None` for a session still open, for paper/shadow (no
    # run to summarize), and for any pre-Sprint-27 row — never a crash,
    # never a required field.
    summary: "dict | None" = None


class ModeSessionListResponse(msgspec.Struct):
    sessions: list[ModeSessionInfo]


class SessionReplayRequest(msgspec.Struct):
    """Sprint 22b — body of `POST /sessions/{id}/replay`. Mirrors
    `ExecutionModeRequest.force` / `SimStartRequest.force` /
    `ReplayStartRequest.force`: admin/designated-only (`_FORCE_ROLES`)
    takeover of another operator's currently-active session, sent
    explicitly rather than inferred, same one-shot-override convention
    as every other `force` field in this effort."""
    force: bool = False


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
    # Iteration 3 — true iff the caller's resolved role is `designated`,
    # i.e. the ONE role `_can_toggle_live_lock()` allows to lock (HALT)
    # or unlock (LIVE) live trading. Mirrors the EXACT SAME role check
    # `set_mode()` enforces (`_sm_require_live_lock_role()`) — this is
    # not a second, independent check; it's the one source of truth the
    # frontend gates its interactive HALT/LIVE controls on, so a
    # non-designated caller (including `admin`) never sees a control
    # that would just 403 when clicked. Populated on both GET and POST
    # (POST reflects the role that just attempted the switch — since a
    # non-designated live/halt attempt never reaches the POST success
    # path at all, this is always accurate there too).
    can_toggle_live_lock: bool = False


class ExecutionModeRequest(msgspec.Struct):
    mode: str
    # Sprint 15 — admin/designated-only (`_FORCE_ROLES`, widened
    # audit-1/F3/P2-2) override to take over the system-wide session
    # lock from whoever currently holds it (paper/shadow via the
    # navbar, and now `idle`/`sim`/`replay`'s own release-path gates —
    # see `ensure_session_release_allowed()`/`_ensure_opposite_driver_
    # release_allowed()`). Mirrors `SimStartRequest.force`/
    # `ReplayStartRequest.force` from Sprint 14. Ignored (treated as a
    # normal conflict) for any caller whose resolved role isn't in
    # `_FORCE_ROLES` — see `acquire_mode_session()`'s own force+role
    # check.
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

    # Check sim driver. Dev-only since Sprint 7 (D6): SimDriver.assert_enabled()
    # refuses on prod, so this check is a no-op there.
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
    # own docstring: this system requires exactly one API worker process
    # (`ramboq_api.service` runs `--workers 1`), so there is no cross-worker
    # chip staleness to defend against here today; the safety-critical
    # read-through is `execute()`'s job (and the manual-ticket/basket
    # gates), not the navbar display.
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
        # F3/P2-3 (audit iteration 1) — IDLE used to release whatever
        # non-live session was held with ZERO ownership check (any
        # admin picking IDLE could silently clear another operator's
        # paper/shadow session). Gate FIRST, before any other side
        # effect, mirroring the `paper`/`shadow` branches' own
        # "acquire/check before touching anything else" ordering. Raises
        # `ModeSessionConflict` (mapped to HTTP 409 by `set_mode()`) for
        # a session owned by someone else without a valid force.
        raw = await ensure_session_release_allowed(user, role, force=data.force)
        updates["execution.dev_active"] = "false"
        await _stop_drivers()
        if raw:
            # Release with the EXACT value just validated (closes the
            # gap between the check and the release) rather than a bare
            # unconditional `release_mode_session()`, which would
            # re-read and clear whatever is THERE at release time —
            # possibly a different session that raced in after the
            # check above ran.
            await release_mode_session(expected_value=raw)
        _stop_ticker_if_running()

    elif target == "paper":
        session = await acquire_mode_session(user, role, "paper", force=data.force)
        # F3/P2-2 (audit iteration 1) — a true no-op same-owner re-pick
        # (`_cas_acquire()`'s `_noop_reacquire` marker) wrote NOTHING
        # new; `acquired_session_value` must stay `None` so the
        # release-on-failure safety net below (and `set_mode()`'s own
        # outer one) can never release a PRE-EXISTING session this call
        # didn't create.
        acquired_session_value = (
            None if session.get("_noop_reacquire") else session.get("_raw_value")
        )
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
            if acquired_session_value is not None:
                await release_mode_session(
                    expected_value=acquired_session_value, mode=acquired_session_mode,
                )
            raise

    elif target == "shadow":
        session = await acquire_mode_session(user, role, "shadow", force=data.force)
        # F3/P2-2 — same no-op guard as the `paper` branch above.
        acquired_session_value = (
            None if session.get("_noop_reacquire") else session.get("_raw_value")
        )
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
            if acquired_session_value is not None:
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
        #
        # F3/P2-3 (audit iteration 1) — `_stop_drivers(exclude=target)`
        # below kills whichever driver ISN'T `target` with ZERO
        # ownership check (picking SIM while someone else's REPLAY is
        # running used to silently stop it). Gate on exactly that
        # opposite-driver session BEFORE stopping anything — picking
        # SIM while someone else's SIM is already running destroys
        # nothing (`exclude="sim"` protects it) and must never 409.
        await _ensure_opposite_driver_release_allowed(target, user, role, data.force)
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
    async def get_mode(self, request: "Request | None" = None) -> ExecutionModeResponse:
        from backend.shared.helpers.utils import is_prod_branch, resolved_deploy_branch
        from backend.shared.helpers.settings import get_bool

        branch  = resolved_deploy_branch() or "dev"
        is_prod = is_prod_branch()
        mode    = _get_current_mode(is_prod)
        allowed = _PROD_MODES if is_prod else _DEV_MODES
        # Cached read — see `_get_current_mode`'s own comment on why the
        # navbar display intentionally doesn't pay for `get_bool_fresh()`.
        halt    = get_bool("execution.halt_live_trading", False) if is_prod else False

        # Iteration 3 — the SAME role check `set_mode()` enforces (see
        # `_can_toggle_live_lock()`), so the frontend has one source of
        # truth to gate its interactive HALT/LIVE controls on.
        _, role = _sm_resolve_identity(request)
        can_toggle_live_lock = _can_toggle_live_lock(role)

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
            can_toggle_live_lock=can_toggle_live_lock,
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
        sim    → validates reachability only; never starts a driver (dev only)
        replay → validates reachability only; never starts a driver
                 (dev only — prod refuses replay in code)

        `set_mode()` never starts a sim or replay driver. For sim/replay
        the caller starts the driver separately via /api/simulator/start
        or /api/replay/start, which own the session acquire. The POST here
        only validates the mode is reachable, applies the target's own
        release/stop side effects, and returns the resulting state.

        Sprint 15 (D3 follow-on) — `paper`/`shadow` now acquire the SAME
        system-wide `execution.active_session` lock Sprint 14 built for
        sim/replay, via `acquire_mode_session()` (the per-target branch
        logic itself lives in `_sm_apply_target()` below, factored out
        to keep this handler's own cyclomatic complexity under the
        project's D-grade gate). Raises HTTP 409 when another non-live
        session (sim, replay, paper OR shadow) is already held by
        someone else, unless the caller passes `force=true` AND resolves
        to a role in `_FORCE_ROLES` (`admin`/`designated` — widened
        audit-1/F3/P2-2 to match everything `admin_guard` itself admits
        on this module's own routes) — same semantics as `/api/
        simulator/start` / `/api/replay/start`.

        Audit-1/F3/P2-3 — `idle` and `sim`/`replay` are gated by the
        SAME conflict-then-force shape, via `ensure_session_release_
        allowed()` / `_ensure_opposite_driver_release_allowed()`
        respectively, for the ownership that branch's own release side
        effect would otherwise bypass. `live`/`halt` are deliberately
        LEFT UNGATED BY SESSION OWNERSHIP: both are prod-only targets
        (absent from `_DEV_MODES`), sessions are dev-only by design
        (sim/replay refuse on prod in code — see `ReplayDriver.start()`'s
        own `is_prod_branch()` check, mirroring `SimDriver.
        assert_enabled()` — so prod can never actually have one to
        protect), and HALT in particular — the emergency kill switch —
        must never be blockable by a 409. They are, however,
        ROLE-GATED to `designated` only (iteration 3 — see
        `_sm_require_live_lock_role()` / `_can_toggle_live_lock()`):
        locking or unlocking live trading is a stricter action than the
        `admin_guard` this whole controller already enforces, and an
        `admin`-role caller now gets a 403 attempting either target.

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

        # Iteration 3 — designated-only LOCK/UNLOCK. Raised BEFORE the
        # try: block below, so a refused caller never reaches any
        # session-acquire or settings-write side effect (and never
        # passes through the release-on-failure `except Exception`
        # clause, since it never acquired anything in the first place).
        # See `_can_toggle_live_lock()` for the single shared role check.
        _sm_require_live_lock_role(target, role)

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
                can_toggle_live_lock=_can_toggle_live_lock(role),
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
                        f"{e.started_at}; stop it or pass force=true "
                        f"(admin/designated)"),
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

    @get("/sessions")
    async def list_sessions(self, limit: int = 50) -> ModeSessionListResponse:
        """Sprint 22a — paginated, newest-first history of every non-live
        (paper/shadow/sim/replay) mode session, past and current.

        `limit` is clamped to [1, 200] — this table grows unboundedly
        (one row per acquire), so an unbounded list would get slower
        every day the system runs.
        """
        # `limit or 50` would silently clamp an explicit `limit=0` up to
        # 50 (since `0` is falsy) — resolve `None` to the 50 default
        # first, then clamp the REAL value (including a real 0) to [1, 200].
        limit = 50 if limit is None else int(limit)
        limit = max(1, min(limit, 200))
        rows = await _list_sessions_rows(limit)
        order_counts, event_counts = await _list_sessions_counts(
            [r.id for r in rows]
        )
        return ModeSessionListResponse(sessions=[
            ModeSessionInfo(
                id=r.id, mode=r.mode, owner=r.owner,
                started_at=r.started_at.isoformat() if r.started_at else "",
                ended_at=r.ended_at.isoformat() if r.ended_at else None,
                end_reason=r.end_reason,
                order_count=order_counts.get(r.id, 0),
                event_count=event_counts.get(r.id, 0),
                has_start_params=bool(r.start_params),
                summary=r.summary,
            )
            for r in rows
        ])

    @post("/sessions/{session_id:int}/replay")
    async def replay_session(
        self, session_id: int, data: SessionReplayRequest,
        request: "Request | None" = None,
    ) -> dict:
        """Sprint 22b — re-run a past sim/replay session from its own
        stored `start_params`, under the CURRENT caller's own identity.

        This is a FRESH acquire (like any other `/start`), never a
        resurrection of the old session's ownership — a currently-active
        session genuinely blocks a replay attempt the same way it'd
        block a brand-new start (409, unless `force=true` + admin). This
        is a DIFFERENT feature from `SessionOwnershipBanner.svelte`'s own
        Restart action (Sprint 15), which restarts the CURRENTLY active
        session from its own live state — never a past, closed one.

        404 — no `ModeSession` row with this id.
        400 — `mode` is paper/shadow (nothing stored to replay — see
              `ModeSession.start_params`'s own docstring for why) or
              `start_params` is `None` (a pre-Sprint-22b row, or one
              whose acquire-time params failed the JSON-safety check).
        409 — `ModeSessionConflict` from the fresh acquire this makes.
        400 — `TypeError`/`RuntimeError` (incl. `SimGuardError`, a
              `RuntimeError` subclass)/`ValueError` from the underlying
              `start()` call, same mapping `/api/simulator/start` and
              `/api/simulator/iterations/{slug}/replay` already use. A
              `TypeError` specifically covers a stored params shape that
              no longer matches the CURRENT driver signature (e.g. a
              future kwarg rename) — never a 500 for that case.
        """
        row = await _rs_fetch_row(session_id)
        if row is None:
            raise HTTPException(status_code=404, detail=f"Session #{session_id} not found")
        if row.mode not in ("sim", "replay"):
            raise HTTPException(
                status_code=400,
                detail=(
                    f"Session #{session_id} is mode={row.mode!r} — only sim/replay "
                    "sessions can be replayed; paper/shadow have no stored "
                    "scenario or date range to re-run."
                ),
            )
        if not row.start_params:
            raise HTTPException(
                status_code=400,
                detail=(
                    f"Session #{session_id} has no stored start params — it predates "
                    "replay-from-session, or its params failed to serialize at "
                    "acquire time. Nothing to replay."
                ),
            )
        user, role = _sm_resolve_identity(request)
        try:
            if row.mode == "sim":
                return await _rs_start_sim(row.start_params, data.force, user, role)
            return await _rs_start_replay(row.start_params, data.force, user, role)
        except ModeSessionConflict as e:
            raise HTTPException(
                status_code=409,
                detail=(f"{e.mode} session owned by {e.owner} since "
                        f"{e.started_at}; stop it or pass force=true "
                        f"(admin/designated)"),
            )
        except TypeError as e:
            raise HTTPException(
                status_code=400,
                detail=f"Stored start params incompatible with current driver signature: {e}",
            )
        except (RuntimeError, ValueError) as e:
            raise HTTPException(status_code=400, detail=str(e))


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
