"""Market cycle declaration API: trigger builders, Cycle / Bucket / Activity and
`finalize()` (docs/features/market-cycle-framework.md A). Phase 1 only: nothing here
runs anything. Every trigger / window is `f(cycle_date) -> aware IST datetime`."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, time as dtime, timedelta
from typing import Any, Awaitable, Callable, Optional

from backend.shared.helpers.date_time_utils import INDIAN_TIMEZONE

EVERY_DAY, MARKET_OPEN_DAYS, MARKET_CLOSED_DAYS = "every_day", "market_open_days", "market_closed_days"
DAY_RULES = (EVERY_DAY, MARKET_OPEN_DAYS, MARKET_CLOSED_DAYS)
DEFAULT_TIMEOUT_S = 300
DEFAULT_RETRY_S = 300
MAX_INTERRUPTIONS = 3                 # a crash loop stops here
DAY_STARTS_AT = timedelta(hours=5, minutes=30)   # a market day is 05:30 to 05:30


def current_cycle_date(now: datetime) -> date:
    return (now.astimezone(INDIAN_TIMEZONE) - DAY_STARTS_AT).date()

Resolver = Callable[[date], datetime]


# -- trigger builders ----------------------------------------------------------
def at(fn: Callable[[], dtime]) -> Resolver:
    """Time of day from a callable (never a literal), taken on the cycle date."""
    if not callable(fn):
        raise TypeError("at() takes a callable returning a time, never a time literal")
    return lambda d: datetime.combine(d, fn(), tzinfo=INDIAN_TIMEZONE)


def next_day(resolver: Resolver) -> Resolver:
    return lambda d: resolver(d + timedelta(days=1))


def end_of_day(days: int = 0) -> Resolver:
    """Midnight ending `cycle_date + days`."""
    return lambda d: datetime.combine(d + timedelta(days=days + 1), dtime.min, tzinfo=INDIAN_TIMEZONE)


def offset(resolver: Resolver, minutes_fn: Callable[[], float]) -> Resolver:
    return lambda d: resolver(d) + timedelta(minutes=minutes_fn())


def _gate_time(gate: str, attr: str, d: date) -> datetime:
    from backend.api.helpers import exchange_clock as ec
    if attr == "snapshot_time":
        for row in ec._effective_gate_rows_for_date(gate, d):
            if row.open_time is not None and (snap := ec._anchor_snapshot_datetime(d, row)):
                return snap
    else:
        for row in ec._effective_gate_rows_for_date(gate, d):
            if getattr(row, attr) is not None:
                return datetime.combine(d, getattr(row, attr), tzinfo=INDIAN_TIMEZONE)
    raise LookupError(f"no {attr} for gate {gate} on {d}")


def gate_open(gate: str) -> Resolver:
    return lambda d: _gate_time(gate, "open_time", d)


def gate_close(gate: str) -> Resolver:
    return lambda d: _gate_time(gate, "close_time", d)


def gate_snapshot(gate: str) -> Resolver:
    return lambda d: _gate_time(gate, "snapshot_time", d)


# -- run contract --------------------------------------------------------------
@dataclass(frozen=True)
class NotApplicableNow:
    """Returned from `run`: neither done nor failed, no attempt consumed, no alert."""
    reason: str = "not applicable right now"


class FinalFailure(Exception):
    """Raised by a body whose side effect already happened: no further attempt."""


@dataclass(frozen=True)
class Retry:
    interval_s: int = DEFAULT_RETRY_S     # from the END of the previous attempt
    max_attempts: int = 1


@dataclass
class Ctx:
    cycle_date: date
    now: datetime
    trigger_at: Optional[datetime] = None
    attempt: int = 0
    boot: bool = False                    # first pass after process start
    first_run: bool = False               # this activity never started in the cycle
    resumed: bool = False                 # this attempt was granted by a restart


@dataclass(frozen=True)
class Activity:
    key: str
    bucket: str
    run: Callable[[Ctx], Awaitable[Any]]
    needs: tuple = ()                     # parents that must be done (or skipped)
    after: tuple = ()                     # parents that must be settled
    done: Optional[Callable[[date], Awaitable[bool]]] = None
    prod_only: bool = False
    timeout_s: int = DEFAULT_TIMEOUT_S
    retry: Retry = field(default_factory=Retry)
    starts_at: Optional[Resolver] = None
    window: Optional[Resolver] = None
    late_ok: bool = False                 # may START after the window when it never ran
    late_until: Optional[Resolver] = None  # hard cap of a late start (default cycle_date + 2 d)
    unknown_blocks: bool = True
    on_interrupt: str = "retry"
    gate: Optional[Callable[[Ctx], Awaitable[bool]]] = None
    resource: Optional[str] = None
    idle_gate: bool = False
    retry_on_boot: bool = False           # one new attempt per process boot; never for sends


@dataclass(eq=False)
class Bucket:
    key: str
    trigger: Resolver
    window: Resolver
    day_rule: str = EVERY_DAY
    exchanges: tuple = ("NSE",)
    match: str = "any"
    cycle: "Cycle | None" = None

    def activity(self, key: str, **kw: Any):
        def deco(run):
            for name in ("needs", "after"):
                if name in kw:
                    kw[name] = tuple(kw[name])
            self.cycle.register(Activity(key=key, bucket=self.key, run=run, **kw))
            return run
        return deco


class Cycle:
    """One registry: buckets in declaration order, activities in registration order."""

    def __init__(self, name: str = "market") -> None:
        self.name = name
        self.buckets: dict = {}
        self.activities: dict = {}

    def bucket(self, key: str, *, trigger: Resolver, window: Resolver, day_rule: str = EVERY_DAY,
               exchanges: tuple = ("NSE",), match: str = "any") -> Bucket:
        if key in self.buckets:
            raise ValueError(f"bucket {key!r} already declared")
        if day_rule not in DAY_RULES or match not in ("any", "all"):
            raise ValueError(f"bucket {key!r}: bad day_rule/match")
        if not callable(trigger) or not callable(window):
            raise TypeError(f"bucket {key!r}: trigger and window are callables")
        b = self.buckets[key] = Bucket(key, trigger, window, day_rule, tuple(exchanges), match, self)
        return b

    def register(self, act: Activity) -> Activity:
        if act.key in self.activities:
            raise ValueError(f"activity {act.key!r} already registered")
        if act.on_interrupt not in ("retry", "fail"):
            raise ValueError(f"activity {act.key!r}: on_interrupt is retry or fail")
        self.activities[act.key] = act
        return act

    def ordered(self) -> list:
        """Buckets in declaration order; inside, topological on needs + after."""
        out: list = []
        seen: set = set()

        def visit(key: str, bucket: str) -> None:
            a = self.activities.get(key)
            if a is None or key in seen or a.bucket != bucket:
                return
            seen.add(key)
            for dep in a.needs + a.after:
                visit(dep, bucket)
            out.append(a)

        for b in self.buckets:
            for key in list(self.activities):
                visit(key, b)
        return out

    def dependants(self, key: str) -> list:
        """Everything a failed `key` holds back through `needs`."""
        held: set = {key}
        grew = True
        while grew:
            grew = False
            for a in self.activities.values():
                if a.key not in held and held.intersection(a.needs):
                    held.add(a.key)
                    grew = True
        held.discard(key)
        return sorted(held)

    def finalize(self, probe: date = date(2027, 1, 4)) -> None:
        """Raise on any registry violation (A.3). Called at import of the runtime."""
        order = list(self.buckets)
        for b in self.buckets.values():
            try:
                t, w = b.trigger(probe), b.window(probe)
            except LookupError:
                continue                  # gate schedule not loaded yet
            if not t < w:
                raise ValueError(f"bucket {b.key}: trigger is not before window")
        for a in self.activities.values():
            if a.bucket not in self.buckets:
                raise ValueError(f"activity {a.key}: unknown bucket {a.bucket}")
            if a.retry.max_attempts < 1 or a.timeout_s <= 0:
                raise ValueError(f"activity {a.key}: bad retry/timeout")
            win = (a.window or self.buckets[a.bucket].window)
            try:
                if win(probe) > end_of_day(1)(probe):
                    raise ValueError(f"activity {a.key}: window later than cycle_date + 2 days")
            except LookupError:
                pass
            self._check_parents(a, order)
        self._check_loops()

    def _check_parents(self, a: Activity, order: list) -> None:
        child = self.buckets[a.bucket]
        for name in a.needs + a.after:
            parent = self.activities.get(name)
            if parent is None:
                raise ValueError(f"activity {a.key}: unknown parent {name!r}")
            pb = self.buckets[parent.bucket]
            if order.index(pb.key) > order.index(child.key):
                raise ValueError(f"activity {a.key}: parent {name} is in a later bucket")
            if (name in a.needs and pb.day_rule != EVERY_DAY
                    and (pb.day_rule, pb.exchanges) != (child.day_rule, child.exchanges)):
                raise ValueError(f"activity {a.key}: day rule incompatible with parent {name}")

    def _check_loops(self) -> None:
        state: dict = {}

        def visit(key: str) -> None:
            if state.get(key) == 1:
                raise ValueError(f"dependency cycle through {key!r}")
            if state.get(key):
                return
            state[key] = 1
            a = self.activities[key]
            for dep in a.needs + a.after:
                visit(dep)
            state[key] = 2

        for key in self.activities:
            visit(key)

