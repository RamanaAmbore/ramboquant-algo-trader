"""
Market lifecycle event system — per-exchange open/close state machine.

A single in-memory singleton tracks per-exchange (`nse` / `mcx` / `cds`)
open/close state. On each 30s `poll()` call, transitions fire registered
async callbacks. Three event flavours per exchange:

  - `<exchange>:open`           — fired at session open (calendar-aware).
  - `<exchange>:close`          — fired at session close.
  - `<exchange>:close_settled`  — fired 15 minutes AFTER `<exchange>:close`.
                                  This is the hook that catches the
                                  broker's adjusted close_price (Kite
                                  weighted-avg-last-30-min) which lands
                                  late in the broker response and is
                                  what the close-override path in
                                  positions.py needs to capture.

Handlers are async, fire-and-forget per event. A handler exception is
caught + logged + counted via the audit row's `handlers_failed` column;
the other handlers in the chain still run.

The singleton is **not** the SSOT for "is the market open right now?" —
that remains `is_market_open()` in `date_time_utils.py`. This module only
detects transitions and dispatches the events. Snapshot handlers + frontend
polling-gate callbacks subscribe via `register()`.

Per-exchange windows are pulled from `market_segments` in backend_config.yaml:
the `holiday_exchange` field is mapped to lower-case event prefix
(`NSE -> nse`, `MCX -> mcx`, `CDS -> cds`). Holiday-aware close-detection
uses the same `fetch_holidays(exchange)` + `weekday() < 5` gate as the
existing close-summary task.
"""

from __future__ import annotations

import asyncio
from backend.shared.helpers.tasks import spawn_retained
from datetime import datetime, time as dtime, timedelta
from typing import Awaitable, Callable, Optional

from backend.shared.helpers.date_time_utils import (
    is_market_open, resolve_dst_aware_sessions, timestamp_indian,
)
from backend.shared.helpers import market_times as _mt
from backend.shared.helpers.ramboq_logger import get_logger
from backend.shared.helpers.session_anchor import session_date_of
from backend.shared.helpers.utils import config
from backend.api.algo.market_lifecycle_currency import currency_segment

logger = get_logger(__name__)


# Settled-close offset — operator-configurable. Default = 15 minutes.
# Kite publishes the adjusted close (weighted-avg-last-30-min) within
# ~10-15 min after session close; operator-approved to fire the
# `close_settled` handler at T+15 rather than T+45 so the daily snapshot
# lands sooner. Runtime override via /admin/settings ->
# `market_lifecycle.settled_offset_min` (previous value 45 still valid;
# raise it back if a broker delays the adjusted-close publish).
from backend.shared.helpers.cadence import SETTLED_OFFSET_MIN as _DEFAULT_SETTLED_OFFSET_MIN  # noqa: E402


# Callback signature accepted by `register()`. Handlers are awaited
# directly inside `poll()`; they should be quick (kick off a snapshot,
# return) and any heavy lifting should be off-loaded via
# `asyncio.create_task`.
HandlerCB = Callable[[str, str], Awaitable[None]]


class MarketLifecycle:
    """Per-exchange open/close state machine. Singleton."""

    _instance: Optional["MarketLifecycle"] = None

    def __new__(cls) -> "MarketLifecycle":
        if cls._instance is None:
            cls._instance = super().__new__(cls)
            cls._instance._init_state()
        return cls._instance

    def _init_state(self) -> None:
        # Per-exchange state: True = currently open, False = currently closed.
        # Lazily populated by the first poll() call.
        self._open_state: dict[str, bool] = {}

        # Per-exchange last-close timestamp (IST). Drives the close + settled_offset_min
        # (default 15) `close_settled` window — None means "no close seen yet this
        # process lifetime" so the settled event will not fire spuriously
        # on a fresh boot after the close time has already elapsed.
        self._last_close_at: dict[str, Optional[datetime]] = {}

        # Per-exchange `close_settled` already-fired marker for the
        # current close cycle. Cleared on every `<exchange>:open`.
        self._settled_fired: dict[str, bool] = {}

        # Exchanges whose close episode is a LATE restart replay (hydrated
        # `open` with no `close`, GAP-72). Handlers read it through
        # `is_replay_close()` to pass market_open=False. Cleared on the
        # episode's close_settled or the next open.
        self._replay_close: set[str] = set()
        self._replay_opened_at: dict[str, datetime] = {}  # #164

        # event -> list[handler]. Event keys: `<exchange>:open`,
        # `<exchange>:close`, `<exchange>:close_settled`.
        self._callbacks: dict[str, list[HandlerCB]] = {}

        # One-shot guard for _hydrate_from_audit() — restart hydration
        # runs at most once per process lifetime, called from inside the
        # first poll().
        self._hydrated: bool = False

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def register(self, event: str, callback: HandlerCB) -> None:
        """Register an async callback for an event like ``nse:close``.

        Callbacks are invoked with positional args ``(exchange, event_type)``:
            await callback("nse", "close")

        Multiple callbacks per event are allowed; insertion order is
        preserved. Duplicate registrations (same callable object) are
        silently de-duped so module-import idempotency holds.
        """
        if not event or ":" not in event:
            raise ValueError(f"event must be '<exchange>:<type>', got {event!r}")
        bucket = self._callbacks.setdefault(event, [])
        if callback not in bucket:
            bucket.append(callback)

    def get_state(self) -> dict:
        """Return a snapshot of current per-exchange state.

        Schema::

            {
                "open":              {"nse": bool, "mcx": bool, "cds": bool},
                "last_close_at":     {"nse": "2026-06-28T15:30:00+05:30", ...},
                "settled_fired":     {"nse": bool, "mcx": bool, "cds": bool},
                "handler_counts":    {"nse:close": int, ...},
            }
        """
        return {
            "open": dict(self._open_state),
            "last_close_at": {
                k: (v.isoformat() if v else None)
                for k, v in self._last_close_at.items()
            },
            "settled_fired": dict(self._settled_fired),
            "handler_counts": {ev: len(cbs) for ev, cbs in self._callbacks.items()},
        }

    async def poll(self) -> dict:
        """Detect transitions, fire callbacks, persist audit rows.

        Returns a dict listing the events that fired this tick:
            {"events": [{"exchange": "nse", "event_type": "close", ...}, ...]}

        Designed to be called once per ~30 s by ``_task_market_lifecycle``
        in background.py. Exception-safe: a handler that raises is
        logged + counted; other handlers in the same event still run,
        and the per-event audit row records ``handlers_failed > 0``.
        """
        await self._hydrate_from_audit()

        now_ist = timestamp_indian()

        # No calendar-date-rollover reset here by design (2026-10-20 fix) —
        # resetting `_settled_fired` on a bare midnight date flip caused
        # `close_settled` to fire a SECOND time immediately after midnight
        # for every exchange that was already closed (and had already
        # settled) well before midnight, since `_last_close_at` is left
        # untouched across rollover and the settled-offset window
        # (`now_ist >= last_close + offset`) is trivially satisfied the
        # instant the flag is cleared. That double-fire wrote a second,
        # spuriously-dated `daily_book` snapshot row every single night
        # (confirmed: 115/115 positions+holdings rows corrupted on
        # 2026-10-20), silently masked on ordinary days only because the
        # 08:00 IST repair job ran before anyone looked. The ONLY correct
        # re-arm point for `_settled_fired` is the open-transition reset
        # below (`<exch>:open`) — an exchange that reopens tomorrow clears
        # its own flag then, exactly once, tied to a REAL state transition
        # rather than the wall clock rolling over a date boundary.
        fired: list[dict] = []
        exchanges = _enumerate_exchanges(today=now_ist.date())

        # Pre-warm the special-sessions cache for every exchange THIS poll
        # cycle will check, BEFORE the per-exchange _exchange_is_open() loop
        # below (2026-10-20 fix). `poll()` runs on the main event loop
        # (`_task_market_lifecycle` -> `asyncio.create_task` -> `await
        # market_lifecycle.poll()` — confirmed via background.py), so a
        # cold `_SPECIAL_SESSION_CACHE` hit from `_exchange_is_open()`'s
        # sync `fetch_special_sessions()` call trips the exact same
        # main-loop self-deadlock guard documented in
        # `broker_apis.py:fetch_special_sessions`'s own docstring, and
        # silently fails open to `[]`. A DB-confirmed "MCX evening fully
        # closed" special-session row would then be invisible HERE,
        # letting the blanket `evening_open_on_holidays` default read MCX
        # as open and fire a spurious `mcx:open` -> `close_settled` ->
        # `daily_book` snapshot-write cycle — this is the exact mechanism
        # the 2026-10-20 prev_close-corruption incident was about, so
        # closing this gap is the highest-priority of the related fixes.
        # Calls `fetch_special_sessions_async(segment["exchange"])` DIRECTLY
        # (option (b), not `agent_engine._prewarm_special_sessions_for_
        # exchange` — deliberately, found during review) — that helper
        # resolves its input through `_segment_for_exchange()` +
        # `holiday_exchange`, which is correct for ticket/basket/chase
        # (where the input is a trading-symbol exchange like NFO/BFO/CDS
        # that must map DOWN to a holiday calendar). It is wrong here:
        # `_exchange_is_open()` below calls
        # `fetch_special_sessions(segment["exchange"])` with the RAW
        # per-exchange key `_enumerate_exchanges()` assigned (`"CDS"` for
        # the synthesized cds entry, which does NOT equal equity's own
        # `holiday_exchange` of `"NSE"`) — going through the helper would
        # warm the `"NSE"` cache key while `_exchange_is_open` later reads
        # the `"CDS"` key, leaving CDS cold despite the prewarm. Calling
        # `fetch_special_sessions_async` directly with the same raw
        # `segment["exchange"]` value guarantees the warmed key always
        # matches the key `_exchange_is_open` will look up. No
        # `run_on_main_loop` hop in this function either way, so there is
        # no deadlock risk from this async context. It already swallows
        # and logs its own failures internally (never raises), so no
        # wrapper is needed here.
        from backend.brokers.broker_apis import fetch_special_sessions_async
        for segment in exchanges.values():
            await fetch_special_sessions_async(segment.get("calendar", segment["exchange"]))

        for exch_lower, segment in exchanges.items():
            # Resolve current open-state for this exchange via the
            # canonical is_market_open() helper. Holidays come from
            # cached fetch_holidays(); call is cheap (in-process LRU
            # keyed on (exchange, date)).
            try:
                is_open_now = _exchange_is_open(segment, now_ist)
            except Exception as e:
                logger.warning(
                    f"market_lifecycle: state probe failed for {exch_lower}: {e}"
                )
                continue

            # #172: an exchange seen open was not closed across the restart, so
            # its coming close is a live one. Hydration flags every exchange with
            # an unmatched "open"; a mid-session restart must not keep the flag.
            if is_open_now:
                self._replay_close.discard(exch_lower)

            prev_open = self._open_state.get(exch_lower)
            # Cold start — first poll seeds state without firing a
            # transition (otherwise every reboot would falsely emit
            # `:open` mid-session or `:close` overnight).
            if prev_open is None:
                self._open_state[exch_lower] = is_open_now
                self._settled_fired.setdefault(exch_lower, False)
                self._last_close_at.setdefault(exch_lower, None)
                continue

            # ── Open transition ──────────────────────────────────────
            if is_open_now and not prev_open:
                self._open_state[exch_lower] = True
                self._settled_fired[exch_lower] = False
                event_key = f"{exch_lower}:open"
                ran, failed = await self._dispatch(event_key, exch_lower, "open")
                fired.append({
                    "exchange":       exch_lower,
                    "event_type":     "open",
                    "handlers_run":   ran,
                    "handlers_failed": failed,
                })

            # ── Close transition ─────────────────────────────────────
            elif (not is_open_now) and prev_open:
                self._open_state[exch_lower] = False
                if drop_ended_session_replay(self, exch_lower, now_ist):
                    continue
                self._last_close_at[exch_lower] = now_ist
                # Start a fresh settle cycle for THIS close (2026-10-20
                # fix). Without this, a restart-hydration-seeded
                # `_settled_fired=True` from the PRIOR close cycle (see
                # `_hydrate_from_audit`) can survive through a cold start
                # that never fires an open transition (the exchange was
                # already open when the process came up), silently
                # suppressing close_settled for every close for the rest
                # of that process's lifetime. Safe — unlike the deleted
                # date-rollover reset (D1a), this only resets on a REAL
                # open→closed state transition, which happens at most
                # once per close episode by construction (the same
                # moment `_last_close_at` is set fresh above).
                self._settled_fired[exch_lower] = False
                event_key = f"{exch_lower}:close"
                ran, failed = await self._dispatch(event_key, exch_lower, "close")
                fired.append({
                    "exchange":       exch_lower,
                    "event_type":     "close",
                    "handlers_run":   ran,
                    "handlers_failed": failed,
                })

            # ── Settled-close window ─────────────────────────────────
            # Fire ONCE per close, `_settled_offset` minutes after the
            # close timestamp. The `not is_open_now` guard prevents the
            # event firing again after the next session's `open`.
            #
            # Belt-and-suspenders — if a segment defined multiple sessions
            # (currently unused, but shape supports it) OR the exchange
            # reopens via the ``evening_open_on_holidays`` rule inside the
            # settled window, skip the `close_settled` event entirely.
            # Firing during a live session would let the snapshot handler
            # capture mid-session LTPs as "settled close" values, which
            # poisons the close-override path in positions.py.
            if not is_open_now and not self._settled_fired.get(exch_lower, False):
                last_close = self._last_close_at.get(exch_lower)
                if last_close is not None:
                    # #164: the settle rewrites the close's own session rows.
                    if _missed_session(last_close):
                        self._settled_fired[exch_lower] = True
                        self._replay_close.discard(exch_lower)
                        logger.warning(
                            f"market_lifecycle: skipping {exch_lower}:close_settled "
                            "— the close's session has ended"
                        )
                    elif now_ist >= _settle_due(last_close):
                        # Re-probe right now — if the exchange has reopened
                        # (evening session on a holiday) skip the settled
                        # event; it will not fire again this close cycle.
                        try:
                            reopened = _exchange_is_open(segment, now_ist)
                        except Exception:
                            reopened = False
                        if reopened:
                            logger.info(
                                f"market_lifecycle: skipping {exch_lower}:close_settled "
                                "— exchange has reopened (evening session on holiday?)"
                            )
                            # Not marked fired (GAP-49): the reopened session's own
                            # close restarts the settle cycle, and a one-probe flicker
                            # must not suppress this close's settle for good.
                        else:
                            self._settled_fired[exch_lower] = True
                            event_key = f"{exch_lower}:close_settled"
                            ran, failed = await self._dispatch(
                                event_key, exch_lower, "close_settled",
                            )
                            self._replay_close.discard(exch_lower)
                            fired.append({
                                "exchange":       exch_lower,
                                "event_type":     "close_settled",
                                "handlers_run":   ran,
                                "handlers_failed": failed,
                            })

        # Persist audit rows (one per event fired). Fire-and-forget — a
        # DB outage must not stall the poll loop.
        if fired:
            spawn_retained(_persist_audit_rows(fired, now_ist))

        return {"events": fired}

    async def _dispatch(
        self, event_key: str, exchange: str, event_type: str,
    ) -> tuple[int, int]:
        """Run all handlers for ``event_key``. Returns (ran, failed)."""
        cbs = list(self._callbacks.get(event_key, []))
        if not cbs:
            return 0, 0
        ran = 0
        failed = 0
        for cb in cbs:
            try:
                await cb(exchange, event_type)
                ran += 1
            except Exception as e:
                failed += 1
                ran += 1
                logger.error(
                    f"market_lifecycle: handler {cb!r} for {event_key} "
                    f"raised: {e}"
                )
        logger.info(
            f"market_lifecycle: dispatched {event_key} — "
            f"ran={ran} failed={failed}"
        )
        return ran, failed

    async def _hydrate_from_audit(self) -> None:
        """Restore ``_last_close_at`` / ``_settled_fired`` from
        ``MarketLifecycleEvent`` rows on process restart (one-shot,
        guarded by ``self._hydrated``, called from inside ``poll()``).

        Mirrors ``agent_engine.py``'s ``_v2_hydrate_latch()`` pattern: a
        pure, unit-testable replay helper (``_hydrate_lifecycle_from_rows``)
        plus a thin DB-querying async wrapper that applies the one
        time-dependent decision (see below) and installs the result.

        Without this, a restart landing inside ``[last_close, last_close +
        settled_offset)`` loses the in-memory ``_last_close_at`` entirely
        — a cold ``None`` — and the ``close_settled`` event for that close
        episode can silently never fire at all (a missed fire; the
        mirror-image risk of the double-fire D1a fixes).

        Lookback window is 26h (wide enough to cover MCX's 23:30 close
        plus a generously-raised settled_offset — the module's own
        constant doc notes 45 min is still a valid operator value — plus
        margin), NOT a bare "today's IST calendar date" bound, which
        would wrongly exclude a close fired late on the PRIOR calendar
        day for a cycle that is still open right now (e.g. a restart at
        00:10 IST recovering a 23:30 MCX close).

        Must-not-retroactively-fire rule: if the settled window has
        ALREADY elapsed by the time hydration runs (restart happened a
        long time after the close, and no ``close_settled`` row was ever
        recorded — e.g. the process crashed before it could fire), this
        marks that exchange as settled anyway rather than letting the
        very next ``poll()`` fire a stale snapshot write hours/days late.
        This matches the EXISTING cold-boot philosophy for the
        un-hydrated case (see ``_last_close_at``'s own docstring: "the
        settled event will not fire spuriously on a fresh boot after the
        close time has already elapsed") — hydration must not introduce
        a NEW way to fire late that didn't exist before this method did.
        """
        if self._hydrated:
            return
        self._hydrated = True
        try:
            from backend.api.database import async_session
            from backend.api.models import MarketLifecycleEvent
            from sqlalchemy import select as _select

            now_ist = timestamp_indian()
            lookback = now_ist - timedelta(hours=26)
            async with async_session() as session:
                result = await session.execute(
                    _select(
                        MarketLifecycleEvent.exchange,
                        MarketLifecycleEvent.event_type,
                        MarketLifecycleEvent.fired_at,
                    )
                    .where(MarketLifecycleEvent.fired_at >= lookback)
                    .where(MarketLifecycleEvent.event_type.in_(
                        ("open", "close", "close_settled")))
                    .order_by(MarketLifecycleEvent.fired_at.asc())
                )
                rows = result.all()
            last_close, settled, open_pending = _hydrate_lifecycle_from_rows(rows)

            offset = timedelta(minutes=_settled_offset_minutes())
            for exch, ts in last_close.items():
                if settled.get(exch):
                    continue
                if now_ist >= ts + offset:
                    # Window already elapsed with no recorded fire —
                    # treat as handled, never fire retroactively.
                    settled[exch] = True

            for exch, ts in last_close.items():
                self._last_close_at[exch] = ts
            for exch, flag in settled.items():
                self._settled_fired[exch] = flag

            # P1-A companion fix (2026-11-29 audit): an exchange whose last
            # recorded transition in the lookback window was "open" with NO
            # subsequent "close" row (process crashed mid-close-handler, or
            # the close transition was simply never observed across the
            # restart gap at all) must NOT be treated as "already closed,
            # nothing to do" — that silently loses the whole close/
            # close_settled episode (and the EOD snapshot write the default
            # handlers trigger from it) for the rest of this process's
            # lifetime, since `_last_close_at[exch]` is never set and the
            # settled-window check requires it.
            #
            # Fix: seed `_open_state[exch] = True` so the VERY NEXT poll()
            # tick runs through the EXISTING, already-tested transition-
            # detection code path (the `elif (not is_open_now) and
            # prev_open:` branch below) instead of the cold-start branch
            # (`prev_open is None`), which seeds silently with no event.
            # If the exchange is genuinely still open right now, this is a
            # correct no-op (`is_open_now == prev_open == True`, matching
            # today's existing cold-start outcome exactly). If it's
            # genuinely closed, the real close transition fires exactly
            # once — writing `_last_close_at = now_ist` (the recovery
            # instant, not the lost original close time) and resetting
            # `_settled_fired[exch] = False` via the SAME code the close
            # branch already runs on every ordinary close — so the
            # close_settled window proceeds on schedule from here, and no
            # second, independent close-detection path is introduced.
            #
            # Naturally bounded, with no extra cutoff needed: (a) the 26h
            # SQL lookback above already excludes anything older; (b) once
            # the NEXT session's real open has already happened by the time
            # this poll runs, `is_open_now` is already True too, so this
            # seeds a correct no-op rather than a stale/duplicate fire —
            # no close is replayed for that narrower gap. A restart past the
            # session reset drops the replay too (#164,
            # `drop_ended_session_replay`). This fix does NOT
            # touch `_settled_fired`'s reset semantics at all (still reset
            # ONLY by a genuine open/close transition — 2026-10-20's fix is
            # unaffected), so it cannot reopen the close_settled double-fire
            # incident.
            self._replay_opened_at = {e.lower(): ts for e, t, ts in rows if t == "open"}
            for exch in open_pending:
                self._open_state[exch] = True
                self._replay_close.add(exch.lower())

            if last_close or settled or open_pending:
                logger.info(
                    "market_lifecycle: hydrated from audit — "
                    "last_close_at=%s settled_fired=%s open_pending=%s",
                    {k: v.isoformat() for k, v in last_close.items()}, settled,
                    sorted(open_pending),
                )
        except Exception as e:
            logger.warning(
                f"market_lifecycle: audit hydration failed (starting cold): {e}"
            )

    def is_replay_close(self, exchange: str) -> bool:
        """True while *exchange*'s close episode is a restart replay."""
        return exchange.lower() in self._replay_close

    # ------------------------------------------------------------------
    # Testing helpers
    # ------------------------------------------------------------------

    def _reset_for_test(self) -> None:
        """Wipe state — test fixtures use this between cases."""
        self._open_state.clear()
        self._last_close_at.clear()
        self._settled_fired.clear()
        self._replay_close.clear()
        self._replay_opened_at.clear()
        self._callbacks.clear()
        self._hydrated = False


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _settled_offset_minutes() -> int:
    """Operator-tunable settled-close offset. Default 15 min.

    Reads `market_lifecycle.settled_offset_min` from /admin/settings if
    present, otherwise the in-code default. Re-read per poll so a
    settings change lands without restart.
    """
    try:
        from backend.shared.helpers.settings import get_int
        return int(get_int(
            "market_lifecycle.settled_offset_min",
            _DEFAULT_SETTLED_OFFSET_MIN,
        ))
    except Exception:
        return _DEFAULT_SETTLED_OFFSET_MIN


def _settle_due(last_close: datetime) -> datetime:
    """When `close_settled` fires. A close replayed just before the session reset
    settles at once: at T+offset it would write the next session (#164). The
    close was long past then, so the broker's adjusted close is already out."""
    due = last_close + timedelta(minutes=_settled_offset_minutes())
    if session_date_of(due + timedelta(minutes=2)) != session_date_of(last_close):
        return last_close
    return due


def _missed_session(last_close: datetime) -> bool:
    return session_date_of(timestamp_indian()) != session_date_of(last_close)


def _parse_time(t: str) -> dtime:
    """`'09:15' -> dtime(9, 15)`. Defensive: malformed strings fall through
    to a wide-open default so the lifecycle never crashes on bad YAML."""
    try:
        h, m = (int(x) for x in str(t).split(":", 1))
        return dtime(h, m)
    except Exception:
        return _mt.NSE_OPEN


def _enumerate_exchanges(today=None) -> dict[str, dict]:
    """Read market_segments from config and return the per-exchange
    segment dict keyed by lower-case exchange name.

    market_segments maps segment-name -> config. We invert this to
    exchange-name -> config, so the lifecycle tracks `nse` / `mcx` /
    `cds` independently. The `holiday_exchange` value is the canonical
    exchange identifier.

    Each per-exchange entry carries:
      • name                   — segment key from yaml
      • exchange               — upper-case exchange name (NSE/MCX/CDS)
      • sessions               — list[{start: dtime, end: dtime}] from yaml,
                                 routed through `resolve_dst_aware_sessions()`
                                 so MCX's evening close reflects the real
                                 US-DST-aware non-agri close time for *today*
                                 (23:30 in-DST / 23:55 winter), never the
                                 static YAML literal alone. Falls back to a
                                 single [(hours_start, hours_end)] entry when
                                 the yaml still uses the legacy shape.
      • hours_start / hours_end — first session bookends. Kept because
                                 `_task_market_lifecycle` derives its poll
                                 cadence from the earliest / latest window.
      • evening_open_on_holidays — MCX-style rule (calendar-closed day
                                 with 17:00+ evening session).

    2026-11-26 fix (live incident, same night as the DST-close-time work
    landed): this function used to read `seg_cfg.get("sessions")` raw,
    bypassing `resolve_dst_aware_sessions()` entirely — the one SSOT every
    other YAML-session reader (`_segment_is_open()`, `_ae_segment_flags()`)
    already routes through. On the first winter night after that fix shipped,
    this module's own `close`/`close_settled` transition fired at the STATIC
    23:30 IST boundary while the real MCX close was 23:55 — 24 minutes early,
    while the market was still genuinely open. The (correctly DST-aware)
    `_exchange_clock.is_exchange_open("MCX")` check inside
    `daily_snapshot.py`'s EOD writer then (correctly, by its own design)
    detected the market as still open and nulled out `ltp`/`day_pnl` for the
    whole batch to avoid polluting the EOD snapshot with a partial-day value.
    The closed-hours `latest_batch` selector's `ltp IS NOT NULL AND ltp > 0`
    filter then skipped that entire all-NULL batch and silently served the
    PRIOR day's snapshot instead — reproducing the stale-Day-P&L symptom even
    though the underlying data-freshness invariant elsewhere was fine. `today`
    is accepted as a parameter (not re-derived internally) so `poll()` can
    pass the exact IST date it already resolved for this tick, keeping the
    close-detection and the rest of the tick's logic anchored to one date
    even right at a midnight boundary.
    """
    if today is None:
        today = timestamp_indian().date()
    raw = config.get("market_segments", {}) or {}
    out: dict[str, dict] = {}
    for seg_name, seg_cfg in raw.items():
        exch = (seg_cfg or {}).get("holiday_exchange", "NSE")
        sessions_raw = resolve_dst_aware_sessions(seg_cfg, today)
        parsed_sessions: list[dict] = []
        if sessions_raw:
            for s in sessions_raw:
                try:
                    parsed_sessions.append({
                        "start": _parse_time(s.get("start", _mt.NSE_OPEN_STR)),
                        "end":   _parse_time(s.get("end",   _mt.NSE_CLOSE_STR)),
                    })
                except Exception:
                    continue
        if not parsed_sessions:
            _hs, _he = _mt.segment_hours(seg_cfg)
            parsed_sessions = [{"start": _hs, "end": _he}]
        first_start = parsed_sessions[0]["start"]
        last_end    = parsed_sessions[-1]["end"]
        out[exch.lower()] = {
            "name":             seg_name,
            "exchange":         exch,
            "sessions":         parsed_sessions,
            "hours_start":      first_start,
            "hours_end":        last_end,
            "evening_open_on_holidays": bool(
                (seg_cfg or {}).get("evening_open_on_holidays", False)
            ),
        }
    # CDS is a distinct lifecycle exchange on the currency window
    # (`currency_hours`, 09:00-17:00); falls back to equity hours (GAP-17).
    if "nse" in out and "cds" not in out:
        out["cds"] = currency_segment(out["nse"], config.get("currency_hours"))
    # #140: F&O closes after cash, so `nfo:close_settled` rewrites the EOD rows.
    fo_cfg = config.get("derivatives_hours")
    if "nse" in out and fo_cfg:
        out["nfo"] = {**currency_segment(out["nse"], fo_cfg, "derivatives", "NFO"),
                      "calendar": "NSE"}  # holidays and special sessions are NSE's
    return out


from backend.api.algo.market_lifecycle_hydrate import _hydrate_lifecycle_from_rows, drop_ended_session_replay  # noqa: E402,F401


def _exchange_is_open(segment: dict, now_ist: datetime) -> bool:
    """Per-exchange open verdict using the canonical is_market_open().

    Holiday set comes from broker_apis.fetch_holidays() — same cache
    that the existing `_task_close` uses, so no extra API quota. On
    fetch failure we fall back to an empty holiday set (open on
    holidays — better than spurious-closed transitions).

    Passes the session list + evening-open flag through so a single MCX
    holiday-evening reopen (calendar-closed day, ``now.time() >= 17:00``)
    is detected correctly.
    """
    calendar = segment.get("calendar", segment["exchange"])
    try:
        from backend.brokers.broker_apis import fetch_holidays
        h_set = fetch_holidays(calendar)
    except Exception:
        h_set = set()
    try:
        from backend.brokers.broker_apis import fetch_special_sessions
        special = fetch_special_sessions(calendar)
    except Exception:
        special = []
    sessions_config = [
        {"start": f"{w['start'].hour:02d}:{w['start'].minute:02d}",
         "end":   f"{w['end'].hour:02d}:{w['end'].minute:02d}"}
        for w in segment.get("sessions", [])
    ] or None
    from backend.api.helpers.market_status_resolver import rule_override
    hit = rule_override(  # #142: schedule date row first
        now_ist.date(), segment["exchange"], {
            "holiday_exchange": segment["exchange"],
            "sessions": sessions_config or [
                {"start": _mt.hhmm(segment["hours_start"]), "end": _mt.hhmm(segment["hours_end"])}],
        }, holidays=h_set, special=special)
    if hit is not None:
        return hit.open_at(now_ist.time())
    return is_market_open(
        now_ist,
        h_set,
        market_start=segment["hours_start"],
        market_end=segment["hours_end"],
        exchange=segment["exchange"],
        sessions=sessions_config,
        evening_open_on_holidays=segment.get("evening_open_on_holidays", False),
        special_sessions=special,
    )


async def _persist_audit_rows(events: list[dict], now_ist: datetime) -> None:
    """Append one row per fired event to ``market_lifecycle_events``.

    Fire-and-forget. A DB outage logs and drops — the audit table is
    informational; missing rows do not block the lifecycle dispatch.
    """
    try:
        from backend.api.database import async_session
        from backend.api.models import MarketLifecycleEvent
    except Exception as e:
        logger.warning(f"market_lifecycle: audit imports unavailable: {e}")
        return
    try:
        async with async_session() as s:
            for ev in events:
                row = MarketLifecycleEvent(
                    exchange=ev["exchange"],
                    event_type=ev["event_type"],
                    handlers_run=int(ev.get("handlers_run", 0)),
                    handlers_failed=int(ev.get("handlers_failed", 0)),
                )
                s.add(row)
            await s.commit()
    except Exception as e:
        logger.warning(f"market_lifecycle: audit row persist failed: {e}")


# ---------------------------------------------------------------------------
# Singleton handle
# ---------------------------------------------------------------------------

market_lifecycle = MarketLifecycle()
