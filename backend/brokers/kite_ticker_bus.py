"""In-process tick fan-out bus and stale-token list builder for the Kite ticker.

Moved verbatim out of kite_ticker.py (facade split, no behaviour change).
"""
import asyncio
import threading


class BroadcastBus:
    """
    Thread-safe fan-out from the Twisted reactor thread to N asyncio Queues.

    Pattern:
      • One BroadcastBus is shared by the TickerManager singleton.
      • set_loop() is called once at app startup with the running event loop.
      • SSE route handlers call register() on connect, unregister() on
        disconnect.
      • _on_ticks calls bus.publish_many() ONCE per tick frame with the
        whole batch of payloads. publish_many() uses
        loop.call_soon_threadsafe() to schedule a batched put_nowait on
        every registered queue (one call_soon_threadsafe per queue per
        frame, not per payload) without blocking the Twisted reactor.

    Backpressure: slow consumers whose queue is full silently drop the tick
    (put_nowait raises QueueFull which is caught and discarded). One missed
    tick does not break the SSE stream — the client was just reading too
    slowly and will catch up on the next tick.
    """

    def __init__(self) -> None:
        self._queues: set[asyncio.Queue] = set()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._lock = threading.Lock()

    def set_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        """Call once at startup from the asyncio event loop thread."""
        self._loop = loop

    def register(self, queue: asyncio.Queue) -> None:
        with self._lock:
            self._queues.add(queue)

    def unregister(self, queue: asyncio.Queue) -> None:
        with self._lock:
            self._queues.discard(queue)

    def publish(self, payload: dict) -> None:
        """
        Called from the Twisted reactor thread.

        Single-payload convenience wrapper — delegates to publish_many()
        so there is exactly one fan-out code path. Prefer publish_many()
        on any hot path that already has a batch of payloads (e.g.
        _on_ticks's per-frame tick list) to avoid scheduling one
        call_soon_threadsafe per payload per queue.
        """
        self.publish_many([payload])

    def publish_many(self, payloads: list[dict]) -> None:
        """
        Called from the Twisted reactor thread (or any producer thread)
        with a WHOLE FRAME of payloads at once.

        Perf fix (2026-10) — schedules exactly ONE put_nowait-batch per
        registered queue via call_soon_threadsafe, not one per payload.
        Before this fix, publish() was called once per payload per
        queue: a MODE_LTP frame of ~20-200 ticks, doubled by
        virtual-root aliasing (_on_ticks appends a second payload per
        aliased token), against N concurrent SSE subscriber queues,
        scheduled up to 2 × ticks × N individual cross-thread event-loop
        wakeups (Twisted reactor thread → asyncio loop thread) per
        frame. Each call_soon_threadsafe is a real wakeup, not free —
        batching to one call per queue per frame collapses that to N
        wakeups regardless of frame size.

        QueueFull and closed-loop errors are swallowed silently to
        never block the Twisted hot path — same contract as the old
        per-payload publish().
        """
        if not payloads or not self._loop:
            return
        with self._lock:
            queues = list(self._queues)
        for q in queues:
            try:
                self._loop.call_soon_threadsafe(self._put_many_nowait, q, payloads)
            except RuntimeError:
                # Event loop is closed — app shutting down; ignore.
                pass

    @staticmethod
    def _put_nowait(q: asyncio.Queue, payload: dict) -> None:
        try:
            q.put_nowait(payload)
        except asyncio.QueueFull:
            pass  # slow consumer — drop tick, stream will catch up

    @staticmethod
    def _put_many_nowait(q: asyncio.Queue, payloads: list[dict]) -> None:
        """Runs on the asyncio event-loop thread (scheduled via
        call_soon_threadsafe) — safe to loop synchronously here since
        we're no longer crossing threads per payload. Each payload is
        put individually (not a single list item) so queue consumers
        keep seeing one dict per tick, matching the pre-batching
        contract; QueueFull on one payload doesn't abort the rest."""
        for payload in payloads:
            try:
                q.put_nowait(payload)
            except asyncio.QueueFull:
                pass  # slow consumer — drop this tick, continue the batch


def _build_stale_list(
    subscribed_copy: set,
    age_snapshot: dict,
    sym_snapshot: dict,
    now: float,
    stale_threshold_sec: int,
    stale_top_n: int,
) -> tuple[list, list, float]:
    """Compute stale-symbol metadata from pre-snapshotted lock state.

    Called by TickerManager.status() outside the lock so the heavy
    iteration does not block the Twisted tick-ingestion path.

    Returns (stale, stale_top, max_age):
      stale      — list of (sym, age) pairs that exceed the threshold
                   (age=None means never-ticked).
      stale_top  — top-N formatted strings "SYM@<age>s" / "SYM@never".
      max_age    — maximum age (seconds) across all ever-ticked tokens;
                   0.0 when nothing has ticked yet.
    """
    ages: list[tuple[str, float | None]] = []
    for tok in subscribed_copy:
        sym = sym_snapshot[tok]
        last_ts = age_snapshot[tok]
        age = (now - last_ts) if last_ts is not None else None
        ages.append((sym, age))
    # Sort: never-ticked first (None age), then oldest-tick descending.
    ages.sort(key=lambda x: (0, 0) if x[1] is None else (1, -x[1]))
    stale = [
        (sym, age) for sym, age in ages
        if age is None or age >= stale_threshold_sec
    ]
    # Compose top-N as printable "sym@age" strings — easier to read
    # from a JSON dump than a list of [sym, float] pairs.
    stale_top = [
        f"{sym}@{'never' if age is None else f'{int(age)}s'}"
        for sym, age in stale[:stale_top_n]
    ]
    # Max age across ANY token that has ever ticked. None-aged tokens
    # are reflected in stale_count, not here.
    max_age = max(
        (age for _, age in ages if age is not None),
        default=0.0,
    )
    return stale, stale_top, max_age
