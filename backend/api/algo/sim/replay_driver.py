"""
Sim replay driver — re-emits a recorded sim run at configurable speed.

A `SimRecording` (produced by SimDriver when record_mode=True) carries
a `payload.events` list — every state-mutating event from the original
run, each carrying a relative `t` (seconds since the recording started).
This driver consumes that list and replays the events into the same
surfaces the original run wrote to:

  • driver._tick_log              — Simulator tab log
  • driver._paper                 — paper-trade chase orders
  • driver._underlying_history    — chart line data
  • driver._price_history         — chart line data

Operator's screen during playback looks IDENTICAL to the original run
because the same downstream consumers (Simulator panel, mini-charts,
LogPanel) are re-fed the same events.

Speed control: tick rate = original_dt × speed_factor. 1.0× plays at
real time; 5.0× compresses 5 seconds into 1. Pause + step interact
with the playhead like a media player.

The replay driver shares the SimDriver SINGLETON's surface attrs (so
the existing /api/simulator/status snapshot Just Works during replay).
This driver's own `active` attribute marks a replay in progress; `start()`
refuses while it (or `_starting`, during the DB load) is set, and refuses
when a live SimDriver run is active, so the real run path can never step
on the playhead.

Industry analogue: NinjaTrader Market Replay's playback engine.

G7 (audit iteration 2) — `start()` now (a) refuses on prod via the same
`assert_enabled()` every sibling sim/replay entry point already uses,
and (b) refuses outright, with no force-override, when a genuinely
active SimDriver session (`sim.active` or `sim._run_active`) would
otherwise have its display buffers wiped out from under it. See
`start()`'s own docstring for the full story.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime
from typing import Optional

from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger(__name__)


# Default speeds offered in the UI. The driver accepts any positive
# float; these are convenient presets.
PLAYBACK_SPEEDS: list[float] = [0.5, 1.0, 2.0, 5.0, 10.0]


class SimReplayDriver:
    """Singleton replay driver. Reuses SimDriver._tick_log / _paper so
    the operator's UI surfaces see identical state during playback as
    during the original run."""

    _instance: Optional["SimReplayDriver"] = None
    _initialized: bool = False

    def __new__(cls) -> "SimReplayDriver":
        # Return the existing instance for every construction call so that
        # SimReplayDriver() and SimReplayDriver.instance() are interchangeable.
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def __init__(self) -> None:
        # Guard: __init__ runs every time SimReplayDriver() is called directly.
        # The canonical entry point is SimReplayDriver.instance(), but direct
        # calls must never reset already-initialised replay state mid-run.
        if self.__class__._initialized:
            return
        self.__class__._initialized = True

        self.active: bool = False
        self.recording_id: Optional[int] = None
        self.recording_label: str = ""
        self.events: list[dict] = []
        self.cursor: int = 0           # next event index to emit
        self.speed: float = 1.0        # playback speed multiplier
        self.paused: bool = False
        self.started_at: Optional[datetime] = None
        self._task: Optional[asyncio.Task] = None
        # Recording-event count cached for snapshot.
        self.total_events: int = 0
        # G7 (audit iteration 2) — set synchronously, BEFORE the DB
        # `await` in start(), and cleared in a `finally`. Closes a
        # same-driver TOCTOU: two near-simultaneous start() calls both
        # pass the `if self.active` guard (which is only set AFTER the
        # DB load), both wipe SimDriver's display buffers, and both
        # create a task — the second overwrites `self._task`, orphaning
        # the first `_run_loop`, which keeps writing. See start()'s own
        # docstring for the full race.
        self._starting: bool = False

    @classmethod
    def instance(cls) -> "SimReplayDriver":
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    # ── Snapshot ─────────────────────────────────────────────────────

    def snapshot(self) -> dict:
        return {
            "active":          self.active,
            "recording_id":    self.recording_id,
            "recording_label": self.recording_label,
            "cursor":          self.cursor,
            "total_events":    self.total_events,
            "progress":        (self.cursor / self.total_events)
                                if self.total_events else 0.0,
            "speed":           self.speed,
            "paused":          self.paused,
            "started_at":      self.started_at.isoformat() if self.started_at else None,
        }

    # ── Lifecycle ────────────────────────────────────────────────────

    async def start(self, recording_id: int, speed: float = 1.0) -> dict:
        """Load the recording from DB and start playback in a background task.

        G7 (audit iteration 2) — two confirmed bugs fixed here, both
        pre-existing since this driver was first built:

          1. **No prod-disable check.** Every sibling sim/replay entry
             point (`SimDriver.start()`, `ReplayDriver.start()`) refuses
             on prod via `assert_enabled()`/`is_prod_branch()` before any
             other gate is even consulted — this one had none, so the
             genuine `/api/simulator/replay/start` route (reachable by
             any designated/trader/risk/admin caller, bypassing only the
             frontend's greyed-out button) would actually run on prod.
             Fixed by calling the SAME `assert_enabled()` SimDriver
             itself uses, as the very first line — reusing its
             `SimGuardError` (a `RuntimeError` subclass) so the route's
             existing `except RuntimeError` mapping to HTTP 400 needs no
             change.
          2. **Unconditional clobber of a genuinely active SimDriver
             session.** This method used to wipe `sim._tick_log`,
             `sim._paper`, `sim._price_history` and
             `sim._underlying_history` with NO check that a real sim run
             was using them — starting a replay while a sim was active
             silently destroyed that run's own tick log, paper-trade
             book and chart history out from under it, whether owned by
             this operator or a different one. There is no legitimate
             reason to displace a genuinely active sim (confirmed via
             advisor consultation): the operator must stop it first, so
             this refuses outright with no force-override — simpler and
             strictly safer than the `_FORCE_ROLES` escalation pattern
             G3/G5 use for the actual `execution.active_session` CAS
             lock. `SimReplayDriver` deliberately does NOT participate
             in that lock: `sim._paper` is a `PaperTradeEngine` instance
             constructed privately inside `SimDriver.__init__()` (a
             separate instance from the one dev/prod "paper" execution
             mode constructs for itself, per that code's own comment),
             so a local `sim.active`/`sim._run_active` check is
             sufficient — no cross-driver state to coordinate via the
             session lock. Checked synchronously, with NO `await`
             between the check and the wipe, so a `SimDriver.start()`
             landing during this method's own DB load (the one `await`
             above it) cannot race past the check.
        """
        from backend.api.algo.sim.driver import assert_enabled
        assert_enabled()

        if self.active or self._starting:
            raise RuntimeError("Replay already running — stop it first.")
        self._starting = True
        try:
            from sqlalchemy import select
            from backend.api.database import async_session
            from backend.api.models import SimRecording

            async with async_session() as s:
                row = await s.execute(
                    select(SimRecording).where(SimRecording.id == recording_id)
                )
                rec = row.scalars().first()
            if rec is None:
                raise RuntimeError(f"Recording id={recording_id} not found")

            events = (rec.payload or {}).get("events") or []
            if not events:
                raise RuntimeError(f"Recording id={recording_id} has no events")

            # Refuse to clobber a genuinely active SimDriver session —
            # see this method's own docstring (bug 2) for the full
            # story. Checked synchronously, right before the wipe, with
            # no `await` in between.
            from backend.api.algo.sim.driver import SimDriver
            sim = SimDriver.instance()
            if sim.active or getattr(sim, "_run_active", False):
                raise RuntimeError(
                    "A live simulator run is active — stop it before "
                    "starting replay."
                )

            # Wipe the SimDriver's display state so the operator's screen
            # starts from a clean slate. Replay re-emits events into the
            # same buffers the original run wrote to.
            sim._tick_log.clear()
            sim._paper.reset()
            sim._price_history.clear()
            sim._underlying_history.clear()

            self.active = True
            self.paused = False
            self.recording_id = recording_id
            self.recording_label = rec.label or f"recording #{recording_id}"
            self.events = events
            self.total_events = len(events)
            self.cursor = 0
            self.speed = max(0.05, float(speed))   # guard against 0/negative
            self.started_at = datetime.now()

            self._task = asyncio.create_task(self._run_loop())
            logger.info(
                f"[REPLAY] starting #{recording_id} ({self.total_events} events) "
                f"at {self.speed}x"
            )
            return self.snapshot()
        finally:
            self._starting = False

    def reset(self) -> None:
        """Reset to idle state. Called by tests and stop() to clear stale playhead."""
        if self._task and not self._task.done():
            self._task.cancel()
        self.active = False
        self.recording_id = None
        self.recording_label = ""
        self.events = []
        self.cursor = 0
        self.speed = 1.0
        self.paused = False
        self.started_at = None
        self._task = None
        self.total_events = 0
        self._starting = False

    async def stop(self) -> dict:
        if not self.active:
            return self.snapshot()
        self.reset()
        logger.info(f"[REPLAY] stopped")
        return self.snapshot()

    def pause(self) -> dict:
        if self.active:
            self.paused = True
        return self.snapshot()

    def resume(self) -> dict:
        if self.active:
            self.paused = False
        return self.snapshot()

    async def step(self) -> dict:
        """Emit exactly one event then pause. Useful for deterministic
        debugging — operator clicks Step in the UI and watches each
        event land one at a time."""
        if not self.active or self.cursor >= self.total_events:
            return self.snapshot()
        self.paused = True
        await self._emit_one()
        return self.snapshot()

    # ── Run loop ─────────────────────────────────────────────────────

    def _replay_write_terminal_log(self) -> None:
        """Append the replay-complete sentinel entry to SimDriver's tick_log."""
        from backend.api.algo.sim.driver import SimDriver
        sim = SimDriver.instance()
        sim._tick_log.append({
            "ts":         datetime.now().isoformat(timespec="seconds"),
            "tick_index": self.cursor,
            "scenario":   f"REPLAY:{self.recording_label}",
            "kind":       "replay-complete",
            "moves":      [],
            "changes":    [],
            "note":       f"replay #{self.recording_id} complete",
        })

    # `_replay_place_gtt`/`_replay_trigger_gtt`/`_replay_apply_gtt_event`
    # removed (Bracket/Template-GTT removal, T3.2, 2026-11) — these
    # projected `gtt_placed`/`gtt_cancelled`/`gtt_triggered` recording
    # events into `backend.api.algo.sim.gtt_book.SimGttBook`, deleted in
    # the same sub-sprint. A recording made before this removal that
    # still carries one of these event kinds is NOT a crash risk: the
    # unconditional tick_log append in `_emit_one` below (which runs for
    # every event, before this projection used to run) already handles
    # it — an unrecognised kind is simply not projected anywhere else,
    # same as any other non-GTT event kind was before this removal. No
    # `sim_recordings` row carrying a gtt_* event exists on prod or dev
    # as of this change (checked live).

    async def _replay_advance_tick(self, prev_t: float) -> float:
        """Sleep the inter-event delay, emit one event, and return the new prev_t.

        Called for each tick in the run loop. Returns the updated prev_t so the
        caller can pass it to the next iteration without extra state variables.
        """
        next_t = float(self.events[self.cursor].get("t") or 0.0)
        wait = max(0.0, (next_t - prev_t) / self.speed)
        if wait > 0:
            await asyncio.sleep(wait)
        if not self.paused and self.active:
            await self._emit_one()
        return next_t

    async def _run_loop(self) -> None:
        try:
            prev_t: float = 0.0
            while self.active and self.cursor < self.total_events:
                if self.paused:
                    await asyncio.sleep(0.1)
                    continue
                prev_t = await self._replay_advance_tick(prev_t)
            # End of recording — auto-stop with a terminal log entry.
            if self.cursor >= self.total_events:
                self._replay_write_terminal_log()
                self.active = False
                logger.info(f"[REPLAY] completed #{self.recording_id}")
        except asyncio.CancelledError:
            logger.info("[REPLAY] task cancelled")
        except Exception as e:
            logger.error(f"[REPLAY] _run_loop crashed: {e}")
            self.active = False

    async def _emit_one(self) -> None:
        """Process one event into the SimDriver's display buffers."""
        if self.cursor >= self.total_events:
            return
        evt = self.events[self.cursor]
        self.cursor += 1

        from backend.api.algo.sim.driver import SimDriver
        sim = SimDriver.instance()

        kind = str(evt.get("kind") or "")
        payload = evt.get("payload") or {}

        # Every event lands in the tick_log so the Simulator tab shows
        # the same stream the original run produced.
        sim._tick_log.append({
            "ts":         datetime.now().isoformat(timespec="seconds"),
            "tick_index": self.cursor,
            "scenario":   f"REPLAY:{self.recording_label}",
            "kind":       kind,
            "moves":      payload.get("moves") or [],
            "changes":    payload.get("changes") or [],
            "note":       payload.get("note"),
            "order":      payload.get("order"),
        })


# ── Module-level singleton accessor ─────────────────────────────────

def get_replay_driver() -> SimReplayDriver:
    return SimReplayDriver.instance()
