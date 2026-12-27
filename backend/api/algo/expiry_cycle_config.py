"""Close-cycle parameters of the expiry close agent (#127).

The timing of the two close cycles lives in the agent's own action calls:

    expiry_close_cycle(exchange=ALL, cycle=1, start=70, alert=true, alert_lead=5,
                       autorelease=false, hold_min=30, chase_min=6.7, tier=med)
    expiry_close_cycle(exchange=ALL, cycle=2, start=25, alert=true, alert_lead=5,
                       autorelease=false, hold_min=10, chase_min=1.7, tier=high)

Every number is minutes; `start` is minutes before the RESOLVED close.
`exchange` is ALL, MCX or NFO; a call naming an exchange wins over an ALL
call, then the agent with the lowest id wins, so each exchange has exactly
one owner and one set of numbers.

  start       the cycle stages this many minutes before the close
  alert       send the cycle's alert `alert_lead` minutes before `start`
  autorelease every close is staged HELD. true: it is released by itself
              after `hold_min` minutes (the release re-checks the live
              position and the price). false (the default): it has no
              deadline and waits for the operator to release or cancel it.
  hold_min    the review window of an auto-released hold, minutes (also the
              planning figure of the schedule check)
  tier        chase tier (low | med | high): interval and aggression
  chase_min   the chase length the operator expects. It is CHECKED against
              the tier (within one chase interval), not a second control.

Parsed, validated and kept per exchange here (`agent_cycle`). No agent for
an exchange: the old `expiry.*` settings are read (one release). An invalid
spec is never used: the defaults below plus a critical alert.
"""

from __future__ import annotations

from contextvars import ContextVar
from dataclasses import dataclass

from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger(__name__)

ACTION = "expiry_close_cycle"
EXCHANGES = ("MCX", "NFO")
TIERS = ("low", "med", "high")
SWEEP_MIN = 1.0
DEFAULTS: dict[int, dict] = {
    1: {"start": 70.0, "alert": True, "alert_lead": 5.0, "autorelease": False, "hold_min": 30.0,
        "chase_min": 6.7, "tier": "med"},
    2: {"start": 25.0, "alert": True, "alert_lead": 5.0, "autorelease": False, "hold_min": 10.0,
        "chase_min": 1.7, "tier": "high"},
}
BOUNDS = {"start": (2.0, 240.0), "alert_lead": (0.0, 60.0), "hold_min": (0.0, 60.0),
          "chase_min": (0.1, 60.0)}
# old setting key -> (cycle, value of that cycle's parameters)
SETTING_VIEW = {
    "expiry.auto_close_before_close_min": (1, lambda c: c.start),
    "expiry.preclose_alert_before_close_min": (1, lambda c: c.start + c.alert_lead),
    "expiry.cycle2_place_before_close_min": (2, lambda c: c.start),
    "expiry.cycle2_hold_minutes": (2, lambda c: c.hold_minutes),
}


@dataclass(frozen=True)
class Cycle:
    start: float
    alert: bool
    alert_lead: float
    autorelease: bool
    hold_min: float
    chase_min: float
    tier: str

    @property
    def hold_minutes(self) -> float:
        return self.hold_min


@dataclass(frozen=True)
class CycleConfig:
    cycles: dict
    agent_id: int | None = None
    agent_slug: str | None = None
    valid: bool = True


def default_cycles() -> dict[int, Cycle]:
    return {n: Cycle(**DEFAULTS[n]) for n in (1, 2)}


def _bool(value, name: str, errors: list[str], default: bool = True) -> bool:
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if text in ("true", "1", "yes", "on"):
        return True
    if text in ("false", "0", "no", "off"):
        return False
    errors.append(f"{name} must be true or false, not {value!r}")
    return default


def _number(value, name: str, errors: list[str]) -> float:
    lo, hi = BOUNDS[name]
    try:
        num = float(value)
        if isinstance(value, bool) or num != num:
            raise ValueError
    except (TypeError, ValueError):
        errors.append(f"{name} must be a number of minutes, not {value!r}")
        return lo
    if not lo <= num <= hi:
        errors.append(f"{name}={num:g} is outside {lo:g}..{hi:g} minutes")
    return num


def _parse_call(params: dict, errors: list[str]) -> tuple[str, int, Cycle] | None:
    params = params or {}
    exchange = str(params.get("exchange") or "ALL").strip().upper()
    if exchange == "NSE":
        exchange = "NFO"
    if exchange not in EXCHANGES + ("ALL",):
        errors.append(f"exchange must be ALL, MCX or NFO, not {params.get('exchange')!r}")
    try:
        cycle = int(float(params.get("cycle")))
    except (TypeError, ValueError):
        cycle = 0
    if cycle not in (1, 2):
        errors.append(f"cycle must be 1 or 2, not {params.get('cycle')!r}")
        return None
    merged = {**DEFAULTS[cycle], **{k: v for k, v in params.items() if k in DEFAULTS[cycle]}}
    tier = str(merged["tier"]).strip().lower()
    if tier not in TIERS:
        errors.append(f"cycle {cycle}: tier must be low, med or high, not {merged['tier']!r}")
        tier = DEFAULTS[cycle]["tier"]
    pre = len(errors)
    made = Cycle(start=_number(merged["start"], "start", errors),
                 alert=_bool(merged["alert"], "alert", errors),
                 alert_lead=_number(merged["alert_lead"], "alert_lead", errors),
                 autorelease=_bool(merged["autorelease"], "autorelease", errors, default=False),
                 hold_min=_number(merged["hold_min"], "hold_min", errors),
                 chase_min=_number(merged["chase_min"], "chase_min", errors), tier=tier)
    errors[pre:] = [f"cycle {cycle}: {e}" for e in errors[pre:]]
    return exchange, cycle, made


def _tier_chase(tier: str) -> tuple[float, float]:
    """(worst-case chase minutes, one interval in minutes) of `tier`."""
    from backend.api.algo.chase_tiers import tier_numbers
    n = tier_numbers(tier)
    interval = float(n["interval_seconds"]) / 60.0
    return interval * float(n["max_attempts"]), interval


def _schedule_problems(exchange: str, cycles: dict[int, Cycle]) -> list[str]:
    out = []
    c1, c2 = cycles[1], cycles[2]
    if c2.start >= c1.start:
        out.append(f"{exchange}: cycle 2 start (T-{c2.start:g}) must be later than cycle 1 "
                   f"start (T-{c1.start:g})")
    chase = {}
    for n, c in cycles.items():
        chase[n], interval = _tier_chase(c.tier)
        if abs(c.chase_min - chase[n]) > interval + 0.05:
            out.append(f"{exchange}: cycle {n} chase_min={c.chase_min:g} does not match the "
                       f"{c.tier} tier ({chase[n]:.1f} min); use a tier that fits or "
                       f"chase_min={chase[n]:.1f}")
    end1 = c1.start - c1.hold_minutes - SWEEP_MIN - chase[1]
    if end1 < c2.start:
        out.append(f"{exchange}: cycle 1 (start T-{c1.start:g}, hold {c1.hold_minutes:g}, "
                   f"{c1.tier} chase) ends at T-{end1:.0f}, after cycle 2 starts at T-{c2.start:g}")
    if c2.start - c2.hold_minutes - SWEEP_MIN - chase[2] <= 0:
        out.append(f"{exchange}: cycle 2 (start T-{c2.start:g}, hold {c2.hold_minutes:g}, "
                   f"{c2.tier} chase) does not end before the close")
    return out


def parse_actions(actions) -> tuple[dict[str, dict[int, Cycle]], list[str]]:
    """({exchange: {cycle: Cycle}}, problems) of one agent's action list.
    An empty mapping means the agent has no `expiry_close_cycle` call."""
    errors: list[str] = []
    explicit: dict[tuple[str, int], Cycle] = {}
    wide: dict[int, Cycle] = {}
    for entry in actions or []:
        if not isinstance(entry, dict) or entry.get("type") != ACTION:
            continue
        parsed = _parse_call(entry.get("params") or {}, errors)
        if parsed is None:
            continue
        exchange, cycle, made = parsed
        target, key = (wide, cycle) if exchange == "ALL" else (explicit, (exchange, cycle))
        if key in target:
            errors.append(f"{exchange}: cycle {cycle} is given twice")
        target[key] = made
    out: dict[str, dict[int, Cycle]] = {}
    for exchange in EXCHANGES:
        cycles = {n: explicit.get((exchange, n)) or wide.get(n) for n in (1, 2)}
        if not any(cycles.values()):
            continue
        missing = [n for n in (1, 2) if cycles[n] is None]
        if missing:
            errors.append(f"{exchange}: cycle {missing[0]} is missing (both cycles are required)")
            continue
        out[exchange] = cycles
        try:
            errors.extend(_schedule_problems(exchange, cycles))
        except Exception as e:
            errors.append(f"{exchange}: schedule check failed ({e})")
    return out, errors


def has_cycle_action(actions) -> bool:
    return any(isinstance(a, dict) and a.get("type") == ACTION for a in actions or [])


def validate_actions(actions) -> list[str]:
    """Problems of an agent's cycle calls (empty = fine or no such call)."""
    return parse_actions(actions)[1] if has_cycle_action(actions) else []


# ---- registry read by the cycle code ----
_CONFIGS: dict[str, CycleConfig] = {}
_SCOPE: ContextVar[str | None] = ContextVar("expiry_cycle_exchange", default=None)


def set_configs(configs: dict[str, CycleConfig]) -> None:
    _CONFIGS.clear()
    _CONFIGS.update(configs)


def each_exchange(exchanges):
    """Iterate `exchanges`; inside each step the cycle readers use that
    exchange's parameters."""
    token = _SCOPE.set(None)
    try:
        for exchange in exchanges:
            _SCOPE.set((exchange or "").upper() or None)
            yield exchange
    finally:
        try:
            _SCOPE.reset(token)
        except ValueError:
            _SCOPE.set(None)


def config_for(exchange: str | None = None) -> CycleConfig | None:
    exchange = (exchange or _SCOPE.get() or "").upper()
    if exchange:
        return _CONFIGS.get(exchange)
    for name in EXCHANGES:                 # no scope: the first registered exchange
        if name in _CONFIGS:
            return _CONFIGS[name]
    return None


def agent_cycle(cycle: int, exchange: str | None = None) -> Cycle | None:
    """The agent's parameters of `cycle`, None when no agent is registered
    for the exchange (the caller then reads the old setting)."""
    cfg = config_for(exchange)
    return cfg.cycles.get(cycle) if cfg else None


def agent_setting(key: str) -> float | None:
    """Value of an old cycle-timing setting as the agent now defines it."""
    view = SETTING_VIEW.get(key)
    cycle = agent_cycle(view[0]) if view else None
    return None if cycle is None else float(view[1](cycle))


def _claims(agent) -> tuple[dict[str, tuple[int, dict]], list[str]]:
    """({exchange: (0 named | 1 via ALL, cycles)}, problems) of one agent.
    With problems the agent keeps its exchanges on the default cycles."""
    parsed, errors = parse_actions(agent.actions)
    named = {str((a.get("params") or {}).get("exchange") or "ALL").upper()
             for a in agent.actions if isinstance(a, dict) and a.get("type") == ACTION}
    covered = set(parsed)
    if errors:
        covered |= {e for e in EXCHANGES if e in named or "ALL" in named}
    return {x: (0 if x in named else 1, default_cycles() if errors else parsed[x])
            for x in sorted(covered)}, errors


def _is_cycle_agent(agent) -> bool:
    return (getattr(agent, "status", "") or "").lower() != "inactive" and \
        has_cycle_action(agent.actions)


def from_agents(agents) -> tuple[dict[str, CycleConfig], dict[str, list[str]]]:
    """({exchange: config}, {agent slug: problems}) from active agents.
    An agent with problems keeps its exchanges but runs on the defaults."""
    owners: dict[str, tuple[tuple, CycleConfig]] = {}
    problems: dict[str, list[str]] = {}
    for agent in sorted(filter(_is_cycle_agent, agents or []), key=lambda a: a.id or 0):
        claims, errors = _claims(agent)
        if errors:
            problems[agent.slug] = errors
        for exchange, (named_rank, cycles) in claims.items():
            rank = (named_rank, agent.id or 0)
            if exchange not in owners or rank < owners[exchange][0]:
                owners[exchange] = (rank, CycleConfig(cycles=cycles, agent_id=agent.id,
                                                      agent_slug=agent.slug, valid=not errors))
    return {x: cfg for x, (_rank, cfg) in owners.items()}, problems
