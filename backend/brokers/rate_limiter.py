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

from backend.brokers.priority import is_order_priority
from backend.shared.helpers import wait_stats

# Optional observer(group, waited_seconds) called after a throttle sleep.
# Read-only instrumentation hook (conn-service perf); never alters the rate.
_wait_observer: Optional[Callable[[str, float], None]] = None


def set_wait_observer(fn: Optional[Callable[[str, float], None]]) -> None:
    global _wait_observer
    _wait_observer = fn


# Consecutive order-priority grants allowed while a normal caller is waiting;
# the next slot then goes to the oldest normal one. Under a constant stream of
# order calls, screen polling still gets 1 slot in MAX_HIGH_STREAK + 1.
MAX_HIGH_STREAK = 4


class _Lanes:
    """Waiters of one priority group. All fields are guarded by `cond`."""

    def __init__(self, lock) -> None:
        self.cond = threading.Condition(lock)
        self.slots: list[float] = []   # heap: reserved grant times, one per waiter
        self.high: deque = deque()
        self.normal: deque = deque()
        self.streak = 0

    def head(self):
        """The waiter the next due slot belongs to."""
        if self.high and (not self.normal or self.streak < MAX_HIGH_STREAK):
            return self.high[0]
        return self.normal[0]

    def serve(self) -> None:
        """Hand the earliest slot to the head waiter."""
        heapq.heappop(self.slots)
        if self.head() in self.high:
            self.high.popleft()
            self.streak = self.streak + 1 if self.normal else 0
        else:
            self.normal.popleft()
            self.streak = 0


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
        priority_groups: groups served in two lanes. Slot times are the same
            as without lanes; only who gets the next slot differs: order
            priority callers (see `priority.py`) first, FIFO within a lane.
    """

    def __init__(self, limits: Dict[str, Tuple[float, float]],
                 priority_groups: Iterable[str] = ()) -> None:
        """Initialize limiter with per-endpoint capacity and refill rates.

        Args:
            limits: dict mapping group name to (capacity, period_seconds).
        """
        self._buckets: Dict[str, Dict[str, float]] = {}
        self._lock = threading.RLock()
        self._lanes: Dict[str, _Lanes] = {
            g: _Lanes(self._lock) for g in priority_groups}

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
        lane = lanes.high if is_order_priority() else lanes.normal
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
