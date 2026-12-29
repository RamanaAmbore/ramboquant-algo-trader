"""Market cycle declaration: cycle > stage > task, the four `catchup` values and `finalize()`
(docs/features/market-cycle-framework.md). Nothing here runs anything. Every trigger and
window is `f(cycle_date) -> aware datetime in the cycle's time zone`. A stage name is a
fixed label, never parsed: the run time comes from the stage's `at` and the calendar.

A cycle is country qualified and declares everything that is its own: ISO 3166-1 alpha-2
code, time zone, calendar (`CycleCalendar`), day start, day rules, marker names and start
wait (docs/features/market-cycle-add-country.md)."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time as dtime, timedelta, timezone, tzinfo
from typing import Any, Awaitable, Callable, Optional, Protocol

EVERY_DAY = "every_day"
MAX_INTERRUPTIONS = 3                 # a crash loop stops here
OPEN, CLOSED, UNKNOWN = "open", "closed", "unknown"   # `market_day` answers


@dataclass(frozen=True)
class Hours:
    """Trading hours of one market on one date; `source` names the rule that answered.
    Whether the market trades that day is `market_day`'s answer, not this one."""
    open: Optional[dtime]
    close: Optional[dtime]
    source: str


UNKNOWN_HOURS = Hours(None, None, UNKNOWN)


class CycleCalendar(Protocol):
    async def refresh_schedule(self) -> None:
        """Awaited once per reconcile pass, before `market_day` and `hours`."""

    async def market_day(self, d: date, market: str) -> str:
        """OPEN, CLOSED or UNKNOWN."""

    def hours(self, d: date, market: str, *, regular: bool = False) -> Hours:
        """Hours of `d`, or UNKNOWN_HOURS. `regular`: the configured usual hours,
        ignoring date overrides (no dependency on a loaded schedule)."""


Resolver = Callable[[date], datetime]


_ZONES: dict = {}                    # code -> time zone of the cycle an engine runs


def set_zone(code: str, tz: tzinfo) -> None:
    _ZONES[code] = tz


def zone_of(code: str) -> tzinfo:
    return _ZONES.get(code, timezone.utc)


def current_cycle_date(now: datetime, tz: tzinfo, day_starts_at: timedelta) -> date:
    return (now.astimezone(tz) - day_starts_at).date()


# -- trigger builders ----------------------------------------------------------
def at(fn: Callable[[], dtime], tz: tzinfo) -> Resolver:
    """Time of day from a callable (never a literal), taken on the cycle date."""
    if not callable(fn):
        raise TypeError("at() takes a callable returning a time, never a time literal")
    return lambda d: datetime.combine(d, fn(), tzinfo=tz)


def next_day(resolver: Resolver) -> Resolver:
    return lambda d: resolver(d + timedelta(days=1))


def end_of_day(days: int, tz: tzinfo) -> Resolver:
    """Midnight ending `cycle_date + days`."""
    return lambda d: datetime.combine(d + timedelta(days=days + 1), dtime.min, tzinfo=tz)


def offset(resolver: Resolver, minutes_fn: Callable[[], float]) -> Resolver:
    return lambda d: resolver(d) + timedelta(minutes=minutes_fn())


# -- catchup --------------------------------------------------------------------
@dataclass(frozen=True)
class Catchup:
    """How a task catches up: every retry / boot / interrupt / late rule comes from it."""
    name: str
    max_attempts: int
    interval_s: int            # from the END of the previous attempt
    timeout_s: Optional[float]   # None: no limit (the legacy loops had none)
    late: bool = False         # may start after its window, until the end of cycle_date
    boot: bool = False         # one new attempt per process start
    on_interrupt: str = "retry"


ALWAYS = Catchup("always", 40, 1800, None, late=True, boot=True)         # run late, retry, again after restart
NEVER_REPEAT = Catchup("never_repeat", 3, 300, 300, on_interrupt="fail")  # at most once, never late
IN_WINDOW = Catchup("in_window", 3, 300, 300)                              # only in its window, else missed
LATE_ONCE = Catchup("late_once", 1, 300, 300, late=True)                       # limited attempts, by the day's end
# the P&L sync: attempts are counted for the day, a restart grants no new one
FIVE_TRIES = Catchup("five_tries", 5, 1800, None)                          # 30 min apart
ONCE = Catchup("once", 1, 1800, None)                                      # one attempt
# the ticker: in its window; "not applicable" (closed day) is asked again every 5 minutes
CONNECT = Catchup("connect", 1, 300, None)
# every heartbeat while the window is open, as a 30 s poll loop did
POLL = Catchup("poll", 2000, 0, None)
# a send: tried again while nothing was sent, never after a restart cut it
SEND = Catchup("send", 200, 0, None, on_interrupt="fail")
CATCHUPS = (ALWAYS, NEVER_REPEAT, IN_WINDOW, LATE_ONCE, FIVE_TRIES, ONCE, CONNECT, POLL, SEND)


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
    catchup: Catchup
    uses: tuple                           # setting keys it reads; () only when none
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
    # time limit of one attempt (over `catchup.timeout_s`): cut, alerted as running too long
    limit_s: Optional[float] = None
    # the work lives in this process (a connection): a `done` row whose probe is False is
    # reopened by a start pass while its window is open
    per_process: bool = False
    # takes no run slot and waits for none: what had its own loop and must start on time
    slotless: bool = False


@dataclass(eq=False)
class Stage:
    key: str
    at: Resolver
    until: Resolver
    cycle: "Cycle | None" = None
    defer: bool = False      # housekeeping: considered after every other task of a pass

    def task(self, key: str, *, days: str, catchup: Catchup, uses: tuple, needs: tuple = (),
             after: tuple = (), **overrides: Any):
        def deco(run):
            self.cycle.register(Task(key, self.key, run, days, catchup, uses, tuple(needs),
                                     after=tuple(after), **overrides))
            return run
        return deco


class Cycle:
    """One registry: stages in declaration order, tasks in registration order."""

    def __init__(self, name: str = "market", *, code: str, tz: tzinfo, calendar: CycleCalendar,
                 day_starts_at: timedelta, day_rules: dict, markers: Optional[dict] = None,
                 waits_for: Optional[str] = None, wait_s: float = 0) -> None:
        """`day_rules` maps a task's `days` to the markets of which one must be open.
        `markers` names done markers kept under an older settings key. `waits_for` names
        the startup task that the first pass waits for, at most `wait_s` seconds."""
        if not (len(code) == 2 and code.isalpha() and code.isupper()):
            raise ValueError(f"cycle code {code!r} is not ISO 3166-1 alpha-2")
        self.name, self.code, self.tz, self.calendar = name, code, tz, calendar
        self.day_starts_at, self.day_rules = day_starts_at, day_rules
        self.markers, self.waits_for, self.wait_s = dict(markers or {}), waits_for, wait_s
        self.stages: dict = {}
        self.tasks: dict = {}

    def cycle_date(self, now: datetime) -> date:
        return current_cycle_date(now, self.tz, self.day_starts_at)

    def at(self, fn: Callable[[], dtime]) -> Resolver:
        return at(fn, self.tz)

    def end_of_day(self, days: int = 0) -> Resolver:
        return end_of_day(days, self.tz)

    def open_of(self, *markets: str, regular: bool = False) -> Resolver:
        """Earliest open of `markets` on the date, from the calendar."""
        return self._session_edge("open", min, markets, regular)

    def close_of(self, *markets: str, regular: bool = False) -> Resolver:
        """Latest close of `markets` on the date, from the calendar."""
        return self._session_edge("close", max, markets, regular)

    def _session_edge(self, edge: str, pick: Callable, markets: tuple,
                      regular: bool) -> Resolver:
        def resolve(d: date) -> datetime:
            found = [getattr(self.calendar.hours(d, m, regular=regular), edge) for m in markets]
            if None in found:
                raise LookupError(f"{self.code}: {edge} of {', '.join(markets)} on {d} unknown")
            return datetime.combine(d, pick(found), tzinfo=self.tz)
        return resolve

    def marker(self, name: str) -> str:
        """Settings key of a done marker: qualified by the cycle code, unless declared."""
        return self.markers.get(name, f"task_markers.{self.code.lower()}.{name}")

    def stage(self, key: str, *, at: Resolver, until: Resolver, defer: bool = False) -> Stage:
        if key in self.stages:
            raise ValueError(f"stage {key!r} already declared")
        if not callable(at) or not callable(until):
            raise TypeError(f"stage {key!r}: at and until are callables")
        s = self.stages[key] = Stage(key, at, until, self, defer)
        return s

    def register(self, task: Task) -> Task:
        if task.key in self.tasks:
            raise ValueError(f"task {task.key!r} already registered")
        if task.days not in self.day_rules:
            raise ValueError(f"task {task.key!r}: days is one of {', '.join(self.day_rules)}")
        if not isinstance(task.catchup, Catchup):
            raise ValueError(f"task {task.key!r}: catchup is a Catchup")
        if not (isinstance(task.uses, tuple) and all(isinstance(k, str) for k in task.uses)):
            raise ValueError(f"task {task.key!r}: uses is a tuple of setting keys")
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
            start, end = self._probe(probe, s.at, s.until)
            if start and end and not start < end:
                raise ValueError(f"stage {s.key}: at is not before until")
            self._check_zone(f"stage {s.key}", start, end)
        order = list(self.stages)
        for t in self.tasks.values():
            if t.stage not in self.stages:
                raise ValueError(f"task {t.key}: unknown stage {t.stage}")
            if t.catchup.max_attempts < 1 or (t.catchup.timeout_s is not None and t.catchup.timeout_s <= 0):
                raise ValueError(f"task {t.key}: bad attempts/timeout")
            if t.limit_s is not None and t.limit_s <= 0:
                raise ValueError(f"task {t.key}: bad time limit")
            self._check_window(t, probe)
            self._check_parents(t, order)
        self._check_loops()

    @staticmethod
    def _probe(probe: date, *resolvers: Optional[Resolver]) -> list:
        """Each resolver on `probe`; None for no resolver or hours not loaded yet."""
        found: list = []
        for r in resolvers:
            try:
                found.append(None if r is None else r(probe))
            except LookupError:
                found.append(None)
        return found

    def _check_window(self, t: Task, probe: date) -> None:
        start, end, stage_end = self._probe(probe, t.at, t.until, self.stages[t.stage].until)
        self._check_zone(f"task {t.key}", start, end)
        last = end if t.until else stage_end
        if last and last > self.end_of_day(1)(probe):
            raise ValueError(f"task {t.key}: window later than cycle_date + 2 days")

    def _check_zone(self, label: str, *times: Optional[datetime]) -> None:
        if any(v is not None and str(v.tzinfo) != str(self.tz) for v in times):
            raise ValueError(f"{label}: trigger or window not in the cycle time zone {self.tz}")

    def _check_parents(self, t: Task, order: list) -> None:
        for name in t.needs + t.after:
            parent = self.tasks.get(name)
            if parent is None:
                raise ValueError(f"task {t.key}: unknown need {name!r}")
            if order.index(parent.stage) > order.index(t.stage):
                raise ValueError(f"task {t.key}: parent {name} is in a later stage")
            if (name in t.needs and parent.days != EVERY_DAY
                    and not (t.days != EVERY_DAY
                             and set(self.day_rules[t.days]) <= set(self.day_rules[parent.days]))):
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
