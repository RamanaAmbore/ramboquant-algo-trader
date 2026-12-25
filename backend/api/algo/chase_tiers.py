"""Chase aggressiveness tiers (low/med/high) — the one shared table of
(interval_seconds, aggression_step, max_attempts) per tier.

SSOT for two independent callers:
  - `backend/api/routes/orders_helpers.py:_live_chase_config()` — builds
    a real `ChaseConfig` for a fresh/resumed chase.
  - `backend/api/algo/order_hold.py:_floor_minutes_for_tier()` — computes
    the worst-case chase duration (minutes) for the generic hold
    auto-release deadline resolver.

Deliberately zero imports (not even stdlib beyond `__future__`) and zero
I/O — `order_hold.py`'s own docstring requires "no database, no broker
calls", and this module must be importable from there with no risk of
ever starting a cycle. `orders_helpers.py` pulls in `litestar`/`msgspec`/
`backend.api.schemas` at module level; routing *that* module's own table
through here, rather than the reverse, is what keeps `order_hold.py`
import-safe.
"""

from __future__ import annotations

# Industry analogue: IBKR Adaptive Algo Patient / Normal / Urgent.
#   low   — patient: long interval, small aggression step, more attempts.
#   med   — balanced.
#   high  — urgent: short interval, big aggression step, fewer attempts.
CHASE_TIERS: dict[str, dict[str, float | int]] = {
    "low":  {"interval_seconds": 30, "aggression_step": 0.05, "max_attempts": 30},
    "med":  {"interval_seconds": 20, "aggression_step": 0.10, "max_attempts": 20},
    "high": {"interval_seconds": 10, "aggression_step": 0.25, "max_attempts": 10},
}


def _settings_base() -> "dict[str, float | int]":
    """The 'med' numbers as the operator set them in /admin/settings
    (`algo.chase_interval_seconds`, `algo.aggression_step`, `algo.max_attempts`),
    falling back to the table's own 'med' row when settings are unavailable.
    Lazy import: this module stays importable with no settings/DB machinery."""
    med = CHASE_TIERS["med"]
    try:
        from backend.shared.helpers.settings import get_float, get_int
        return {"interval_seconds": max(1, get_int("algo.chase_interval_seconds", int(med["interval_seconds"]))),
                "aggression_step": max(0.01, get_float("algo.aggression_step", float(med["aggression_step"]))),
                "max_attempts": max(1, get_int("algo.max_attempts", int(med["max_attempts"])))}
    except Exception:
        return dict(med)


def tier_numbers(level: str) -> "dict[str, float | int]":
    """(interval, step, attempts) for `level` ('low'|'med'|'high'): the settings
    base scaled by the tier's fixed ratio to 'med' (#43). With default settings
    this is exactly the CHASE_TIERS table (30/0.05/30, 20/0.10/20, 10/0.25/10);
    editing a setting in admin moves EVERY chase path (manual ticket, agent
    order, sweep, expiry close) together, so there is one authority."""
    base, row, med = _settings_base(), CHASE_TIERS[level], CHASE_TIERS["med"]
    return {"interval_seconds": max(1, round(base["interval_seconds"] * row["interval_seconds"] / med["interval_seconds"])),
            "aggression_step": round(float(base["aggression_step"]) * row["aggression_step"] / med["aggression_step"], 4),
            "max_attempts": max(1, round(base["max_attempts"] * row["max_attempts"] / med["max_attempts"]))}


def resolve_chase_tier(aggressiveness: "str | None") -> "tuple[str, dict[str, float | int]]":
    """Normalise a free-form aggressiveness string to ('low','med','high') and
    return `(level, numbers)` (settings-scaled, see `tier_numbers`).

    Unknown, missing, or unrecognised values fall back to 'low' - the exact
    fallback `_live_chase_config` used before this table was extracted, pinning
    the returned level to "low" too so a malformed value can't run at the low
    tuple while stamping a non-canonical `level` elsewhere. Callers whose
    *absent* value means something else (agent place_order: 'med') pass that
    default themselves; a MALFORMED value is 'low' for every caller.
    """
    a = (aggressiveness or "low").lower()
    level = a if a in CHASE_TIERS else "low"
    return level, tier_numbers(level)


def build_chase_config(aggressiveness: "str | None" = "med", stamp_level: bool = False, **overrides):
    """The one ChaseConfig builder for manual-ticket, agent, sweep and expiry
    chases: tier numbers from `resolve_chase_tier` plus
    `algo.chase_rejection_backoff_seconds`; `overrides` (exchange, product,
    variety, validity, intent...) are set on top. The ChaseConfig dataclass
    defaults are only a last-resort copy (pinned equal to the 'med' row by test)."""
    from backend.api.algo.chase import ChaseConfig
    level, t = resolve_chase_tier(aggressiveness)
    try:
        from backend.shared.helpers.settings import get_int
        backoff = get_int("algo.chase_rejection_backoff_seconds", 0)
    except Exception:
        backoff = 0
    cfg = ChaseConfig(interval_seconds=int(t["interval_seconds"]), aggression_step=float(t["aggression_step"]),
                      max_attempts=int(t["max_attempts"]), rejection_backoff_seconds=backoff, **overrides)
    if stamp_level:  # only the ticket path persists the L/M/H tag (hold resume); other callers keep level=None
        cfg.level = level
    return cfg
