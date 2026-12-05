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

import msgspec
from litestar import Controller, get, post
from litestar.exceptions import HTTPException

from backend.api.auth_guard import admin_guard
from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger(__name__)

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


class ExecutionModeRequest(msgspec.Struct):
    mode: str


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

        return ExecutionModeResponse(
            mode=mode,
            branch=branch,
            allowed_modes=allowed,
            halt_live_trading=halt,
        )

    @post("/mode")
    async def set_mode(self, data: ExecutionModeRequest) -> ExecutionModeResponse:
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
        """
        from backend.shared.helpers.utils import is_prod_branch, resolved_deploy_branch
        from backend.shared.helpers.settings import get_bool, reload_cache, set_bool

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

        # Apply flags based on target mode.
        updates: dict[str, str] = {}

        # Dev-only target — turn the engine OFF. KiteTicker (if running)
        # stops; background tasks short-circuit; no broker calls until
        # operator picks another mode. Prod can't reach this branch
        # (target validated against _PROD_MODES which excludes 'idle').
        if target == "idle":
            updates["execution.dev_active"] = "false"
            _stop_drivers()
            _stop_ticker_if_running()

        elif target == "paper":
            updates["execution.paper_trading_mode"] = "true"
            updates["execution.shadow_mode"]        = "false"
            # On dev, picking paper also flips the engine ON.
            if not is_prod:
                updates["execution.dev_active"] = "true"
            # Stop any running sim/replay.
            _stop_drivers()

        elif target == "shadow":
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
            _stop_drivers()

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
            await set_bool(
                "execution.halt_live_trading", False, category="execution",
                description="Set by /api/admin/execution/mode (navbar mode chip).",
            )
            updates = {}

        elif target == "halt":
            # Sprint 4 (D1) — prod kill switch. Stop any running
            # sim/replay driver FIRST (same ordering `reset_to_live_mode`
            # and the paper/shadow branches above already use) so an
            # active driver's own check in `_get_current_mode` (which
            # runs before the halt check) can never shadow the chip —
            # without this, picking HALT while a sim/replay driver is
            # still running on prod would leave the chip reading
            # SIM/REPLAY instead of HALT.
            _stop_drivers()
            updates["execution.halt_live_trading"] = "true"

        elif target in ("sim", "replay"):
            # The driver is started separately; we just validate and
            # return. Stop the opposite driver if it is running.
            # On dev, also flip the engine ON so SimDriver writes flow
            # through the same code paths the live engine uses.
            if not is_prod:
                updates["execution.dev_active"] = "true"
            _stop_drivers(exclude=target)

        if updates:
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

    _stop_drivers()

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


def _stop_drivers(exclude: str | None = None) -> None:
    """Best-effort stop for sim and replay drivers."""
    if exclude != "sim":
        try:
            from backend.api.algo.sim.driver import get_driver
            drv = get_driver()
            if drv.active:
                drv.stop()
        except Exception:
            pass

    if exclude != "replay":
        try:
            from backend.api.algo.replay.driver import get_replay_driver
            drv = get_replay_driver()
            if drv.active:
                drv.stop()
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
