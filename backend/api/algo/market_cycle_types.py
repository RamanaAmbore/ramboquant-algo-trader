"""Market cycle declaration: cycle > stage > task, the four task kinds and `finalize()`
(docs/features/market-cycle-framework.md). Nothing here runs anything. Every trigger and
window is `f(cycle_date) -> aware IST datetime`. A stage name is a fixed label, never
parsed: the run time comes from the stage's `at` and the calendar."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time as dtime, timedelta
from typing import Any, Awaitable, Callable, Optional

from backend.shared.helpers.date_time_utils import INDIAN_TIMEZONE

EVERY_DAY, NSE_OPEN, MCX_OPEN, EITHER_OPEN = "every_day", "nse_open", "mcx_open", "either_open"
CDS_OPEN = "cds_open"                 # currency: its own calendar and hours
EXCHANGES_OF = {EVERY_DAY: (), NSE_OPEN: ("NSE",), MCX_OPEN: ("MCX",), EITHER_OPEN: ("NSE", "MCX"),
                CDS_OPEN: ("CDS",)}
MAX_INTERRUPTIONS = 3                 # a crash loop stops here
DAY_STARTS_AT = timedelta(hours=5, minutes=30)   # a market day is 05:30 to 05:30

Resolver = Callable[[date], datetime]


def current_cycle_date(now: datetime) -> date:
    return (now.astimezone(INDIAN_TIMEZONE) - DAY_STARTS_AT).date()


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


# -- kinds ---------------------------------------------------------------------
@dataclass(frozen=True)
class Kind:
    """Every retry / boot / interrupt / late rule of a task comes from its kind."""
    name: str
    max_attempts: int
    interval_s: int            # from the END of the previous attempt
    timeout_s: Optional[float]   # None: no limit (the legacy loops had none)
    late: bool = False         # may start after its window, until the end of cycle_date
    boot: bool = False         # one new attempt per process start
    on_interrupt: str = "retry"


FILL = Kind("fill", 40, 1800, None, late=True, boot=True)         # run late, retry, again after restart
SEND = Kind("send", 3, 300, 300, on_interrupt="fail")  # at most once, never late
STRICT = Kind("strict", 3, 300, 300)                              # only in its window, else missed
SYNC = Kind("sync", 1, 300, 300, late=True)                       # limited attempts, by the day's end
KINDS = (FILL, SEND, STRICT, SYNC)


# -- run contract --------------------------------------------------------------
@dataclass(frozen=True)
class NotApplicableNow:
    """Returned from `run`: neither done nor failed, no attempt consumed, no alert."""
    reason: str = "not applicable right now"


class FinalFailure(Exception):
    """Raised by a body whose side effect already happened: no further attempt."""


@dataclass
class Ctx:
    cycle_date: date
    now: datetime
    trigger_at: Optional[datetime] = None
    attempt: int = 0
    boot: bool = False                    # first pass after process start
    first_run: bool = False               # this task never started in the cycle
    resumed: bool = False                 # this attempt was granted by a restart


@dataclass(frozen=True)
class Task:
    key: str
    stage: str
    run: Callable[[Ctx], Awaitable[Any]]
    days: str
    kind: Kind
    needs: tuple = ()                     # parents that must be done (or skipped)
    done: Optional[Callable[[date], Awaitable[bool]]] = None   # the evidence of the work
    # overrides, the only ones allowed
    at: Optional[Resolver] = None
    until: Optional[Resolver] = None
    after: tuple = ()                     # parents that must be settled
    gate: Optional[Callable[[Ctx], Awaitable[bool]]] = None
    prod_only: bool = False
    # is a failed / missed row already alerted elsewhere? f(row, rows, now): True = yes,
    # no engine alert; False = no, alert; None = not known yet, ask on the next pass
    covered: Optional[Callable[[Any, dict, datetime], Awaitable[Optional[bool]]]] = None


@dataclass(eq=False)
class Stage:
    key: str
    at: Resolver
    until: Resolver
    cycle: "Cycle | None" = None

    def task(self, key: str, *, days: str, kind: Kind, needs: tuple = (), after: tuple = (),
             **overrides: Any):
        def deco(run):
            self.cycle.register(Task(key, self.key, run, days, kind, tuple(needs),
                                     after=tuple(after), **overrides))
            return run
        return deco


class Cycle:
    """One registry: stages in declaration order, tasks in registration order."""

    def __init__(self, name: str = "market") -> None:
        self.name = name
        self.stages: dict = {}
        self.tasks: dict = {}

    def stage(self, key: str, *, at: Resolver, until: Resolver) -> Stage:
        if key in self.stages:
            raise ValueError(f"stage {key!r} already declared")
        if not callable(at) or not callable(until):
            raise TypeError(f"stage {key!r}: at and until are callables")
        s = self.stages[key] = Stage(key, at, until, self)
        return s

    def register(self, task: Task) -> Task:
        if task.key in self.tasks:
            raise ValueError(f"task {task.key!r} already registered")
        if task.days not in EXCHANGES_OF:
            raise ValueError(f"task {task.key!r}: days is one of {', '.join(EXCHANGES_OF)}")
        if not isinstance(task.kind, Kind):
            raise ValueError(f"task {task.key!r}: kind is a Kind")
        self.tasks[task.key] = task
        return task

    def ordered(self) -> list:
        """Stages in declaration order; inside, topological on needs + after."""
        out: list = []
        seen: set = set()

        def visit(key: str, stage: str) -> None:
            t = self.tasks.get(key)
            if t is None or key in seen or t.stage != stage:
                return
            seen.add(key)
            for dep in t.needs + t.after:
                visit(dep, stage)
            out.append(t)

        for s in self.stages:
            for key in list(self.tasks):
                visit(key, s)
        return out

    def dependants(self, key: str) -> list:
        """Everything a failed `key` holds back through `needs`."""
        held: set = {key}
        grew = True
        while grew:
            grew = False
            for t in self.tasks.values():
                if t.key not in held and held.intersection(t.needs):
                    held.add(t.key)
                    grew = True
        held.discard(key)
        return sorted(held)

    def finalize(self, probe: date = date(2027, 1, 4)) -> None:
        """Raise on any registry violation; the runtime calls it before its first pass."""
        for s in self.stages.values():
            if not s.at(probe) < s.until(probe):
                raise ValueError(f"stage {s.key}: at is not before until")
        order = list(self.stages)
        for t in self.tasks.values():
            if t.stage not in self.stages:
                raise ValueError(f"task {t.key}: unknown stage {t.stage}")
            if t.kind.max_attempts < 1 or (t.kind.timeout_s is not None and t.kind.timeout_s <= 0):
                raise ValueError(f"task {t.key}: bad attempts/timeout")
            if (t.until or self.stages[t.stage].until)(probe) > end_of_day(1)(probe):
                raise ValueError(f"task {t.key}: window later than cycle_date + 2 days")
            self._check_parents(t, order)
        self._check_loops()

    def _check_parents(self, t: Task, order: list) -> None:
        for name in t.needs + t.after:
            parent = self.tasks.get(name)
            if parent is None:
                raise ValueError(f"task {t.key}: unknown need {name!r}")
            if order.index(parent.stage) > order.index(t.stage):
                raise ValueError(f"task {t.key}: parent {name} is in a later stage")
            if (name in t.needs and parent.days != EVERY_DAY
                    and not (t.days != EVERY_DAY
                             and set(EXCHANGES_OF[t.days]) <= set(EXCHANGES_OF[parent.days]))):
                raise ValueError(f"task {t.key}: days incompatible with parent {name}")

    def _check_loops(self) -> None:
        state: dict = {}

        def visit(key: str) -> None:
            if state.get(key) == 1:
                raise ValueError(f"dependency cycle through {key!r}")
            if state.get(key):
                return
            state[key] = 1
            t = self.tasks[key]
            for dep in t.needs + t.after:
                visit(dep)
            state[key] = 2

        for key in self.tasks:
            visit(key)
