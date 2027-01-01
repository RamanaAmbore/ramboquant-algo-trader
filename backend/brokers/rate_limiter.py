"""
Token bucket rate limiter for broker API endpoints.

Per-endpoint rate limiting with shared limiter instance across all Dhan
(or other broker adapter) calls. Blocks on throttle() when tokens exhausted,
refills over elapsed time using monotonic clock.
"""
import heapq
import time
import threading
from collections import deque
from typing import Callable, Dict, Iterable, Optional, Tuple

from backend.brokers.priority import LEVELS, current_level
from backend.shared.helpers import wait_stats

# Optional observer(group, waited_seconds) called after a throttle sleep.
# Read-only instrumentation hook (conn-service perf); never alters the rate.
_wait_observer: Optional[Callable[[str, float], None]] = None


def set_wait_observer(fn: Optional[Callable[[str, float], None]]) -> None:
    global _wait_observer
    _wait_observer = fn


# Priority levels 1-4 (see `priority.py`) share a group's slots through three
# two-sided choices: order side (1-2) against the rest (3-4), then level 1
# against 2 and level 3 against 4. In each, the higher side takes at most
# MAX_HIGH_STREAK slots in a row while the lower one waits. With all four
# levels waiting all the time, 25 slots go 16 / 4 / 4 / 1. A group may set a
# smaller level 1 streak (`top_streaks`): on a slow group a level 2 order
# decision behind many level 1 chase reads would otherwise wait too long.
MAX_HIGH_STREAK = 4


def _take_high(high: bool, low: bool, streak: int, limit: int = MAX_HIGH_STREAK) -> bool:
    return high and (not low or streak < limit)


class _Lanes:
    """Waiters of one group, one FIFO per level. Guarded by `cond`."""

    def __init__(self, lock, top_limit: int = MAX_HIGH_STREAK) -> None:
        self.top_limit = top_limit
        self.cond = threading.Condition(lock)
        self.slots: list[float] = []   # heap: reserved grant times, one per waiter
        self.levels: dict[int, deque] = {level: deque() for level in LEVELS}
        self.streak = 0       # order side (1-2) over the rest
        self.top_streak = 0   # level 1 over 2
        self.low_streak = 0   # level 3 over 4

    def _choose(self) -> tuple[int, bool]:
        """(level the next slot belongs to, whether it is on the order side)."""
        q = self.levels
        order_side = _take_high(bool(q[1] or q[2]), bool(q[3] or q[4]), self.streak)
        if order_side:
            return (1 if _take_high(bool(q[1]), bool(q[2]), self.top_streak, self.top_limit) else 2), True
        return (3 if _take_high(bool(q[3]), bool(q[4]), self.low_streak) else 4), False

    def head(self):
        """The waiter the next due slot belongs to."""
        return self.levels[self._choose()[0]][0]

    def serve(self) -> None:
        """Hand the earliest slot to the head waiter."""
        heapq.heappop(self.slots)
        level, order_side = self._choose()
        q = self.levels
        q[level].popleft()
        if order_side:
            self.streak = self.streak + 1 if (q[3] or q[4]) else 0
            self.top_streak = self.top_streak + 1 if (level == 1 and q[2]) else 0
        else:
            self.streak = 0
            self.low_streak = self.low_streak + 1 if (level == 3 and q[4]) else 0


class TokenBucketLimiter:
    """Token bucket rate limiter for per-endpoint throttling.

    SSOT: throttle(group) is the single public gate.
    Perf: sleep is proportional to token deficit; 1.1× padding enforced.
    Stale: bucket refills over elapsed time (monotonic clock).
    Reuse: shared limiter instance across all adapter calls.
    UX: unknown endpoint group is a no-op (no crash, no delay).

    Args:
        limits: dict[group: str, (capacity: float, period_seconds: float)]
            - capacity: max tokens in bucket
            - period_seconds: time (s) to refill from empty to full
        priority_groups: groups served in one lane per priority level. Slot times are the same
            as without lanes; only who gets the next slot differs: by
            priority level (see `priority.py`), FIFO within a level.
    """

    def __init__(self, limits: Dict[str, Tuple[float, float]],
                 priority_groups: Iterable[str] = (),
                 top_streaks: Optional[Dict[str, int]] = None) -> None:
        """Initialize limiter with per-endpoint capacity and refill rates.

        Args:
            limits: dict mapping group name to (capacity, period_seconds).
        """
        self._buckets: Dict[str, Dict[str, float]] = {}
        self._lock = threading.RLock()
        self._lanes: Dict[str, _Lanes] = {
            g: _Lanes(self._lock, (top_streaks or {}).get(g, MAX_HIGH_STREAK))
            for g in priority_groups}

        for group, (capacity, period) in limits.items():
            refill_rate = capacity / period if period > 0 else 0
            self._buckets[group] = {
                "capacity": capacity,
                "refill_rate": refill_rate,
                "tokens": float(capacity),  # Start with full bucket
                "last_refill": time.monotonic(),
            }

    def throttle(self, group: str) -> None:
        """Throttle (block if needed) until a token is available for group.

        No-op if group not configured. Blocks with 1.1× sleep padding
        when bucket empty.

        Args:
            group: endpoint group name (e.g., "orders", "history", "auth").
        """
        if group not in self._buckets:
            # Unknown group — no-op
            return

        with self._lock:
            bucket = self._buckets[group]

            # Refill tokens based on elapsed time (tokens may be negative:
            # that is the debt of already-reserved, still-sleeping waiters).
            now = time.monotonic()
            elapsed = now - bucket["last_refill"]
            bucket["tokens"] = min(
                bucket["capacity"],
                bucket["tokens"] + bucket["refill_rate"] * elapsed,
            )
            bucket["last_refill"] = now

            if bucket["refill_rate"] <= 0:
                # Zero refill rate — bucket never refills; no-op (no sleep,
                # no token consumed) for disabled groups.
                return

            lanes = self._lanes.get(group)
            # Reserve our token NOW, under the lock. A concurrent waiter then
            # sees the deficit this reservation created and gets a later,
            # distinct wake time instead of every waiter waking together.
            bucket["tokens"] -= 1.0
            # 1.1x padding on the wait for the (fractional) deficit.
            sleep_time = max(0.0, -bucket["tokens"] / bucket["refill_rate"]) * 1.1
            queued = bool(sleep_time or (lanes and lanes.slots))
            if queued and lanes is not None:
                # Queue in the same lock hold as the reservation; the
                # condition releases the lock while waiting.
                sleep_time = self._wait_for_slot(lanes, now + sleep_time)

        # Every call, waiting or not (an unlaned one is counted before it sleeps).
        wait_stats.record(f"limiter:{group}", sleep_time)
        if not queued:
            return
        if lanes is None:
            # Sleep outside the lock to allow other threads access.
            time.sleep(sleep_time)
        self._observe(group, sleep_time)

    def _wait_for_slot(self, lanes: _Lanes, due: float) -> float:
        """Block until this caller is the head waiter and a slot is due.
        Called with the lock held. Returns the seconds actually waited."""
        start = time.monotonic()
        me = object()
        lane = lanes.levels[current_level()]
        heapq.heappush(lanes.slots, due)
        lane.append(me)
        lanes.cond.notify_all()
        try:
            while True:
                delay = lanes.slots[0] - time.monotonic()
                if delay <= 0 and lanes.head() is me:
                    lanes.serve()
                    break
                # A due slot that is not ours: sleep until it is taken.
                lanes.cond.wait(delay if delay > 0 else None)
        except BaseException:
            lane.remove(me)
            lanes.slots.remove(max(lanes.slots))
            heapq.heapify(lanes.slots)
            raise
        finally:
            lanes.cond.notify_all()
        return time.monotonic() - start

    @staticmethod
    def _observe(group: str, sleep_time: float) -> None:
        obs = _wait_observer
        if obs is not None:
            try:
                obs(group, sleep_time)
            except Exception:  # instrumentation must never break a call
                pass
