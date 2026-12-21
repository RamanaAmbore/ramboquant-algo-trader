"""Admin global-switches diff/validation helpers.

Extracted verbatim from the routes facade (no behaviour change); the facade re-exports every name.
"""
from litestar.exceptions import HTTPException
from backend.api.routes.admin_schemas import GlobalSwitchesRequest, GlobalSwitchesResponse


def _gs_collect_bool_hold_changes(
    data: "GlobalSwitchesRequest", get_bool,
) -> list[tuple[str, str, str, str]]:
    """Inverted-bool hold-switch changes (expiry-close).
    Operator-facing-`*_hold_enabled` ⇒ storage-`*_released` inversion —
    get this backwards and the gate silently flips meaning. Kept as a
    loop (rather than one hand-written block) in case a future hold
    category needs the identical inversion — `template_exit_hold_enabled`
    was the sibling that used to populate this loop's second entry,
    removed (Bracket/Template-GTT removal, T3.6, 2026-11) along with
    `order_hold_gate.TEMPLATE_EXIT_RELEASED_KEY`.
    """
    from backend.api.algo.order_hold_gate import EXPIRY_CLOSE_RELEASED_KEY

    out: list[tuple[str, str, str, str]] = []
    for field_val, key in (
        (data.expiry_close_hold_enabled, EXPIRY_CLOSE_RELEASED_KEY),
    ):
        if field_val is None:
            continue
        # INVERSION: operator-facing hold_enabled=True ⇒ storage
        # released=False (held by default).
        new_released = not bool(field_val)
        new_val = "true" if new_released else "false"
        old_val = "true" if get_bool(key, False) else "false"
        if new_val != old_val:
            out.append((key, old_val, new_val, "bool"))
    return out


def _gs_collect_hold_changes(
    data: "GlobalSwitchesRequest",
) -> list[tuple[str, str, str, str]]:
    """Expiry-close hold-gate changes for PATCH /api/admin/global-switches.
    Factored out of update_global_switches to keep that handler's
    cyclomatic complexity under the push-gate D threshold.

    Per-exchange lead-minutes handling (`expiry_close_lead_minutes_mcx`/
    `_nfo`) removed (2026-11-24, audit finding #17) — their one reader,
    `order_hold_gate.py:cutoff_for()`, had zero live callers and was
    removed in the same commit. This function now only collects the
    hold switch itself.

    Local import of get_bool (not module-level) matches the existing
    pattern in update_global_switches — tests patch
    `backend.shared.helpers.settings.get_bool`, which only takes effect
    on a fresh `from ... import` at call time.
    """
    from backend.shared.helpers.settings import get_bool

    return _gs_collect_bool_hold_changes(data, get_bool)


def _gs_reject_wrong_branch_fields(data: "GlobalSwitchesRequest", is_prod: bool) -> None:
    """Sprint 6 (D1, OD-4) — refuse `paper_trading_mode` on prod and
    `halt_live_trading` on dev, BEFORE any write. Factored out of
    `update_global_switches` to keep that handler's cyclomatic
    complexity under the push-gate D threshold (same pattern as
    `_gs_collect_hold_changes`)."""
    if data.paper_trading_mode is not None and is_prod:
        raise HTTPException(
            status_code=400,
            detail=(
                "execution.paper_trading_mode is dev-only — prod has "
                "no paper destination (Sprint 6). Use "
                "halt_live_trading on prod."
            ),
        )
    if data.halt_live_trading is not None and not is_prod:
        raise HTTPException(
            status_code=400,
            detail=(
                "execution.halt_live_trading is prod-only — dev's "
                "_resolve_mode() never reads it. Use "
                "paper_trading_mode on dev."
            ),
        )


def _gs_collect_paper_trading_mode_change(
    data: "GlobalSwitchesRequest", get_bool,
) -> list[tuple[str, str, str, str]]:
    """`execution.paper_trading_mode` change (+ its shadow_mode clear
    side effect) for PATCH /api/admin/global-switches. Factored out of
    `update_global_switches` for the same CC-gate reason as
    `_gs_collect_hold_changes`."""
    out: list[tuple[str, str, str, str]] = []
    if data.paper_trading_mode is None:
        return out
    new_bool = bool(data.paper_trading_mode)
    new_val = "true" if new_bool else "false"
    old_val = "true" if get_bool("execution.paper_trading_mode", False) else "false"
    if new_val != old_val:
        out.append(("execution.paper_trading_mode", old_val, new_val, "bool"))
    if new_bool and get_bool("execution.shadow_mode", False):
        out.append(("execution.shadow_mode", "true", "false", "bool"))
    return out


def _gs_snapshot() -> "GlobalSwitchesResponse":
    """Current effective values for all three global switches. Single
    source for both GET and the PATCH response so the two paths can't
    drift apart."""
    from backend.shared.helpers.settings import get_bool, get_string
    from backend.api.algo.order_hold_gate import EXPIRY_CLOSE_RELEASED_KEY
    return GlobalSwitchesResponse(
        paper_trading_mode=get_bool("execution.paper_trading_mode", False),
        default_agent_trade_mode=get_string("execution.default_agent_trade_mode", "paper"),
        # INVERSION: see _gs_collect_bool_hold_changes's docstring.
        expiry_close_hold_enabled=not get_bool(EXPIRY_CLOSE_RELEASED_KEY, False),
        halt_live_trading=get_bool("execution.halt_live_trading", False),
    )
