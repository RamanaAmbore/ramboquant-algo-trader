"""
Token bucket rate limiter for broker API endpoints.

Per-endpoint rate limiting with shared limiter instance across all Dhan
(or other broker adapter) calls. Blocks on throttle() when tokens exhausted,
refills over elapsed time using monotonic clock.
"""
import time
import threading
from typing import Callable, Dict, Optional, Tuple

# Optional observer(group, waited_seconds) called after a throttle sleep.
# Read-only instrumentation hook (conn-service perf); never alters the rate.
_wait_observer: Optional[Callable[[str, float], None]] = None


def set_wait_observer(fn: Optional[Callable[[str, float], None]]) -> None:
    global _wait_observer
    _wait_observer = fn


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
    """

    def __init__(self, limits: Dict[str, Tuple[float, float]]) -> None:
        """Initialize limiter with per-endpoint capacity and refill rates.

        Args:
            limits: dict mapping group name to (capacity, period_seconds).
        """
        self._buckets: Dict[str, Dict[str, float]] = {}
        self._lock = threading.RLock()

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

            # Reserve our token NOW, under the lock. A concurrent waiter then
            # sees the deficit this reservation created and gets a later,
            # distinct wake time instead of every waiter waking together.
            bucket["tokens"] -= 1.0
            if bucket["tokens"] >= 0.0:
                return
            # 1.1x padding on the wait for the (fractional) deficit.
            sleep_time = (-bucket["tokens"] / bucket["refill_rate"]) * 1.1

        # Sleep outside the lock to allow other threads access.
        time.sleep(sleep_time)
        obs = _wait_observer
        if obs is not None:
            try:
                obs(group, sleep_time)
            except Exception:  # instrumentation must never break a call
                pass
