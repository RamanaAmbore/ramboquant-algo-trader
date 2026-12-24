"""
ReplayDriver — feeds historical Kite OHLCV candles through the agent engine
at an accelerated playback rate.

Follows the SimDriver singleton pattern: one replay per process, branch-gated
via is_enabled('replay'), auto-stops after a configurable wall-clock limit.

The replay flow:
  1. start() — fetches all historical data up-front (one kite.historical_data
     call per symbol), builds the per-symbol candle lists, initialises the
     PaperTradeEngine fed by HistoricalQuoteSource.
  2. _run_loop() — advances one candle per tick, updates the quote source,
     builds a context dict, calls run_cycle(). Pauses rate_ms between ticks.
  3. Results accumulate in _results (agent fires + paper orders).
  4. stop() — cancels the loop, returns results.
"""

from __future__ import annotations

import asyncio
from collections import deque
from datetime import date, datetime, timedelta
from typing import Any, Optional

from backend.shared.exchanges import token_lookup_order
from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger(__name__)

TICK_LOG_LIMIT = 200
PRICE_HISTORY_LIMIT = 600

# Sprint 28 — mirrors `mode_session_summary._FLAT_QTY_EPSILON` /
# `_SCRATCH_EPSILON`. Duplicated rather than imported to keep this
# module's own incremental fill-tracking free of a cross-module import
# at class-definition time (the mirrored comparison-rule convention
# `paper.py` already documents for its own epsilon duplication).
_REPLAY_FLAT_QTY_EPSILON = 1e-6


def _replay_now_from_ts(ts: str | None) -> datetime:
    """Parse a replay tick's stringified candle timestamp into an aware
    IST ``datetime`` for ``ctx["now"]`` (Sprint 11, Bug 1).

    ``ts`` is built in ``_apply_next_tick()`` from a historical candle's
    own ``date`` field — already a real ``datetime`` by the time it
    reaches here. Confirmed on both paths this driver can run under: the
    in-process Kite adapter parses Kite's raw string via
    ``dateutil.parser.parse()`` (kiteconnect/connect.py), and
    ``RemoteBroker.historical_data()`` (conn_service mode, prod default)
    re-parses the wire string back into a ``datetime`` before returning
    (``backend/brokers/client/remote_broker.py``) — so ``candle["date"]``
    is never a bare string on either path. ``_apply_next_tick()`` then
    stringifies it via ``str(candle_ts)``.

    ``datetime.fromisoformat()`` round-trips that string back into an
    aware datetime: confirmed directly against ``"YYYY-MM-DD
    HH:MM:SS+05:30"`` (``str()`` on an aware datetime), the ``"T"``-
    separated equivalent, and a 4-digit-offset variant — Python's
    ``fromisoformat()`` (3.11+) accepts all three. A parsed result with
    no tzinfo (shouldn't occur for a real Kite candle, kept defensive) is
    interpreted as IST wall-clock time, never UTC — the same convention
    ``payoff_clip._coerce_aware_ist()`` uses for a naive datetime
    elsewhere in this codebase. An already-aware result is normalised to
    ``INDIAN_TIMEZONE`` via ``.astimezone()`` so every ``now`` this driver
    hands to ``run_cycle()`` carries one consistent tzinfo type.

    ``agent_engine.run_cycle()`` and several grammar resolvers it calls
    (``now.date()`` / ``now.time()``, no naive-safety guard) would crash
    on a naive value reaching deep call sites, so a malformed/missing/
    unparseable ``ts`` falls back to the real current IST time via
    ``timestamp_indian()`` — never a naive ``datetime.now()``.
    """
    from backend.shared.helpers.date_time_utils import (
        INDIAN_TIMEZONE, timestamp_indian,
    )
    if ts:
        try:
            parsed = datetime.fromisoformat(ts)
        except ValueError:
            parsed = None
        if parsed is not None:
            if parsed.tzinfo is None:
                return parsed.replace(tzinfo=INDIAN_TIMEZONE)
            return parsed.astimezone(INDIAN_TIMEZONE)
    return timestamp_indian()


class ReplayDriver:
    """Module-level singleton — one replay per process."""

    def __init__(self) -> None:
        self.active: bool = False
        self.started_at: Optional[str] = None
        self.tick_index: int = 0
        self.total_ticks: int = 0
        self.rate_ms: int = 100
        self.date_from: Optional[date] = None
        self.date_to: Optional[date] = None
        self.interval: str = "5minute"
        self.agent_ids: Optional[list[int]] = None

        # Per-symbol candle lists: {symbol: [candle_dict, ...]}
        self._candles: dict[str, list[dict]] = {}
        # Current candle index per symbol
        self._candle_idx: dict[str, int] = {}
        # Instrument token cache: {symbol: int}
        self._instrument_tokens: dict[str, int] = {}

        # Results
        self._results: list[dict] = []
        self._tick_log: deque = deque(maxlen=TICK_LOG_LIMIT)
        self._price_history: dict[str, deque] = {}

        # Sprint 28 — incremental, in-memory REALIZED-P&L tracker fed by
        # `record_replay_fill()`, called from `actions_sim.py:
        # _replay_paper_trade()` on every FILLED replay fill. Replay has
        # no live positions book (see this class's own docstring), so
        # unlike sim's `_pnl_history` (total P&L including open
        # positions), this is a running total of REALIZED P&L from
        # CLOSED trade cycles only — the same per-symbol flat-trade
        # bucket math `mode_session_summary._gross_pnl_from_fill_rows()`
        # already uses, kept incrementally here instead of re-querying
        # the DB on every tick (which would be a real perf regression
        # for a replay with hundreds/thousands of ticks).
        self._replay_symbol_buckets: dict[str, dict[str, float]] = {}
        self._replay_cumulative_pnl: float = 0.0
        # `(tick_index, cumulative_realized_pnl)` pairs, sampled once per
        # tick in `_apply_next_tick()`. Feeds `compute_session_summary()`'s
        # `max_drawdown` via `_rd_release_own_session()`. In-memory/
        # instance-scoped only — not persisted (Sprint 29's job).
        self._replay_pnl_history: list[tuple[int, float]] = []

        # Engine
        self._paper = None
        self._quote_source = None
        self._loop_task: Optional[asyncio.Task] = None

        # Sprint 14 (D3) — system-wide sim/replay session-ownership lock.
        # The exact raw JSON string `acquire_mode_session()` wrote when
        # THIS driver last acquired it. `None` when no session is held.
        # Released via an exact-match CAS
        # (`release_mode_session(expected_value=...)`), never a bare
        # mode-match release, so a stop() racing a brand-new acquire from
        # a different caller can never clear the wrong session.
        self._session_value: Optional[str] = None

    async def _rd_acquire_session_or_raise(
        self, user: "str | None", role: "str | None", *, force: bool,
        params: "dict | None" = None,
    ) -> None:
        """Acquire the system-wide sim/replay session lock for
        mode='replay'. Lets `ModeSessionConflict` propagate — the route
        layer maps it to HTTP 409.

        Sprint 22b — `params` (default `None`, additive) is forwarded to
        `acquire_mode_session()` for durable storage on the new
        `ModeSession.start_params` column, so this replay session can be
        re-run later via `POST /api/admin/execution/sessions/{id}/
        replay`.

        G3 (audit iteration 2) — before acquiring, confirm-stops a
        same-owner (or forced) opposite `sim` driver via `execution.
        ensure_opposite_driver_stopped()` — see that function's own
        docstring for the full defect and fix. A conflict from a
        DIFFERENT, non-forcing owner still raises `ModeSessionConflict`
        here, exactly as before this fix — unchanged."""
        from backend.api.routes.execution import (
            acquire_mode_session, ensure_opposite_driver_stopped,
        )
        await ensure_opposite_driver_stopped("replay", user, role, force)
        session = await acquire_mode_session(
            user, role, "replay", force=force, params=params,
        )
        self._session_value = session.get("_raw_value")

    async def _rd_release_own_session(self) -> None:
        """Best-effort release of a session THIS driver holds. Never
        raises.

        Sprint 27 — this is the ONE place a replay run genuinely "ends":
        both `stop()` (operator-initiated) and `_run_loop()`'s own
        `finally:` block (natural completion / auto-stop) funnel through
        here (idempotent — `self._session_value is None` short-circuits
        whichever of the two runs second). So this is also the single
        place the end-of-run `ModeSession.summary` is computed —
        satisfying "never compute it twice or in two different places"
        without duplicating the summary call at both of replay's own
        end-of-run sites.

        Replay tracks no live positions book (see `actions_sim.py:
        _replay_paper_trade()`'s own docstring — every `AlgoOrder(mode=
        'replay')` row lands immediately in a terminal status with no
        fill lifecycle), so `positions_rows` is omitted (`None`) — the
        shared function then derives gross P&L from the `AlgoOrder(mode=
        'replay')` FILL rows themselves. See `mode_session_summary.py`'s
        own docstring for the full rationale.

        Audit-1/F3/P2-5 — when this release GENUINELY clears the
        system-wide session lock (never on a no-op, e.g. a forced
        takeover already overwrote the row before this call ran), also
        resets `execution.dev_active` back to `False` via `execution.
        _restore_dev_active_after_session_end()` — mirrors `SimDriver.
        _sd_release_own_session()`'s own identical fix.
        """
        if self._session_value is None:
            return
        from backend.api.routes.execution import (
            _restore_dev_active_after_session_end, release_mode_session,
        )
        from backend.api.algo.mode_session_summary import compute_session_summary

        value = self._session_value
        self._session_value = None

        # `self.started_at` is a plain ISO string (`datetime.now().
        # isoformat(timespec="seconds")`, set in `start()`) — parsed back
        # into a `datetime` here, matching `SimDriver.iteration_started_at`'s
        # own shape (`datetime.now()`, naive local time) so the two
        # drivers feed the shared function the identical kind of value.
        session_started_at = None
        if self.started_at:
            try:
                session_started_at = datetime.fromisoformat(self.started_at)
            except (TypeError, ValueError) as e:
                logger.warning(
                    f"[REPLAY] could not parse started_at={self.started_at!r} "
                    f"for session summary: {e}"
                )

        try:
            summary = await compute_session_summary(
                mode="replay",
                session_started_at=session_started_at,
                tick_index=self.tick_index,
                pnl_history=self._replay_pnl_history,
                price_history=self._rd_benchmark_price_series(),
            )
        except Exception as e:
            logger.warning(f"[REPLAY] session summary computation failed: {e}")
            summary = {"error": str(e)}

        released = False
        try:
            released = await release_mode_session(
                expected_value=value, mode="replay", summary=summary,
            )
        except Exception as e:
            logger.error(f"[REPLAY] session release failed: {e}")
        if released is True:
            await _restore_dev_active_after_session_end()

    async def start(
        self,
        symbols: list[str],
        date_from: date,
        date_to: date,
        interval: str = "5minute",
        rate_ms: int = 100,
        agent_ids: Optional[list[int]] = None,
        spread_pct: float = 0.10,
        *,
        force: bool = False,
        user: "str | None" = None,
        role: "str | None" = None,
    ) -> dict:
        """
        Fetch historical data and kick off the replay loop.
        Raises on bad input or if already active.

        Sprint 14 (D3) — acquires the system-wide sim/replay
        session-ownership lock before mutating any state, raising
        `ModeSessionConflict` (propagated as-is) when another sim/replay
        session is already active, unless `force=True` and
        `role in execution._FORCE_ROLES` (`admin` or `designated`).
        """
        from backend.shared.helpers.utils import is_enabled, is_prod_branch

        # Sprint 7 (D6): refused on prod in CODE, before the capability
        # flag is even consulted — same rationale as
        # `backend.api.algo.sim.driver.assert_enabled()`: a capability
        # flag can be overridden by a settings-DB row or fail to reach
        # the live server because deploy.sh merges the server's prior
        # `cap_in_prod` dict over the repo's own YAML on every deploy.
        if is_prod_branch():
            raise RuntimeError(
                "Replay is prod-disabled — sim/replay run on dev only "
                "(Sprint 7, D6)."
            )

        if not is_enabled("replay"):
            from backend.shared.helpers.utils import resolved_deploy_branch
            branch = resolved_deploy_branch()
            section = "cap_in_prod" if branch == "main" else "cap_in_dev"
            raise RuntimeError(
                f"Replay is disabled. Set {section}.replay: True "
                f"in backend_config.yaml (branch: {branch})."
            )

        if self.active:
            raise RuntimeError("A replay is already running. Stop it first.")

        if not symbols:
            raise ValueError("At least one symbol is required.")

        if date_from > date_to:
            raise ValueError("date_from must be <= date_to.")

        from backend.shared.helpers.settings import get_int
        max_days = get_int("replay.max_days", 60)
        if (date_to - date_from).days > max_days:
            raise ValueError(f"Date range exceeds {max_days} days.")

        # Sprint 22b — every kwarg that describes the replay RUN itself,
        # so it can be re-run later from `ModeSession.start_params`.
        # `date_from`/`date_to` are real `date` objects, not JSON-safe
        # directly — serialized as ISO strings here (matching
        # `ReplayStartRequest`'s own `date.fromisoformat()` convention
        # at the route layer for the reverse direction), reconstructed
        # back into `date` objects by `execution.py:_rs_start_replay()`.
        _start_params = {
            "symbols": symbols,
            "date_from": date_from.isoformat(),
            "date_to": date_to.isoformat(),
            "interval": interval,
            "rate_ms": rate_ms,
            "agent_ids": agent_ids,
            "spread_pct": spread_pct,
        }
        await self._rd_acquire_session_or_raise(
            user, role, force=force, params=_start_params,
        )

        try:
            # Reset state
            self.active = True
            self.started_at = datetime.now().isoformat(timespec="seconds")
            self.tick_index = 0
            self.date_from = date_from
            self.date_to = date_to
            self.interval = interval
            self.rate_ms = max(10, rate_ms)
            self.agent_ids = agent_ids
            self._results = []
            self._tick_log = deque(maxlen=TICK_LOG_LIMIT)
            self._price_history = {}
            self._candles = {}
            self._candle_idx = {}
            # Sprint 28 — fresh incremental P&L tracking for every new run.
            self._replay_symbol_buckets = {}
            self._replay_cumulative_pnl = 0.0
            self._replay_pnl_history = []

            # Fetch historical data
            self._fetch_all_history(symbols, date_from, date_to, interval)

            if not self._candles:
                self.active = False
                raise RuntimeError("No historical data found for the given symbols/dates.")

            # Total ticks = max candle count across symbols
            self.total_ticks = max(len(c) for c in self._candles.values())

            # Initialize quote source and paper engine
            from backend.api.algo.quote.historical import HistoricalQuoteSource
            from backend.api.algo.paper import PaperTradeEngine

            self._quote_source = HistoricalQuoteSource(spread_pct=spread_pct)
            self._paper = PaperTradeEngine(
                quote_source=self._quote_source,
                label="replay",
            )

            # Start the async loop
            try:
                loop = asyncio.get_running_loop()
                self._loop_task = loop.create_task(self._run_loop())
            except RuntimeError:
                pass

            logger.info(
                f"[REPLAY] Started: {len(symbols)} symbols, "
                f"{date_from} → {date_to}, {self.total_ticks} ticks, "
                f"rate={rate_ms}ms, interval={interval}"
            )

            return self.snapshot()
        except Exception:
            # A failure after the session was acquired (no historical
            # data found, etc.) must not leave the system-wide lock held
            # by a run that never actually started.
            await self._rd_release_own_session()
            raise

    async def stop(self) -> dict:
        """Stop the replay and return final results.

        Sprint 14 (D3) — became `async` to release the system-wide
        sim/replay session lock. Idempotent alongside `_run_loop()`'s own
        `finally:` release (natural completion / auto-stop) — whichever
        runs first wins the exact-match CAS, the other is a safe no-op.
        """
        if self._loop_task and not self._loop_task.done():
            self._loop_task.cancel()
        self.active = False
        # Sprint 11, Bug 4 — any paper order still OPEN when the operator
        # stops a replay would otherwise be abandoned forever (same bug
        # class SimDriver already fixed via
        # `_sd_finalize_stale_open_orders()`, sim/driver.py). Guarded on
        # `self._paper` because `__init__` leaves it `None` until
        # `start()` runs, so `stop()` can in principle be called first.
        if self._paper is not None:
            self._finalize_stale_open_orders()
        await self._rd_release_own_session()
        logger.info(f"[REPLAY] Stopped at tick {self.tick_index}/{self.total_ticks}")
        return self.snapshot()

    def _finalize_stale_open_orders(self) -> list[dict]:
        """Force-cancel every paper order still OPEN when the replay
        stops (Sprint 11, Bug 4).

        Mirrors `SimDriver._sd_finalize_stale_open_orders()` exactly —
        reuses `PaperTradeEngine.cancel_paper_order()` (the same
        mechanism the ordinary operator Kill button and the MCP
        cancel_order tool already use) rather than a second, independent
        AlgoOrder-status-transition path. Returns the pre-cancel
        snapshot (not a live re-read), since re-querying
        `open_order_details()` after this runs would report 0.
        """
        stale_open_orders = self._paper.open_order_details()
        for o in stale_open_orders:
            algo_order_id = o.get("algo_order_id")
            if algo_order_id is None:
                continue
            try:
                self._paper.cancel_paper_order(algo_order_id, source="replay_stop")
            except Exception as e:
                logger.warning(
                    f"[REPLAY] could not finalize stale open order "
                    f"{algo_order_id} on stop: {e}"
                )
        return stale_open_orders

    def snapshot(self) -> dict:
        """Current state for the UI."""
        return {
            "active": self.active,
            "started_at": self.started_at,
            "tick_index": self.tick_index,
            "total_ticks": self.total_ticks,
            "rate_ms": self.rate_ms,
            "date_from": str(self.date_from) if self.date_from else None,
            "date_to": str(self.date_to) if self.date_to else None,
            "interval": self.interval,
            "agent_ids": self.agent_ids,
            "symbols": sorted(self._candles.keys()),
            "results_count": len(self._results),
        }

    def results(self) -> list[dict]:
        """Agent fire results from the replay run."""
        return list(self._results)

    # ── Internal ─────────────────────────────────────────────────────

    def _fetch_all_history(
        self,
        symbols: list[str],
        date_from: date,
        date_to: date,
        interval: str,
    ) -> None:
        """Batch-fetch historical candles for all symbols."""
        from backend.brokers.registry import get_market_data_broker

        try:
            broker = get_market_data_broker()
        except Exception as e:
            raise RuntimeError(f"Cannot get price broker: {e}")

        # Resolve instrument tokens
        self._resolve_instruments(symbols, broker)

        for sym in symbols:
            token = self._instrument_tokens.get(sym)
            if token is None:
                logger.warning(f"[REPLAY] No instrument token for {sym}, skipping")
                continue
            try:
                candles = broker.historical_data(
                    instrument_token=token,
                    from_date=date_from,
                    to_date=date_to,
                    interval=interval,
                )
                if candles:
                    self._candles[sym] = candles
                    self._candle_idx[sym] = 0
                    logger.info(f"[REPLAY] {sym}: {len(candles)} candles loaded")
            except Exception as e:
                logger.warning(f"[REPLAY] Failed to fetch history for {sym}: {e}")

    def _resolve_instruments(self, symbols: list[str], broker) -> None:
        """Look up instrument tokens from Kite's instruments dump."""
        try:
            for exchange in token_lookup_order("NFO"):  # NFO first (most F&O symbols), then the rest
                remaining = [s for s in symbols if s not in self._instrument_tokens]
                if not remaining:
                    break
                try:
                    instruments = broker.instruments(exchange)
                except Exception:
                    continue
                inst_map = {i["tradingsymbol"]: i["instrument_token"] for i in instruments}
                for sym in remaining:
                    if sym in inst_map:
                        self._instrument_tokens[sym] = inst_map[sym]
        except Exception as e:
            logger.warning(f"[REPLAY] Instrument resolution failed: {e}")

    async def _run_loop(self) -> None:
        """Advance one candle per tick until done or stopped."""
        from backend.shared.helpers.settings import get_int

        auto_stop_min = get_int("replay.auto_stop_minutes", 30)
        start_time = datetime.now()
        interval_s = self.rate_ms / 1000.0

        try:
            while self.active and self.tick_index < self.total_ticks:
                # Auto-stop guard
                elapsed = (datetime.now() - start_time).total_seconds() / 60.0
                if elapsed > auto_stop_min:
                    logger.warning(f"[REPLAY] Auto-stopped after {auto_stop_min} min")
                    break

                self._apply_next_tick()
                self.tick_index += 1
                await asyncio.sleep(interval_s)

        except asyncio.CancelledError:
            logger.info("[REPLAY] Loop cancelled")
        except Exception as e:
            logger.error(f"[REPLAY] Loop error: {e}")
        finally:
            self.active = False
            # Sprint 14 (D3) — natural completion (ticks exhausted) and
            # the auto-stop `break` above both end the replay WITHOUT
            # going through `stop()`. Release here so a replay that
            # finishes on its own doesn't hold the system-wide lock
            # forever. Idempotent alongside an external `stop()`'s own
            # release (exact-match CAS — whichever runs first wins, the
            # other is a safe no-op since `self._session_value` is
            # cleared by whichever side actually released it).
            try:
                await self._rd_release_own_session()
            except Exception as e:
                logger.error(f"[REPLAY] session release in _run_loop failed: {e}")
            logger.info(
                f"[REPLAY] Complete: {self.tick_index}/{self.total_ticks} ticks, "
                f"{len(self._results)} agent fires"
            )

    def record_replay_fill(
        self, *, symbol: str, side: str, qty: "int | float", price: "int | float",
    ) -> None:
        """Best-effort, in-memory running REALIZED-P&L tracker for one
        replay fill. Called by `actions_sim.py:_replay_paper_trade()`
        immediately after a FILLED `AlgoOrder` row commits — this is
        the ONE notification path from "a fill just landed" to "the
        active replay driver's own running total" (same access pattern
        `actions_sim.py:_replay_active_quote_source()` already uses:
        `get_replay_driver()`, read/mutated directly from a sibling
        module).

        Accumulates a per-symbol buy/sell bucket (same bucket shape
        `mode_session_summary._gross_pnl_from_fill_rows()` builds from a
        batch DB read); the instant a symbol's net quantity returns to
        flat (within `_REPLAY_FLAT_QTY_EPSILON`), that bucket's own
        realized value (`sell_value - buy_value`) is folded into
        `self._replay_cumulative_pnl` and the bucket is RESET — so a
        later re-open/close cycle for the SAME symbol starts its own
        fresh cost basis rather than silently reusing stale buy/sell
        totals from a prior, already-closed cycle.

        Never raises — a malformed/zero/negative input is silently
        skipped (same discipline `_gross_pnl_from_fill_rows()`'s own
        per-row skip branches use), since a tracking failure here must
        never block the AlgoOrder write that already succeeded.
        """
        try:
            side_u = str(side or "").upper()
            qty_f = float(qty)
            price_f = float(price)
        except (TypeError, ValueError):
            return
        if qty_f <= 0 or price_f <= 0 or side_u not in ("BUY", "SELL"):
            return

        bucket = self._replay_symbol_buckets.setdefault(symbol, {
            "buy_qty": 0.0, "sell_qty": 0.0, "buy_value": 0.0, "sell_value": 0.0,
        })
        value = qty_f * price_f
        if side_u == "BUY":
            bucket["buy_qty"] += qty_f
            bucket["buy_value"] += value
        else:
            bucket["sell_qty"] += qty_f
            bucket["sell_value"] += value

        net_qty = bucket["buy_qty"] - bucket["sell_qty"]
        if abs(net_qty) <= _REPLAY_FLAT_QTY_EPSILON:
            self._replay_cumulative_pnl += bucket["sell_value"] - bucket["buy_value"]
            self._replay_symbol_buckets[symbol] = {
                "buy_qty": 0.0, "sell_qty": 0.0, "buy_value": 0.0, "sell_value": 0.0,
            }

    def _apply_next_tick(self) -> None:
        """Advance all symbols by one candle and run the agent engine."""
        current_candles: dict[str, dict] = {}
        ts = None

        for sym, candles in self._candles.items():
            idx = self._candle_idx.get(sym, 0)
            if idx < len(candles):
                candle = candles[idx]
                current_candles[sym] = candle
                self._candle_idx[sym] = idx + 1
                # Capture for chart
                candle_ts = candle.get("date")
                if candle_ts:
                    ts = str(candle_ts)
                self._capture_price(sym, candle, ts)

        if not current_candles:
            return

        # Update quote source
        if self._quote_source:
            self._quote_source.set_candles(current_candles)

        # Run paper engine step (process any open chase orders)
        if self._paper:
            self._paper.step()

        # Build positions from candle data and run agent engine
        self._run_agent_cycle(current_candles, ts)

        # Sprint 28 — sample this tick's running realized-P&L total.
        # NOTE (known limitation, documented not fixed): `_run_agent_
        # cycle()` above schedules this tick's own agent cycle via
        # `loop.create_task()` — it is NEVER awaited here — so a fill
        # this very tick's agent cycle produces may not have reached
        # `record_replay_fill()` yet when this sample is taken. The
        # series is therefore best-effort/eventually-consistent, lagging
        # by roughly one tick under fast `rate_ms` settings, never a
        # synchronous, perfectly-real-time sample. Acceptable for this
        # sprint's own scope (max_drawdown is directional/approximate,
        # not a tick-exact ledger).
        try:
            self._replay_pnl_history.append(
                (self.tick_index, self._replay_cumulative_pnl)
            )
        except Exception as e:
            logger.debug(f"[REPLAY] pnl_history sample failed: {e}")

    def _capture_price(self, sym: str, candle: dict, ts: str | None) -> None:
        """Record price history for charts."""
        close = candle.get("close")
        if close is None:
            return
        ts = ts or datetime.now().isoformat(timespec="seconds")
        buf = self._price_history.get(sym)
        if buf is None:
            buf = deque(maxlen=PRICE_HISTORY_LIMIT)
            self._price_history[sym] = buf
        buf.append({
            "ts": ts,
            "ltp": float(close),
            "open": candle.get("open"),
            "high": candle.get("high"),
            "low": candle.get("low"),
            "volume": candle.get("volume"),
        })

    def _rd_benchmark_price_series(self) -> dict[str, list[tuple[int, float]]]:
        """Sprint 30 — `{symbol: [(tick_index, close_price), ...]}` for
        `compute_session_summary()`'s buy-and-hold benchmark
        (`price_history=`), built from the REAL, uncapped `self.
        _candles[sym]` list — NEVER the capped `self._price_history`
        deque (`PRICE_HISTORY_LIMIT`), which can evict a long run's
        early entries and silently shift the benchmark's "first price"
        baseline forward in time.

        Candle `i` is consumed at tick `i`: `_apply_next_tick()`
        increments `self._candle_idx[sym]` exactly once per tick this
        symbol had an unconsumed candle, starting from `0`, and
        `self.tick_index` itself only advances AFTER `_apply_next_tick()`
        returns (see `_run_loop()`) — so `self._candle_idx[sym]` is
        exactly the count of candles genuinely replayed for `sym`, and
        candle position == tick index with no reconstruction needed.
        Walking only `range(self._candle_idx[sym])` (never the full
        `len(candles)`) also means a run that stopped early (operator
        stop, auto-stop) never includes a candle that was fetched up
        front but never actually replayed.
        """
        out: dict[str, list[tuple[int, float]]] = {}
        for sym, candles in self._candles.items():
            consumed = min(self._candle_idx.get(sym, 0), len(candles))
            series: list[tuple[int, float]] = []
            for i in range(consumed):
                close = candles[i].get("close")
                if close is None:
                    continue
                try:
                    price = float(close)
                except (TypeError, ValueError):
                    continue
                if price <= 0:
                    continue
                series.append((i, price))
            if series:
                out[sym] = series
        return out

    def _run_agent_cycle(self, current_candles: dict[str, dict], ts: str | None) -> None:
        """Build a synthetic context and run the agent engine."""
        import pandas as pd
        from backend.shared.helpers.summarise import summarise_positions

        # Build a positions DataFrame from candle data
        rows = []
        for sym, candle in current_candles.items():
            close = candle.get("close")
            if close is None:
                continue
            rows.append({
                "tradingsymbol": sym,
                "account": "REPLAY",
                "exchange": "NFO",
                "quantity": 0,
                "average_price": close,
                "last_price": close,
                "close_price": candle.get("open", close),
                "pnl": 0,
                "day_change": (close - candle.get("open", close)) if candle.get("open") else 0,
            })

        if not rows:
            return

        df_positions = pd.DataFrame(rows)
        sum_positions = summarise_positions(df_positions)
        sum_holdings = pd.DataFrame()
        df_margins = pd.DataFrame()

        # Log tick
        self._tick_log.append({
            "ts": ts or datetime.now().isoformat(timespec="seconds"),
            "tick_index": self.tick_index,
            "kind": "tick",
            "symbols": list(current_candles.keys()),
        })

        # Run agent engine
        try:
            loop = asyncio.get_running_loop()
            loop.create_task(self._async_run_cycle(
                sum_holdings, sum_positions, df_margins, ts
            ))
        except RuntimeError:
            pass

    async def _async_run_cycle(
        self, sum_holdings, sum_positions, df_margins, ts
    ) -> None:
        """Async wrapper for run_cycle."""
        from backend.api.algo.agent_engine import run_cycle
        from backend.shared.helpers.date_time_utils import timestamp_display

        ctx = {
            "sum_holdings": sum_holdings,
            "sum_positions": sum_positions,
            "df_margins": df_margins,
            "now": _replay_now_from_ts(ts),
            "ist_display": ts or timestamp_display(),
            "alert_state": {"replay_mode": True},
            "sim_mode": False,
            "replay_mode": True,
        }

        async def on_fire(agent, event_type, detail, **kwargs):
            self._results.append({
                "tick_index": self.tick_index,
                "timestamp": ts,
                "agent_slug": getattr(agent, "slug", str(agent)),
                "agent_name": getattr(agent, "name", ""),
                "event_type": event_type,
                "detail": detail,
            })

        # Bug 3 fix — `on_fire` was defined but never wired anywhere, so
        # `self._results` was always empty. `run_cycle()` has no
        # `on_fire=` kwarg; the callback travels on the context dict and
        # `_ae_dispatch_survivor_entry()` (agent_engine.py) invokes
        # `context.get("on_fire")` for every surviving fire.
        ctx["on_fire"] = on_fire

        try:
            await run_cycle(
                ctx,
                # Bug 2 fix — every real broadcast_fn(...) call site in
                # agent_engine.py / the channel grammar tokens passes
                # TWO positional args (event name + payload dict); a
                # one-arg lambda raised TypeError the instant any of
                # them fired during a replay tick.
                broadcast_fn=lambda *a, **k: None,
                only_agent_ids=self.agent_ids,
                bypass_schedule=True,
            )
        except Exception as e:
            logger.error(f"[REPLAY] run_cycle failed at tick {self.tick_index}: {e}")


# ═════════════════════════════════════════════════════════════════════════
#  Module singleton
# ═════════════════════════════════════════════════════════════════════════

_driver: Optional[ReplayDriver] = None


def get_replay_driver() -> ReplayDriver:
    global _driver
    if _driver is None:
        _driver = ReplayDriver()
    return _driver
