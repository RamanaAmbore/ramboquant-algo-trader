"""
Market-price simulation driver for /api/simulator/*.

**Positions-only simulator.** Holdings are intentionally not part of the
simulation — intraday risk lives in F&O positions + fund negatives, which
is what this exercises end-to-end. Agents checking holdings metrics
(day_pct, day_rate_abs, day_rate_pct) run against live production data
only; the synthesizer refuses to build a scenario for them.

Design goals
  1. **Price-driver, not aggregate-driver.** Each tick moves per-symbol
     `last_price` on positions; `pnl` is recomputed from it. The agent
     engine sees `sum_positions` + `df_margins` in the same shape as the
     live path. `sum_holdings` is always an empty frame.
  2. **No code branches in the hot path.** The agent engine, dispatcher and
     action handlers are unaware that data came from here — they read
     `sim_mode` off `alert_state` and prepend `[SIM]` where needed.
  3. **Branch-gated.** `assert_enabled()` requires `cap_in_<branch>.simulator
     = True`. Default shipped values: dev on, prod off. Auto-stops after 30
     minutes so a forgotten sim can't bleed forever.
  4. **Deterministic replay.** `step()` applies exactly one tick; `start()`
     runs the scenario at a user-set cadence via asyncio. `random_walk`
     moves accept a `seed` so the tick stream is reproducible.

The driver is a module-level singleton because only one simulation can run
per process — concurrent sims would race for the same `_sim_alert_state`
and emit confusing alerts.
"""

from __future__ import annotations

import asyncio
import copy
import fnmatch
import random
from collections import deque
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Optional

import pandas as pd
import yaml

from backend.shared.helpers.ramboq_logger import get_logger
from backend.shared.helpers.session_anchor import session_date_of
from backend.shared.exchanges import exch_or_default
from backend.shared.helpers.utils import resolved_deploy_branch
logger = get_logger(__name__)

from backend.api.algo.sim.sim_rows import (  # noqa: F401 - re-exported facade names
    TICK_LOG_LIMIT,
    PRICE_HISTORY_LIMIT,
    MARKET_STATE_PRESETS,
    SimGuardError,
    _resolve_market_state,
    _recompute_position_row,
    _recompute_holding_row,
    _sd_parse_qty,
    _sd_parse_ltp,
    _sd_resolve_avg,
    _sd_infer_exchange,
    _sd_parse_custom_row,
    _normalise_custom_positions,
    _sd_qf,
    _sd_build_watchlist_row,
    _fetch_user_watchlist_rows,
    _UNREALISTIC_DERIV_MOVES,
    _warn_unrealistic_moves,
    _match_glob,
    _sd_patch_tick_pct,
    _sd_patch_walk_ticks,
)
from backend.api.algo.sim.sim_moves import SimMovesMixin
from backend.api.algo.sim.sim_live_seed import SimLiveSeedMixin

SCENARIOS_PATH = Path(__file__).parent / "scenarios.yaml"


def _auto_stop_after() -> timedelta:
    """Read auto-stop window from DB settings each time (falls back to 30 min)."""
    from backend.shared.helpers.settings import get_int
    return timedelta(minutes=get_int("simulator.auto_stop_minutes", 30))


def _positions_every_default() -> int:
    from backend.shared.helpers.settings import get_int
    return get_int("simulator.positions_every_n_ticks", 1)


# Compatibility shim for callers that still reference the old name.
POSITIONS_UPDATE_EVERY_DEFAULT = 1
AUTO_STOP_AFTER                = timedelta(minutes=30)




def assert_enabled() -> None:
    """
    Branch-aware simulator gate.

    Sprint 7 (D6): refused on prod in CODE, before the capability flag is
    even consulted. A capability flag alone is not a trustworthy kill
    switch — it can be overridden by a settings-DB row
    (`notifications.simulator_enabled`, see `is_enabled()`), and
    `webhook/deploy.sh` merges the SERVER's existing `cap_in_prod` dict
    OVER the repo's own YAML on every deploy, so a YAML-only flip may
    never reach the live server. The real enforcement is this
    `is_prod_branch()` check; the YAML/deploy.sh changes are belt-and-
    braces documentation only.

    The simulator runs only when the capability flag for the current branch
    allows it. Default shipping values:
      - cap_in_prod.simulator: False  (prod won't run sim by default)
      - cap_in_dev.simulator:  True   (dev runs sim by default)
    """
    from backend.shared.helpers.utils import is_enabled, is_prod_branch
    if is_prod_branch():
        raise SimGuardError(
            "Simulator is prod-disabled — sim/replay run on dev only "
            "(Sprint 7, D6)."
        )
    if is_enabled("simulator"):
        return
    branch = resolved_deploy_branch()
    section = "cap_in_prod" if branch == "main" else "cap_in_dev"
    raise SimGuardError(
        f"Market simulator is disabled. Set {section}.simulator: True in "
        f"backend_config.yaml (branch: {branch})."
    )


# Back-compat alias used by older callers.
assert_dev = assert_enabled


def load_scenarios() -> list[dict]:
    """Load scenarios.yaml. Empty list if the file is missing or malformed."""
    if not SCENARIOS_PATH.exists():
        return []
    try:
        with SCENARIOS_PATH.open() as fh:
            data = yaml.safe_load(fh) or []
        return [s for s in data if isinstance(s, dict) and s.get("slug")]
    except Exception as e:
        logger.error(f"Sim: failed to load scenarios.yaml: {e}")
        return []


def get_scenario(slug: str) -> Optional[dict]:
    for s in load_scenarios():
        if s.get("slug") == slug:
            return s
    return None


# ═════════════════════════════════════════════════════════════════════════
#  Per-row math — LTP changes drive every derived field.

class SimDriver(SimMovesMixin, SimLiveSeedMixin):
    """
    Singleton simulation driver. Keeps the running per-symbol state and
    applies scenario moves tick-by-tick. Also exposes a "seed from live
    book" entrypoint so the operator can stress-test their actual positions.
    """

    _instance: Optional["SimDriver"] = None
    _initialized: bool = False

    def __new__(cls) -> "SimDriver":
        # Return the existing instance for every construction call so that
        # SimDriver() and SimDriver.instance() are interchangeable.
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def __init__(self) -> None:
        # Guard against re-initialisation when SimDriver() is called after the
        # singleton already exists (e.g. from test code or accidental direct
        # instantiation). Only SimDriver.instance() is the canonical entry
        # point, but the guard makes direct calls safe too.
        if self.__class__._initialized:
            return
        self.__class__._initialized = True

        self.active: bool = False
        self.scenario_slug: Optional[str] = None
        self.scenario: Optional[dict] = None
        self.seed_mode: str = "scripted"       # scripted | live | live+scenario
        self.started_at: Optional[datetime] = None
        self.tick_index: int = 0
        self.rate_ms: int = 2000

        # ── Iteration-mode state ────────────────────────────────────────
        # Populated by start_run(); zero-state for legacy single-shot
        # start() runs (the iteration scheduler isn't involved there).
        # `_run_active` distinguishes "between iterations of a multi-run"
        # from "fully stopped" — `self.active` flips on/off per iteration
        # whereas `_run_active` stays true for the whole run.
        self._run_active: bool = False
        self._scheduler_task: Optional[asyncio.Task] = None
        self.parent_run_id: Optional[int] = None
        self.current_sim_iteration_id: Optional[int] = None
        self.iteration_index: int = 0
        self.iterations_total: int = 0
        self.iteration_regime: Optional[str] = None
        self.iteration_max_minutes: Optional[int] = None
        self.iteration_started_at: Optional[datetime] = None
        self.iteration_force_close: bool = True
        # Set per iteration end so the scheduler knows why _run_loop exited
        # (book_empty / time_limit / stopped). Reset at iteration start.
        self.iteration_end_reason: Optional[str] = None
        # Optional: list of agent IDs to restrict this sim to — lets the
        # operator dry-fire a single agent from the /algo page.
        self.only_agent_ids: list[int] | None = None
        # Positions tick cadence — how often positions' LTPs refresh. 1 =
        # every tick. Resolved at start() from request override, scenario
        # YAML, or DB setting `simulator.positions_every_n_ticks`.
        self.positions_every_n_ticks: int = POSITIONS_UPDATE_EVERY_DEFAULT
        # Simulated market state — dict of overrides passed into run_cycle's
        # _build_context so time-aware agents see a simulated clock. Keyed
        # by preset or explicit fields; see MARKET_STATE_PRESETS.
        self.market_state: dict = dict(MARKET_STATE_PRESETS["mid_session"])
        # Simulated clock offset in minutes. Mutated by the
        # `advance_clock` primitive each tick. Drives both:
        #   - market_state.minutes_since_nse_open advances each tick so
        #     baseline-gated rate agents can be tested without waiting
        #     wall-clock minutes
        #   - reprice_row(ref_now=now + offset) so DTE / theta decay
        #     can be tested on expiry-day auto-close agents
        self._sim_clock_offset_minutes: int = 0
        self.market_state_preset: str = "mid_session"
        self._task: Optional[asyncio.Task] = None

        # Sprint 14 (D3) — system-wide sim/replay session-ownership lock.
        # The exact raw JSON string `acquire_mode_session()` wrote when
        # THIS driver instance last acquired the lock (either from a
        # plain `start()` call, or once from `start_run()` for the whole
        # multi-iteration run). `None` whenever no session is held by
        # this driver. Released via an exact-match CAS
        # (`release_mode_session(expected_value=...)`), never a bare
        # mode-match release, so a stop() racing a brand-new acquire from
        # a different caller can never clear the wrong session. See
        # `_internal_stop()` / `_check_auto_complete()` / `_run_loop()`'s
        # crash handler / `_iteration_scheduler()`'s `finally:` for the
        # release call sites, all gated on `not self._run_active` so a
        # per-iteration `_internal_stop()` inside a multi-iteration run
        # never releases the session the SCHEDULER (not the iteration)
        # owns.
        self._session_value: Optional[str] = None

        # Running per-symbol state. Holdings is deliberately unused (empty
        # forever) — positions-only sim. Kept here so `dataframes()` can
        # still return a valid empty sum_holdings frame.
        self._holdings_rows:  list[dict] = []
        # Which input buckets the operator asked to seed. Defaults to
        # ["positions"] (the historical behaviour); when "holdings" is
        # passed, seed_live() additionally pulls the holdings book and
        # snapshot() exposes summary_holdings; when "watchlist" is in
        # the list, watchlist symbols get re-quoted even with no open
        # position. Source of truth for the UI's conditional Holdings
        # summary panel.
        self.inputs:          list[str] = ["positions"]
        # Account scope — list of broker account codes (ZG0790,
        # ZJ6294, …). Empty list = all loaded accounts (historical
        # behaviour). When set, seed_live() filters every captured
        # row to only those accounts so the sim runs against a
        # subset of the operator's book.
        self.accounts:        list[str] = []
        self._positions_rows: list[dict] = []
        # Watchlist rows — zero-qty market-data-only entries. Move
        # primitives (pct / abs / random_walk / underlying_*) apply to
        # them the same as positions; agents can later condition on
        # `watchlist.<list>.<symbol>` scopes. Account-equivalent slot
        # carries the watchlist name (e.g. "Markets") for scoping.
        self._watchlist_rows: list[dict] = []
        self._margins_rows: list[dict] = []

        # Cached snapshot of the most recently fetched live book — lets the
        # UI preview "Load live book" before committing to Start.
        self._live_snapshot: Optional[dict] = None

        # Per-move random generator so random_walk scenarios are reproducible
        # across runs. Re-seeded on every start() from scenario config.
        self._rng: random.Random = random.Random()

        # Rolling buffer of recent ticks surfaced via /api/simulator/ticks/recent.
        self._tick_log: deque[dict] = deque(maxlen=TICK_LOG_LIMIT)

        # Sprint 28 — per-tick cumulative total-P&L series, sampled once
        # per tick in `_apply_next_tick()` via `_sd_sample_pnl_history()`.
        # `(tick_index, total_pnl)` pairs — the same metric
        # `_gross_pnl_from_positions()` already sums for `total_pnl_
        # remaining` (total P&L INCLUDING still-open positions, since sim
        # tracks a live positions book). Feeds `compute_session_summary()`'s
        # `max_drawdown`. In-memory/instance-scoped only — not persisted;
        # that is Sprint 29's job, reusing this exact primitive. Reset on
        # every `start()` via `_start_resolve_run_params()`.
        self._pnl_history: list[tuple[int, float]] = []

        # Per-symbol price history surfaced via /api/charts/price-history?mode=sim.
        # `(ts_iso, ltp, bid, ask, tick)` per tick. Capped per-symbol so memory
        # stays bounded even on a long run; oldest entries fall off the deque.
        # Sprint 30 — each entry also carries the sampling `tick` index (the
        # SAME `self.tick_index` value `_sd_sample_pnl_history()` records for
        # that same tick), so `_sd_benchmark_price_series()` can align its
        # buy-and-hold benchmark exactly onto `_pnl_history`'s own tick grid.
        self._price_history: dict[str, deque] = {}
        # Sprint 30 — per-symbol (tick, price) at the FIRST valid observation
        # this run, kept forever (never evicted by `PRICE_HISTORY_LIMIT`) so
        # a run longer than the 600-tick price-history window still anchors
        # its buy-and-hold benchmark to the run's REAL opening price, not
        # whichever entry happens to be oldest-surviving in the capped deque.
        # See `_sd_benchmark_price_series()`'s own docstring for the residual
        # this does NOT fix (an evicted middle of the series).
        self._benchmark_first_price: dict[str, tuple[int, float]] = {}

        # Derivatives state — populated at seed time so options re-price
        # coherently off underlying moves. `_underlyings` maps underlying
        # name (e.g. "NIFTY") → current spot. `_iv_cache` is per-position
        # implied vol locked at seed. `_underlying_history` mirrors
        # `_price_history` shape but for underlyings, charted alongside
        # the option prices via the same /api/charts endpoint.
        self._underlyings:        dict[str, float] = {}
        self._iv_cache:           dict[str, float] = {}
        self._underlying_history: dict[str, deque] = {}
        # Index of positions by underlying so an `underlying_pct` move
        # reaches its derivatives in O(1) instead of re-walking every
        # position. Built once at seed time, kept in sync as positions are
        # added (e.g. custom_positions) — fills don't remove from this
        # index because the chase engine handles the fill state itself.
        self._positions_by_underlying: dict[str, list[dict]] = {}

        # Bid/ask spread (decimal fraction — 0.001 = 0.10%). Applied on
        # every _recompute_position_row so every position carries per-side
        # prices. Resolved at start() from the request override or the DB
        # setting `simulator.default_spread_pct`.
        self.spread_pct: float = 0.0

        # Paper trade engine — owns the open-order book, fill / modify /
        # unfilled lifecycle, AlgoOrder DB writes. Fed by SimQuoteSource
        # so it reads bid/ask from this driver's `_positions_rows` (the
        # fabricated book). Mode 2 (real-data paper on prod) constructs
        # its own PaperTradeEngine fed by LiveQuoteSource — same engine,
        # different quote source.
        from backend.api.algo.paper      import PaperTradeEngine
        from backend.api.algo.quote      import SimQuoteSource
        self._paper = PaperTradeEngine(
            quote_source=SimQuoteSource(self),
            label="sim",
            on_event=self._forward_chase_event,
        )

        # Recording — flipped on at start() when record_mode=True.
        # Buffer + metadata reset on every start() so a fresh run begins
        # with no inherited events. Stayed Out-of-init means a stop()
        # call before any start() can't crash on missing attrs.
        self._recording_active:     bool                  = False
        self._recording_label:      str                   = ""
        self._recording_owner_id:   int | None            = None
        self._recording_events:     list[dict]            = []
        self._recording_started_at: Optional[datetime]    = None

    @classmethod
    def instance(cls) -> "SimDriver":
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    # ── Public state snapshot ─────────────────────────────────────────

    def _tick_pcts_for_ui(self) -> list[float | None]:
        """
        Extract per-tick pct values from the currently-loaded scenario so
        the /admin/simulator page can render them as editable defaults.
        Returns a list the length of scenario.ticks; each entry is the
        first `pct`-move's value in that tick, or None when the tick has
        no pct move (e.g. the tick is target_pnl / set_margin).
        """
        if not self.scenario:
            return []
        out: list[float | None] = []
        for t in (self.scenario.get("ticks") or []):
            pct = None
            for m in (t.get("moves") or []):
                if (m.get("type") or "").lower() == "pct":
                    try:
                        pct = float(m.get("value"))
                    except (TypeError, ValueError):
                        pct = None
                    break
            out.append(pct)
        return out

    def _sd_snapshot_iter_fields(self) -> dict:
        """Iteration-mode scalar fields for snapshot(). Null-safe."""
        return {
            "parent_run_id":         self.parent_run_id,
            "iteration_index":       self.iteration_index,
            "iterations_total":      self.iterations_total,
            "iteration_regime":      self.iteration_regime,
            "iteration_max_minutes": self.iteration_max_minutes,
            "iteration_started_at":  (self.iteration_started_at.isoformat()
                                      if self.iteration_started_at else None),
            "iteration_end_reason":  self.iteration_end_reason,
            "current_iteration_id":  self.current_sim_iteration_id,
        }

    def _sd_positions_pills(self) -> list[dict]:
        """Compact per-position snapshot list for the Simulator pill strip."""
        return [
            {
                "account":    r.get("account"),
                "symbol":     r.get("tradingsymbol"),
                "quantity":   r.get("quantity"),
                "last_price": r.get("last_price"),
                "bid":        r.get("bid"),
                "ask":        r.get("ask"),
                "pnl":        r.get("pnl"),
            }
            for r in self._positions_rows
        ]

    def snapshot(self) -> dict:
        open_orders = self._paper.open_order_details()
        return {
            "active":           self.active,
            "run_active":       self._run_active,
            "scenario":         self.scenario_slug,
            "seed_mode":        self.seed_mode,
            "tick_index":       self.tick_index,
            "rate_ms":          self.rate_ms,
            "started_at":       self.started_at.isoformat() if self.started_at else None,
            # Iteration-mode fields — zero/null when running a legacy
            # single-shot start() that didn't go through start_run.
            **self._sd_snapshot_iter_fields(),
            "total_ticks":      len(self.scenario.get("ticks", [])) if self.scenario else 0,
            "holdings_count":   len(self._holdings_rows),
            "positions_count":  len(self._positions_rows),
            "margins_count":    len(self._margins_rows),
            "only_agent_ids":   list(self.only_agent_ids) if self.only_agent_ids else [],
            "live_snapshot_at": (self._live_snapshot or {}).get("snapshot_at"),
            "positions_every_n_ticks": self.positions_every_n_ticks,
            "market_state_preset":     self.market_state_preset,
            "market_state":            dict(self.market_state),
            "tick_pcts":               self._tick_pcts_for_ui(),
            "symbol_filter":           [r.get("tradingsymbol") for r in self._positions_rows]
                                        if self.scenario else [],
            "symbols":                 sorted({
                                           str(r.get("tradingsymbol", ""))
                                           for r in self._positions_rows
                                           if r.get("tradingsymbol")
                                       }),
            "positions":               self._sd_positions_pills(),
            "open_order_details":      open_orders,
            "spread_pct":              self.spread_pct,
            "open_orders":             len(open_orders),
            "summary_positions":       self._summary_rows("positions"),
            "summary_holdings":        self._summary_rows("holdings"),
            "underlyings":             dict(self._underlyings),
            "inputs":                  list(self.inputs),
            "accounts":                list(self.accounts),
        }

    @staticmethod
    def _sd_accumulate_summary(rows: list[dict]) -> dict[str, dict]:
        """Aggregate rows into per-account pnl/day_pnl/cur_val buckets."""
        per_acct: dict[str, dict] = {}
        for r in rows:
            acct = str(r.get("account") or "—")
            agg = per_acct.setdefault(acct, {
                "account": acct, "pnl": 0.0, "day_pnl": 0.0, "cur_val": 0.0,
            })
            try:
                agg["pnl"]     += float(r.get("pnl")     or 0.0)
                agg["day_pnl"] += float(r.get("day_pnl") or 0.0)
                qty = float(r.get("quantity") or 0)
                ltp = float(r.get("last_price") or 0.0)
                agg["cur_val"] += qty * ltp
            except (TypeError, ValueError):
                pass
        return per_acct

    def _summary_rows(self, kind: str) -> list[dict]:
        """
        Per-account + TOTAL aggregate rows for the snapshot. Same shape
        the /dashboard summary grids consume — frontend just drops them
        into an ag-Grid. `kind` ∈ {'positions', 'holdings'}.

        For holdings, returns [] when self.inputs doesn't include
        'holdings' so the UI naturally hides the panel.
        """
        if kind == "holdings" and "holdings" not in self.inputs:
            return []
        rows = self._positions_rows if kind == "positions" else self._holdings_rows
        if not rows:
            return []
        per_acct = self._sd_accumulate_summary(rows)
        out = sorted(per_acct.values(), key=lambda d: d["account"])
        total = {
            "account": "TOTAL",
            "pnl":     sum(r["pnl"]     for r in out),
            "day_pnl": sum(r["day_pnl"] for r in out),
            "cur_val": sum(r["cur_val"] for r in out),
        }
        out.append(total)
        return out

    # ── DataFrame builder the agent engine consumes ───────────────────

    def dataframes(self) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
        """
        Return (sum_holdings, sum_positions, df_margins) in the exact shape
        the real background task feeds into run_cycle. sum_holdings is
        always empty (positions-only sim); sum_positions uses the same
        summarise helper the live path uses so rounding matches.
        """
        from backend.shared.helpers.summarise import summarise_positions

        df_p_raw = pd.DataFrame(self._positions_rows) if self._positions_rows else pd.DataFrame()

        # Holdings-based agents (loss-hold-*) will see zero rows and
        # therefore never fire in the sim. That's the point — they're
        # untestable by design here; they only evaluate against live data.
        sum_h = pd.DataFrame(columns=["account", "inv_val", "cur_val", "pnl", "day_change_val"])
        sum_p = summarise_positions(df_p_raw) if not df_p_raw.empty \
                else pd.DataFrame(columns=["account", "pnl"])

        # df_margins: build per-account + TOTAL with the same columns the
        # real path produces. Flat passthrough with a computed TOTAL row.
        if self._margins_rows:
            df_m = pd.DataFrame(self._margins_rows)
            numeric = df_m.select_dtypes(include="number").sum()
            total   = numeric.to_dict()
            total["account"] = "TOTAL"
            df_m = pd.concat([df_m, pd.DataFrame([total])], ignore_index=True)
        else:
            df_m = pd.DataFrame(columns=["account"])

        return sum_h, sum_p, df_m

    # ── Control ───────────────────────────────────────────────────────

    def _sd_apply_pct_overrides(self, scen: dict,
                                pct_overrides: list[float] | None) -> dict:
        """Bake per-tick pct override values into a (deep-copied) scenario dict."""
        if not pct_overrides:
            return scen
        scen = copy.deepcopy(scen)
        ticks = scen.get("ticks") or []
        for i, pct in enumerate(pct_overrides):
            if pct is None:
                continue
            if i >= len(ticks):
                break
            _sd_patch_tick_pct(ticks[i], pct)
        return scen

    def _sd_apply_walk_overrides(self, scen: dict, walk_drift: float | None,
                                  walk_vol: float | None,
                                  walk_seed: int | None) -> dict:
        """Bake random-walk drift/vol/seed overrides into a (deep-copied) scenario dict."""
        if walk_drift is None and walk_vol is None and walk_seed is None:
            return scen
        scen = copy.deepcopy(scen)
        if walk_seed is not None:
            scen["seed"] = int(walk_seed)
        _sd_patch_walk_ticks(scen.get("ticks") or [], walk_drift, walk_vol)
        return scen

    def _start_normalise_scenario(
        self,
        scen: dict,
        pct_overrides: list[float] | None,
        walk_drift: float | None,
        walk_vol: float | None,
        walk_seed: int | None,
    ) -> dict:
        """
        Return a (possibly deep-copied) scenario dict with pct_overrides
        and walk-param overrides baked in. The original dict is not mutated
        unless neither override is requested.
        """
        scen = self._sd_apply_pct_overrides(scen, pct_overrides)
        scen = self._sd_apply_walk_overrides(scen, walk_drift, walk_vol, walk_seed)
        return scen

    @staticmethod
    def _sd_resolve_inputs(inputs: list[str] | None) -> list[str]:
        """Normalise inputs list to known values, defaulting to ['positions']."""
        _known = {"positions", "holdings", "watchlist"}
        filtered = [s.strip().lower() for s in (inputs or ["positions"]) if s]
        return [s for s in filtered if s in _known] or ["positions"]

    @staticmethod
    def _sd_resolve_market_preset(spec: dict | None) -> str:
        """Return the market_state preset name, falling back to 'mid_session'."""
        if isinstance(spec, dict) and spec.get("preset") in MARKET_STATE_PRESETS:
            return (spec or {}).get("preset")
        return "mid_session"

    @staticmethod
    def _sd_resolve_spread(scen: dict, spread_pct: float | None) -> float:
        """Resolve spread: request override > scenario YAML > DB setting."""
        from backend.shared.helpers.settings import get_float
        raw = (spread_pct
               if spread_pct is not None
               else scen.get("spread_pct",
                             get_float("simulator.default_spread_pct", 0.10) / 100.0))
        try:
            return max(0.0, float(raw))
        except (TypeError, ValueError):
            return 0.0

    @staticmethod
    def _sd_resolve_positions_cadence(
        scen: dict, positions_every_n_ticks: int | None,
    ) -> int:
        """Resolve positions cadence: request override > scenario YAML > DB default."""
        raw = (positions_every_n_ticks
               if positions_every_n_ticks is not None
               else scen.get("positions_every_n_ticks", _positions_every_default()))
        try:
            return max(1, int(raw))
        except (TypeError, ValueError):
            return _positions_every_default()

    def _sd_resolve_chase_cap(self, chase_max_attempts: int | None) -> None:
        """Apply or restore the per-run chase cap override on the paper engine."""
        if chase_max_attempts is not None:
            cap = max(1, min(50, int(chase_max_attempts)))
            self._paper._get_max = lambda c=cap: c
        else:
            from backend.api.algo.paper import PaperTradeEngine
            self._paper._get_max = PaperTradeEngine._default_max_attempts

    def _start_resolve_run_params(
        self,
        scen: dict,
        rate_ms: int,
        positions_every_n_ticks: int | None,
        spread_pct: float | None,
        market_state_override: dict | None,
        chase_max_attempts: int | None,
        only_agent_ids: list[int] | None,
        inputs: list[str] | None,
        accounts: list[str] | None,
    ) -> None:
        """
        Resolve and store all run-level parameters onto self. Must be called
        before _start_init_recording because recording setup reads
        self.started_at and self.rate_ms.
        """
        self.inputs = self._sd_resolve_inputs(inputs)
        # Sprint 31 (2026-12-06) — `GET /api/simulator/defaults` now masks
        # `available_accounts` (backend/api/routes/simulator.py), and the
        # frontend's Accounts multi-select (SimulatorPanel.svelte) uses
        # those masked codes as BOTH the option value and label. So a
        # masked code (e.g. "Z1####") can arrive here via `/start-run`'s
        # `accounts` field. `unmask_account()` resolves it back to the
        # real broker code before this scopes `self.accounts` / downstream
        # `_sd_filter_by_accounts()` comparisons, which compare against
        # RAW codes read straight off broker rows. A raw code (e.g. a
        # direct API caller who never went through the masked dropdown)
        # passes through unchanged — `unmask_account()` only matches an
        # already-masked form, never a raw one, and degrades to its input
        # unchanged when nothing in the live registry matches.
        from backend.shared.helpers.utils import unmask_account
        self.accounts = [
            unmask_account(str(a).strip()).strip().upper()
            for a in (accounts or []) if a
        ]
        self.rate_ms        = max(200, int(rate_ms))
        self.tick_index     = 0
        self.started_at     = datetime.now()
        # Sprint 28 — fresh per-tick P&L series for every new run/iteration,
        # same reset cadence as `self.tick_index`.
        self._pnl_history   = []
        self.only_agent_ids = list(only_agent_ids) if only_agent_ids else None
        self.spread_pct = self._sd_resolve_spread(scen, spread_pct)
        self.positions_every_n_ticks = self._sd_resolve_positions_cadence(
            scen, positions_every_n_ticks,
        )
        spec = market_state_override if market_state_override else scen.get("market_state")
        self.market_state = _resolve_market_state(spec)
        self._sim_clock_offset_minutes = 0
        self._last_phase = None
        self._sd_resolve_chase_cap(chase_max_attempts)
        self.market_state_preset = self._sd_resolve_market_preset(spec)

    def _start_init_recording(
        self,
        record_mode: bool,
        recording_label: str | None,
        recording_owner_user_id: int | None,
        scenario_slug: str,
        seed_mode: str,
    ) -> None:
        """
        Initialise per-run recording state.
        Reads self.started_at and self.rate_ms — must be called after
        _start_resolve_run_params.
        """
        # Recording — fresh buffer for this run; on stop() the buffer
        # flushes to sim_recordings. Recording is per-run state: it
        # never carries across stop()→start() boundaries.
        self._recording_active:    bool = bool(record_mode)
        self._recording_label:     str  = (recording_label or "").strip()[:160]
        self._recording_owner_id:  int | None = recording_owner_user_id
        self._recording_events:    list[dict] = []
        self._recording_started_at = self.started_at if self._recording_active else None
        if self._recording_active:
            self._record("sim_start", {
                "scenario":  scenario_slug,
                "seed_mode": seed_mode,
                "rate_ms":   self.rate_ms,
                "label":     self._recording_label,
            })

        # Reset the rate-history bucket so consecutive sim runs don't
        # inherit stale samples — the rate evaluator otherwise sees
        # a stale baseline across the boundary between two runs of
        # different scenarios.
        self._sim_alert_state['pnl_history'] = {}
        # Seed session_date so the first tick does not trip the rollover wipe.
        if hasattr(self.started_at, 'date'):
            self._sim_alert_state['session_date'] = session_date_of(self.started_at.astimezone())

    def _sd_seed_from_live_if_needed(self, seed_mode: str) -> None:
        """Populate positions/margins/holdings/watchlist rows from live broker snapshot."""
        if seed_mode not in ("live", "live+scenario"):
            return
        # Re-seed when the account filter changed since the last snapshot OR
        # no snapshot exists. Otherwise cached rows may include excluded accounts.
        cached_accts = (self._live_snapshot or {}).get("accounts_filter") or []
        if not self._live_snapshot or cached_accts != self.accounts:
            try:
                self.seed_live(accounts=self.accounts or None)
            except Exception as e:
                raise SimGuardError(
                    f"Auto-seed of live book failed: {e}. "
                    f"Try POST /api/simulator/seed-live manually to surface "
                    f"the broker error."
                )
        self._positions_rows = copy.deepcopy(self._live_snapshot["positions"])
        self._margins_rows   = copy.deepcopy(self._live_snapshot["margins"])
        self._holdings_rows  = copy.deepcopy(self._live_snapshot.get("holdings", []))
        self._watchlist_rows = copy.deepcopy(self._live_snapshot.get("watchlist", []))

    def _sd_seed_from_scripted(self, seed_mode: str, scen: dict) -> None:
        """Layer scripted initial rows into positions/margins/holdings state."""
        if seed_mode not in ("scripted", "live+scenario"):
            return
        initial = scen.get("initial") or {}
        if seed_mode == "scripted":
            self._positions_rows = copy.deepcopy(initial.get("positions", []))
            self._margins_rows   = copy.deepcopy(initial.get("margins", []))
            self._holdings_rows  = copy.deepcopy(initial.get("holdings", []))
        else:
            # live+scenario — scripted rows are layered on top of the live snapshot.
            self._positions_rows.extend(copy.deepcopy(initial.get("positions", [])))
            self._margins_rows.extend(copy.deepcopy(initial.get("margins", [])))
            self._holdings_rows.extend(copy.deepcopy(initial.get("holdings", [])))

    def _sd_apply_custom_and_filter(self, custom_positions: list[dict] | None,
                                     symbol_filter: list[str] | None) -> None:
        """Append custom positions, recompute derived fields, then apply symbol filter."""
        if custom_positions:
            self._positions_rows.extend(_normalise_custom_positions(custom_positions))
        for r in self._positions_rows:
            _recompute_position_row(r, self.spread_pct)
        if symbol_filter:
            allow = {str(s) for s in symbol_filter if s}
            if allow:
                self._positions_rows = [
                    r for r in self._positions_rows
                    if str(r.get("tradingsymbol", "")) in allow
                ]

    def _sd_autoload_or_raise(self, seed_mode: str, scen: dict) -> None:
        """Auto-upgrade scripted→live when initial block is empty; raise if still empty."""
        slug = scen.get("slug", "?")
        if seed_mode == "scripted" and not (self._positions_rows or self._margins_rows):
            logger.info(f"[SIM] '{slug}' has no scripted initial — auto-loading live book.")
            try:
                if not self._live_snapshot:
                    self.seed_live()
                self._positions_rows = copy.deepcopy(self._live_snapshot["positions"])
                self._margins_rows   = copy.deepcopy(self._live_snapshot["margins"])
                for r in self._positions_rows:
                    _recompute_position_row(r)
                self.seed_mode = "live"   # reflect what actually happened
            except Exception as e:
                self.scenario = None
                self.active   = False
                raise SimGuardError(
                    f"Scenario '{slug}' has no scripted initial state "
                    f"and auto-load of live book failed: {e}"
                )
        if not (self._positions_rows or self._margins_rows):
            self.scenario = None
            self.active   = False
            raise SimGuardError(
                f"Scenario '{slug}' has no initial state and the live "
                f"book returned no positions or margins. Nothing to simulate."
            )

    def _start_seed_state(
        self,
        seed_mode: str,
        scen: dict,
        custom_positions: list[dict] | None,
        symbol_filter: list[str] | None,
    ) -> None:
        """
        Seed positions, holdings, watchlist and margins from live broker
        snapshot, scripted scenario initial block, or both. Applies
        custom_positions on top, recomputes rows, applies symbol_filter,
        and auto-upgrades scripted→live when the scripted initial is empty.
        Raises SimGuardError if the final state contains no positions or margins.
        """
        self._holdings_rows = []
        self._watchlist_rows = []
        self._sd_seed_from_live_if_needed(seed_mode)
        self._sd_seed_from_scripted(seed_mode, scen)
        self._sd_apply_custom_and_filter(custom_positions, symbol_filter)
        self._sd_autoload_or_raise(seed_mode, scen)

    async def _sd_acquire_session_or_raise(
        self, user: str | None, role: str | None, *, force: bool,
        params: dict | None = None,
    ) -> None:
        """Acquire the system-wide sim/replay session lock for mode='sim'
        and stash the exact raw value on `self._session_value` for an
        exact-match release later. Lets `ModeSessionConflict` propagate —
        callers map it to HTTP 409.

        Sprint 22b — `params` (default `None`, additive) is forwarded to
        `acquire_mode_session()` for durable storage on the new
        `ModeSession.start_params` column. `start_run()`'s own
        once-per-run acquire (line ~1761 as of this sprint) deliberately
        omits it — a multi-iteration run already has its own, separate
        replay mechanism (`SimIteration.params_json`), so this column is
        left `None` there on purpose.

        G3 (audit iteration 2) — before acquiring, confirm-stops a
        same-owner (or forced) opposite `replay` driver via
        `execution.ensure_opposite_driver_stopped()`, so a cross-mode
        switch never leaves the previously-active driver running
        concurrently with this one. See that function's own docstring
        for the full defect and fix. A conflict from a DIFFERENT,
        non-forcing owner still raises `ModeSessionConflict` here,
        exactly as before this fix — unchanged."""
        from backend.api.routes.execution import (
            acquire_mode_session, ensure_opposite_driver_stopped,
        )
        await ensure_opposite_driver_stopped("sim", user, role, force)
        session = await acquire_mode_session(user, role, "sim", force=force, params=params)
        self._session_value = session.get("_raw_value")

    async def _sd_release_own_session(self, summary: Optional[dict] = None) -> None:
        """Best-effort release of a session THIS call acquired. Never
        raises — a release failure here must never mask the real
        exception already in flight (used from `start()`'s except
        clause) or crash a background teardown path.

        Sprint 27 — `summary` (default `None`, additive) is the
        end-of-run `ModeSession.summary` a call site computed via
        `_sd_compute_session_summary()`. Deliberately `None` from the
        `start()` failure path (nothing genuinely ran) and from the
        multi-iteration scheduler's own run-level release (its own
        per-iteration summaries already live on `SimIteration.
        summary_json` — see `_sd_compute_session_summary()`'s own
        docstring).

        Audit-1/F3/P2-5 — when this release GENUINELY clears the
        system-wide session lock (never on a no-op, e.g. a forced
        takeover already overwrote the row before this call ran), also
        resets `execution.dev_active` back to `False` via `execution.
        _restore_dev_active_after_session_end()` — this is the ONE
        choke point every sim end (operator `stop()`, auto-complete,
        time-limit, a crash in `_run_loop()`) funnels through, so it is
        the correct single place to close the "dev_active stuck true
        after a natural end" gap."""
        if self._session_value is None:
            return
        from backend.api.routes.execution import (
            _restore_dev_active_after_session_end, release_mode_session,
        )
        value = self._session_value
        self._session_value = None
        released = False
        try:
            released = await release_mode_session(
                expected_value=value, mode="sim", summary=summary,
            )
        except Exception as e:
            logger.error(f"[SIM] session release failed: {e}")
        if released is True:
            await _restore_dev_active_after_session_end()

    async def _sd_compute_session_summary(self) -> Optional[dict]:
        """Best-effort end-of-run `ModeSession.summary` for a genuine
        SINGLE-run end (`_internal_stop()`, `_check_auto_complete()`,
        `_run_loop()`'s own crash branch) — never for a multi-iteration
        run. A multi-iteration run's own per-iteration summaries already
        live on `SimIteration.summary_json` (written by
        `_finalize_iteration_row()`); storing the same data again on the
        run-level `ModeSession` row would duplicate it, with no single
        iteration's summary being more "the" run summary than another.
        Mirrors Sprint 22b's own `start_params` carve-out for
        `start_run()` (see `_sd_acquire_session_or_raise()`'s docstring)
        — same reasoning, now applied to `summary` too.

        Never raises — a failure here must never block the release it
        precedes; degrades to `{"error": str(e)}`, same convention
        `_sd_finalize_aborted_iteration()` already uses."""
        try:
            from backend.api.algo.mode_session_summary import compute_session_summary
            return await compute_session_summary(
                mode="sim",
                session_started_at=self.started_at,
                tick_index=self.tick_index,
                positions_rows=self._positions_rows,
                regime=self.iteration_regime,
                pnl_history=self._pnl_history,
                price_history=self._sd_benchmark_price_series(),
                extra={"lifespan_exhausted_agents": list(
                    self._sim_alert_state.get('lifespan_exhausted_agents') or []
                )},
            )
        except Exception as e:
            logger.warning(f"[SIM] session summary computation failed: {e}")
            return {"error": str(e)}

    async def _sd_release_with_computed_summary(self) -> None:
        """Fire-and-forget helper for a SYNC caller (`_check_auto_
        complete()`) — computes the summary and releases in one task,
        since a sync method cannot await either step directly. Both
        steps already swallow their own exceptions, so this task can
        never raise unexpectedly even though nothing awaits it."""
        summary = await self._sd_compute_session_summary()
        await self._sd_release_own_session(summary=summary)

    async def start(self, scenario_slug: str, rate_ms: int = 2000,
              *, seed_mode: str = "scripted",
              only_agent_ids: list[int] | None = None,
              positions_every_n_ticks: int | None = None,
              market_state_override: dict | None = None,
              inline_scenario: dict | None = None,
              pct_overrides: list[float] | None = None,
              symbol_filter: list[str] | None = None,
              spread_pct: float | None = None,
              custom_positions: list[dict] | None = None,
              walk_drift: float | None = None,
              walk_vol: float | None = None,
              walk_seed: int | None = None,
              chase_max_attempts: int | None = None,
              inputs: list[str] | None = None,
              accounts: list[str] | None = None,
              record_mode: bool = False,
              recording_label: str | None = None,
              recording_owner_user_id: int | None = None,
              force: bool = False,
              user: str | None = None,
              role: str | None = None,
              _session_held: bool = False) -> dict:
        """
        Start the sim against a named scenario from scenarios.yaml, or an
        `inline_scenario` dict (same shape) built at call time by the
        synthesiser. Inline scenarios do not live in the YAML catalog —
        useful for per-agent auto-generated tests.

        Sprint 14 (D3) — acquires the system-wide sim/replay
        session-ownership lock before mutating any state, raising
        `ModeSessionConflict` (propagated as-is; the route layer maps it
        to HTTP 409) when another sim/replay session is already active,
        unless `force=True` and `role in execution._FORCE_ROLES`
        (`admin` or `designated`).

        `_session_held=True` is for `_iteration_scheduler()`'s own
        per-iteration calls ONLY — `start_run()` acquires the session
        ONCE for the whole multi-iteration run, so each individual
        iteration's `start()` call must skip acquiring (and must never
        release it on that iteration's own end either — see
        `_internal_stop()` / `_check_auto_complete()` / `_run_loop()`'s
        crash handler, all gated on `not self._run_active`).
        """
        assert_enabled()
        if self.active:
            raise SimGuardError("Sim is already running — stop it first.")

        acquired_here = False
        if not _session_held:
            # Sprint 22b — every kwarg that describes the SCENARIO being
            # run (never `force`/`user`/`role`/`_session_held`, which
            # describe the ACQUISITION itself, and never `record_mode`/
            # `recording_label`/`recording_owner_user_id`, which describe
            # THIS run's own recording bookkeeping, not the scenario — a
            # replay-from-session re-runs the scenario with recording OFF
            # by default, same as a fresh manual Start). Captured BEFORE
            # the `inline_scenario` branch below can reassign
            # `scenario_slug`, so a replay of an inline-scenario run
            # stores the slug this call was actually invoked with.
            _start_params = {
                "scenario_slug": scenario_slug,
                "rate_ms": rate_ms,
                "seed_mode": seed_mode,
                "only_agent_ids": only_agent_ids,
                "positions_every_n_ticks": positions_every_n_ticks,
                "market_state_override": market_state_override,
                "inline_scenario": inline_scenario,
                "pct_overrides": pct_overrides,
                "symbol_filter": symbol_filter,
                "spread_pct": spread_pct,
                "custom_positions": custom_positions,
                "walk_drift": walk_drift,
                "walk_vol": walk_vol,
                "walk_seed": walk_seed,
                "chase_max_attempts": chase_max_attempts,
                "inputs": inputs,
                "accounts": accounts,
            }
            await self._sd_acquire_session_or_raise(
                user, role, force=force, params=_start_params,
            )
            acquired_here = True

        try:
            if inline_scenario is not None:
                scen = inline_scenario
                scenario_slug = scen.get("slug") or scenario_slug
            else:
                scen = get_scenario(scenario_slug)
                if not scen:
                    raise SimGuardError(f"Unknown scenario '{scenario_slug}'")
                # Realism check — non-inline scenarios are YAML-authored
                # and should drive market change via underlying_* moves so
                # derivatives reprice coherently off spot via BS. Direct-LTP
                # primitives (pct/abs/random_walk/target_pnl) on positions
                # scopes bypass the spot path and produce unrealistic option
                # ticks. The synthesizer (inline_scenario != None) is exempt
                # because it deliberately uses target_pnl to force agent
                # thresholds. Soft warning only — operator may still want
                # to run the scenario for ad-hoc testing.
                _warn_unrealistic_moves(scen, scenario_slug)

            scen = self._start_normalise_scenario(
                scen, pct_overrides, walk_drift, walk_vol, walk_seed
            )

            self.scenario_slug = scenario_slug
            self.scenario      = scen
            self.seed_mode     = seed_mode
            self._paper.reset()

            # Resolve run params first — recording setup reads self.started_at
            # and self.rate_ms which are set here.
            self._start_resolve_run_params(
                scen, rate_ms, positions_every_n_ticks, spread_pct,
                market_state_override, chase_max_attempts,
                only_agent_ids, inputs, accounts,
            )
            self._start_init_recording(
                record_mode, recording_label, recording_owner_user_id,
                scenario_slug, seed_mode,
            )
            self._start_seed_state(seed_mode, scen, custom_positions, symbol_filter)

            rng_seed = scen.get("seed")
            self._rng = random.Random(rng_seed) if rng_seed is not None else random.Random()

            self._tick_log.clear()
            # Wipe price history so each sim run gets a clean chart. The chart
            # panel keys on (mode, symbol) so a fresh start should look fresh.
            self._price_history.clear()
            self._underlying_history.clear()
            # Sprint 30 — same reset cadence as `_price_history`/`_pnl_
            # history`: a fresh run's benchmark must never anchor to a
            # prior run's opening price.
            self._benchmark_first_price.clear()
            # Detect derivatives in the seeded book, resolve each underlying's
            # spot, and calibrate per-option IV against current LTP. Done before
            # the run loop starts so the very first underlying_pct move re-prices
            # everything correctly. Failures are logged but don't block start —
            # a non-derivative book just leaves these dicts empty.
            self._seed_derivatives(scen)
            self._record_tick(
                kind="started", moves=[], changes=[],
                note=(f"{scenario_slug} · seed={self.seed_mode} · "
                      f"{len(self._holdings_rows)} holdings · "
                      f"{len(self._positions_rows)} positions"),
            )
            self.active = True
            logger.warning(
                f"[SIM] Started scenario={scenario_slug} seed={self.seed_mode} "
                f"rate={self.rate_ms}ms agents={self.only_agent_ids or 'all'}"
            )
            self._task = asyncio.create_task(self._run_loop(), name="sim-driver")
            return self.snapshot()
        except Exception:
            # A failure after the session was acquired (SimGuardError from
            # an unknown scenario, an autoload failure in
            # _sd_autoload_or_raise, etc.) must not leave the system-wide
            # lock held by a run that never actually started.
            if acquired_here:
                await self._sd_release_own_session()
            raise

    async def stop(self) -> dict:
        """
        EXTERNAL stop — invoked by `/api/simulator/stop`. Cancels the
        in-flight iteration AND the iteration scheduler so remaining
        iterations don't kick off.

        Internal end-of-iteration stops (book empty, time_limit) go
        through `_internal_stop()` instead — they keep the scheduler
        alive so it can roll over to the next iteration.

        Sprint 14 (D3) — became `async` to release the system-wide
        sim/replay session lock. `self._run_active` is flipped False
        BELOW, before `_internal_stop()` runs, so `_internal_stop()`'s
        own `not self._run_active` release gate correctly fires here
        even for a multi-iteration run (the scheduler owns the session
        across iterations, but an external Stop ends the WHOLE run, not
        just the current iteration).
        """
        if not self.active and not self._run_active:
            return self.snapshot()
        # Cancel the scheduler FIRST so it doesn't react to the
        # in-flight iteration ending below.
        if self._run_active and self._scheduler_task and not self._scheduler_task.done():
            if self.active and not self.iteration_end_reason:
                self.iteration_end_reason = "stopped"
            self._scheduler_task.cancel()
            self._scheduler_task = None
            self._run_active = False
        return await self._internal_stop()

    def _sd_finalize_stale_open_orders(self) -> list[dict]:
        """Force-finalize every paper order still OPEN when a sim run
        stops (2026-10-31 fix).

        Without this, an order left OPEN at stop() time was abandoned
        forever: `self._paper` (the PaperTradeEngine instance managing
        it) is about to go inactive — nothing ever calls `step()` on
        this engine again once `self.active` flips False — and the
        next `start()` constructs state fresh (`self._paper.reset()`)
        with no memory of the old row. The row stayed
        `status='OPEN', mode='sim'` in `algo_orders` forever, even
        across a mode-pill switch away from sim or a brand-new sim run.

        Reuses the EXACT mechanism the ordinary operator Kill button
        and the MCP cancel_order tool already use —
        `PaperTradeEngine.cancel_paper_order()` — rather than writing a
        second, independent AlgoOrder-status-transition path. Passing
        `source="sim_stop"` (see `_CANCEL_SOURCE_LABELS` in paper.py)
        writes `status='CANCELLED'` plus a detail/event note that
        correctly says the sim session ended, distinct from an
        operator-clicked Kill. `cancel_paper_order` itself is sync and
        schedules its DB write via `asyncio.create_task(...)` — the
        exact same sync-calling-async convention this method's own
        caller (`_internal_stop`) already relies on for
        `_flush_recording()` below; `cancel_paper_order` swallows a
        missing event loop with its own `except RuntimeError: pass`.

        Returns the pre-cancel open-order snapshot (not a live re-read)
        so the caller can still log an accurate "N open orders at stop
        time" count — re-querying `open_order_details()` after this
        runs would report 0.
        """
        stale_open_orders = self._paper.open_order_details()
        for o in stale_open_orders:
            algo_order_id = o.get("algo_order_id")
            if algo_order_id is None:
                continue
            try:
                self._paper.cancel_paper_order(algo_order_id, source="sim_stop")
            except Exception as e:
                logger.warning(
                    f"[SIM] could not finalize stale open order "
                    f"{algo_order_id} on stop: {e}"
                )
        return stale_open_orders

    def _finalize_iteration(self, reason: str, note: str) -> list[dict]:
        """Shared teardown for every path that ends a sim iteration: revert
        the settings this run mutated, force-finalize any order still OPEN,
        write a terminal tick-log entry, best-effort-flush the recording
        buffer, and nudge the live performance loop. Extracted from
        `_internal_stop` (Sprint 12) so `_run_loop`'s own crash handler and
        `_check_auto_complete` get the same teardown `_internal_stop`
        always gave a normal operator Stop.

        Deliberately does NOT touch `self.active` or `self._task` —
        callers differ on how/whether to cancel the task. `_internal_stop`
        cancels an external, still-referenced task. `_check_auto_complete`
        also self-cancels its own currently-running task (pre-existing
        behaviour, unchanged here) — that cancellation only actually
        takes effect at the loop's next `await`, so it does not race this
        synchronous method. `_run_loop`'s own crash handler must never
        attempt self-cancellation at all, since it is already running
        INSIDE the coroutine `self._task` wraps. All three callers already
        set `self.active = False` themselves at the appropriate point in
        their own control flow.
        """
        self._revert_settings()
        # Any order still OPEN at stop time would otherwise be abandoned
        # forever — see _sd_finalize_stale_open_orders's own docstring.
        stale_open_orders = self._sd_finalize_stale_open_orders()
        self._record_tick(kind=reason, moves=[], changes=[], note=note)
        # Recording — emit a terminal event with summary numbers before
        # the buffer flushes. The flush itself is fire-and-forget via
        # asyncio.create_task because the callers of this method are sync
        # (or, for the crash handler, already inside an except block) and
        # the DB writer is async; we don't want to block the operator's
        # UI on a JSONB insert.
        #
        # The normal-stop event kind stays the literal "sim_stop" (not
        # "sim_stopped") to keep _internal_stop's own recorded payload
        # byte-identical to its pre-Sprint-12 shape — nothing today reads
        # this kind string, but there is no reason to rename an existing,
        # already-shipped recording event as a side effect of this
        # refactor. The two reasons that never existed before this sprint
        # ("failed", "completed") get their own distinct kind.
        if self._recording_active:
            record_kind = "sim_stop" if reason == "stopped" else f"sim_{reason}"
            self._record(record_kind, {
                "tick_index":     self.tick_index,
                "positions_left": len(self._positions_rows),
                "open_orders":    len(stale_open_orders),
            })
            try:
                import asyncio
                asyncio.create_task(self._flush_recording())
            except Exception as e:
                logger.error(f"[SIM] could not schedule recording flush: {e}")
        # Nudge the live performance loop so the live engine resumes its
        # run_cycle() within one broker round-trip instead of waiting for
        # the next 5-min boundary. Without this, a sim auto_stop left
        # neither engine running for up to 5 minutes — agents that should
        # have fired in the gap silently missed their window. Best-effort
        # import (background.py may not be loaded in unit-test contexts).
        try:
            from backend.api.background import kick_performance
            kick_performance()
        except Exception as exc:
            logger.debug(f"[SIM] kick_performance failed: {exc}")
        return stale_open_orders

    async def _internal_stop(self) -> dict:
        """
        Per-iteration shutdown. Called from `_run_loop` when an
        auto-stop condition trips (book empty / time_limit / global
        auto_stop), and from the public `stop()` after the scheduler
        is cancelled. Does NOT touch the scheduler — the scheduler
        observes `self.active == False` and rolls over to the next
        iteration.

        Sprint 14 (D3) — became `async` so it can release the
        system-wide sim/replay session lock. Releases ONLY when
        `not self._run_active` — during a multi-iteration run (started
        via `start_run()`) `_run_active` stays True across every
        iteration boundary, and the session is owned by the SCHEDULER
        for the whole run, not by any one iteration's own
        `start()`/`_internal_stop()` pair. `stop()` (external, ends the
        whole run) flips `_run_active` False BEFORE calling this, so the
        release still happens correctly there.
        """
        if not self.active:
            return self.snapshot()
        self.active = False
        if self._task and not self._task.done():
            self._task.cancel()
        self._task = None
        self._finalize_iteration(
            "stopped", f"Stopped after {self.tick_index} ticks",
        )
        if not self._run_active:
            await self._sd_release_own_session(
                summary=await self._sd_compute_session_summary(),
            )
        logger.warning(f"[SIM] Stopped after {self.tick_index} ticks")
        return self.snapshot()

    async def _flush_recording(self) -> None:
        """Persist the in-memory recording buffer as one SimRecording row.
        Called from _internal_stop when record_mode was set at start().
        Buffer is captured here (not from instance state) so a fast-follow
        start() doesn't race the flush with a fresh buffer."""
        if not self._recording_events:
            self._recording_active = False
            return
        events = self._recording_events
        label  = self._recording_label
        owner  = self._recording_owner_id
        scen   = self.scenario_slug
        seed   = self.seed_mode
        started = self._recording_started_at
        ended   = datetime.now()
        # Wipe instance buffer immediately so a follow-on start() begins
        # with a clean recording state.
        self._recording_active     = False
        self._recording_events     = []
        self._recording_label      = ""
        self._recording_owner_id   = None
        self._recording_started_at = None

        try:
            from backend.api.database import async_session
            from backend.api.models import SimRecording
            duration = (ended - started).total_seconds() if started else 0.0
            row = SimRecording(
                label=label or f"{scen or 'sim'} @ {started.isoformat(timespec='seconds') if started else ''}",
                scenario=scen,
                seed_mode=seed,
                started_at=started or ended,
                ended_at=ended,
                duration_sec=round(duration, 3),
                tick_count=self.tick_index,
                event_count=len(events),
                payload={"events": events},
                owner_user_id=owner,
            )
            async with async_session() as s:
                s.add(row)
                await s.commit()
                await s.refresh(row)
            logger.info(
                f"[SIM] Recording flushed — id={row.id} events={len(events)} "
                f"duration={duration:.1f}s label={label!r}"
            )
        except Exception as e:
            logger.error(f"[SIM] Recording flush failed: {e}")

    def step(self) -> dict:
        """Apply one tick (for deterministic debugging)."""
        assert_enabled()
        if not self.scenario:
            raise SimGuardError("No scenario loaded. Call start(...) first.")
        self._apply_next_tick()
        return self.snapshot()

    async def _sd_check_global_cap(self, auto_stop: Any) -> bool:
        """Return True (and stop) if the global wall-clock cap has been hit.

        Sprint 14 (D3) — became `async` (was sync) purely so it can
        `await self._internal_stop()`, which itself became `async` to
        release the session lock. Its only caller, `_run_loop()`, is
        already `async` and already awaits its sibling
        `_sd_check_iteration_cap()` the same way, so this is a small,
        contained change.
        """
        if datetime.now() - self.started_at > auto_stop:
            logger.warning(f"[SIM] Auto-stop after {auto_stop}")
            if not self.iteration_end_reason:
                self.iteration_end_reason = "auto_stop"
            await self._internal_stop()
            return True
        return False

    async def _sd_check_iteration_cap(self) -> bool:
        """Return True (and stop) if the per-iteration time cap has been hit."""
        if not (self.iteration_max_minutes and self.iteration_started_at):
            return False
        elapsed = (datetime.now() - self.iteration_started_at).total_seconds() / 60.0
        if elapsed < self.iteration_max_minutes:
            return False
        self.iteration_end_reason = "time_limit"
        if self.iteration_force_close and self._positions_rows:
            try:
                await self._force_close_open_positions("iteration time_limit")
            except Exception as e:
                logger.error(f"[SIM] force-close failed: {e}")
        await self._internal_stop()
        return True

    async def _sd_release_session_on_natural_end(self) -> None:
        """Release the session-ownership lock for a sim that ended
        WITHOUT going through `_internal_stop()` — natural completion
        (`_check_auto_complete`) or a loop crash (this method's own
        caller, `_run_loop`'s except block). Both of those set
        `self.active = False` and call `_finalize_iteration()` directly,
        bypassing `_internal_stop()` entirely, so without this helper a
        naturally-completed or crashed sim would hold the system-wide
        lock forever within that process's lifetime (the stale-session
        boot recovery only helps across a RESTART, not within one).

        Same `not self._run_active` gate as `_internal_stop()` — a
        mid-run iteration ending this way must not release the session
        the scheduler still owns for the rest of the multi-iteration run.
        """
        if not self._run_active:
            await self._sd_release_own_session(
                summary=await self._sd_compute_session_summary(),
            )

    async def _run_loop(self) -> None:
        """Async loop driving the scenario at `rate_ms` cadence.

        Sets `self.iteration_end_reason` to the reason this iteration
        terminated so `_iteration_scheduler` knows whether to roll over
        to the next iteration or treat the run as failed.
        """
        try:
            auto_stop = _auto_stop_after()
            while self.active:
                if await self._sd_check_global_cap(auto_stop):
                    return
                if await self._sd_check_iteration_cap():
                    return
                self._apply_next_tick()
                await self._run_cycle_once()
                await asyncio.sleep(self.rate_ms / 1000)
        except asyncio.CancelledError:
            pass
        except Exception as e:
            logger.error(f"[SIM] Loop crashed: {e}")
            if not self.iteration_end_reason:
                self.iteration_end_reason = "failed"
            # self.active may already be False here: _check_auto_complete
            # (called synchronously from inside _apply_next_tick, further
            # up this same try block) already finalized this iteration
            # earlier in the SAME pass through the while-loop body before
            # this crash happened on a later statement (e.g. inside
            # _run_cycle_once or asyncio.sleep). Finalizing a second time
            # would double the tick-log entry, the recording event and
            # the kick_performance nudge for one iteration ending.
            already_finalized = not self.active
            self.active = False
            if not already_finalized:
                # Run the same teardown _internal_stop() gives a normal
                # operator Stop (Sprint 12). This except block is running
                # INSIDE the coroutine that owns it, so cancelling its
                # own wrapping task from here would be pointless (we're
                # about to return anyway) — _finalize_iteration
                # deliberately never touches the task reference, so no
                # such call happens here. Wrapped in its own try/except
                # so a secondary failure inside finalize (e.g. a DB
                # error reverting settings) can never escape _run_loop
                # — nothing awaits this task's result, but failing to
                # contain it here would still leave an unretrieved
                # exception sitting on the task.
                try:
                    self._finalize_iteration("failed", f"Loop crashed: {e}")
                except Exception as finalize_exc:
                    logger.error(
                        f"[SIM] finalize-on-crash itself failed: {finalize_exc}"
                    )
                # Sprint 14 (D3) — _check_auto_complete already finalized
                # a flow that takes the already_finalized branch above, so
                # the release there (see _check_auto_complete itself) is
                # the one that fires. This branch covers the genuine crash
                # case, which never goes through _internal_stop().
                try:
                    await self._sd_release_session_on_natural_end()
                except Exception as rel_exc:
                    logger.error(
                        f"[SIM] session release on crash failed: {rel_exc}"
                    )

    @staticmethod
    def _sd_build_close_record(row: dict, reason: str) -> dict | None:
        """Build an AlgoOrder close-record dict for one position row.
        Returns None when qty == 0 (nothing to close).

        Sprint 22a — `session_id` stamped from `execution.get_current_
        history_id()`, same as every other sim-mode AlgoOrder write."""
        from datetime import datetime as _dt, timezone as _tz
        from backend.api.routes.execution import get_current_history_id

        qty = int(row.get("quantity") or 0)
        if qty == 0:
            return None
        side = "SELL" if qty > 0 else "BUY"
        fill = float(row.get("last_price") or 0.0)
        sym  = str(row.get("tradingsymbol") or "")
        acct = str(row.get("account") or "")
        return {
            "account":          acct,
            "symbol":           sym,
            "exchange":         exch_or_default(row.get("exchange")),
            "transaction_type": side,
            "quantity":         abs(qty),
            "initial_price":    fill,
            "fill_price":       fill,
            "status":           "FILLED",
            "mode":             "sim",
            "engine":           "sim",
            "detail":           f"[SIM] force-close ({reason}) {side} {abs(qty)} {sym} @ ₹{fill:.2f}",
            "filled_at":        _dt.now(_tz.utc),
            "created_at":       _dt.now(_tz.utc),
            "session_id":       get_current_history_id(),
        }

    async def _force_close_open_positions(self, reason: str) -> int:
        """
        Write synthetic close orders against every remaining open position
        at last_price. Called when an iteration hits its time_limit with
        positions still open. Returns the number of synthetic closes written.
        """
        from backend.api.database import async_session
        from backend.api.models import AlgoOrder
        from sqlalchemy import insert

        closes: list[dict] = []
        for row in list(self._positions_rows):
            rec = self._sd_build_close_record(row, reason)
            if rec is not None:
                closes.append(rec)

        # Clear the position rows BEFORE the DB insert so a tick crossing
        # the boundary doesn't see them. Re-add on insert failure.
        snapshot = list(self._positions_rows)
        self._positions_rows.clear()

        if not closes:
            return 0

        try:
            async with async_session() as s:
                await s.execute(insert(AlgoOrder), closes)
                await s.commit()
        except Exception as e:
            logger.error(f"[SIM] force-close insert failed: {e}")
            self._positions_rows.extend(snapshot)
            return 0

        logger.warning(f"[SIM] Force-closed {len(closes)} positions ({reason})")
        return len(closes)

    # ─── Iteration-mode scheduler ──────────────────────────────────────
    def _sd_validate_run_params(
        self, iterations: int, regimes: list[str],
    ) -> None:
        """Raise SimGuardError if start_run parameters are invalid."""
        if self.active or self._run_active:
            raise SimGuardError("Sim is already running — stop it first.")
        if iterations < 1:
            raise SimGuardError("iterations must be >= 1")
        if not regimes:
            raise SimGuardError("regimes list cannot be empty")
        for r in regimes:
            if not get_scenario(r):
                raise SimGuardError(f"Unknown regime '{r}'")

    @staticmethod
    def _sd_build_iter_plan(
        iterations: int, regimes: list[str], seed: int | None,
    ) -> list[tuple[str, int | None]]:
        """Build the (regime, iter_seed) plan for all iterations."""
        plan: list[tuple[str, int | None]] = []
        for idx in range(iterations):
            regime = regimes[idx % len(regimes)]
            iter_seed = (seed + idx) if seed is not None else None
            plan.append((regime, iter_seed))
        return plan

    async def start_run(self, *, iterations: int, max_minutes: int,
                        regimes: list[str], agent_ids: list[int] | None,
                        seed: int | None, force_close_on_timeout: bool,
                        seed_mode: str, rate_ms: int | None,
                        spread_pct: float | None,
                        custom_positions: list[dict] | None,
                        inputs: list[str] | None = None,
                        accounts: list[str] | None = None,
                        run_name: str | None = None) -> dict:
        """
        Multi-iteration entry point. The driver runs `iterations` scenarios
        sequentially, round-robining through `regimes`. Each iteration:
          - Persists a SimIteration DB row (started_at, regime, seed)
          - Calls start() to initialize state and spawn _run_loop
          - Waits until _run_loop exits (book_empty / time_limit / failed)
          - Updates the SimIteration row (ended_at, end_reason, summary)
          - Brief pause before the next iteration

        Caller's POST returns immediately with the run snapshot; iterations
        play out in a background asyncio task.
        """
        assert_enabled()
        self._sd_validate_run_params(iterations, regimes)
        plan = self._sd_build_iter_plan(iterations, regimes, seed)

        # Sprint 14 (D3) — acquire the session ONCE for the whole
        # multi-iteration run, before `_run_active` flips True. Each
        # individual iteration's own `self.start(..., _session_held=True)`
        # call below (in `_iteration_scheduler()`) skips acquiring.
        # Anonymous (user=None, role=None) — `start_run()` is not one of
        # this sprint's route-wiring targets (`/api/simulator/start` and
        # `/api/replay/start`/`/stop`), so no caller identity is threaded
        # in here; mutual exclusion is still fully enforced, only
        # attribution is anonymous for a batch run. See the Sprint 14
        # handback report for this design decision.
        await self._sd_acquire_session_or_raise(None, None, force=False)

        self._run_active = True
        self.parent_run_id = None
        self.iterations_total = iterations
        self.iteration_force_close = bool(force_close_on_timeout)
        self.iteration_max_minutes = int(max_minutes)

        # Operator-supplied run name — sets the slug prefix for every
        # iteration in this run. Stash on self so _build_iteration_slug
        # can read it without threading the arg through every call.
        self.run_name = (run_name or '').strip() or None

        # Stash per-iteration start params so we can pass them through
        # to start() for each iteration without re-resolving.
        self._iter_start_params = {
            "agent_ids":        agent_ids,
            "seed_mode":        seed_mode,
            "rate_ms":          rate_ms,
            "spread_pct":       spread_pct,
            "custom_positions": custom_positions,
            "inputs":           inputs,
            "accounts":         accounts,
        }
        self._iter_plan = plan

        self._scheduler_task = asyncio.create_task(
            self._iteration_scheduler(), name="sim-iteration-scheduler",
        )
        return self.snapshot()

    async def _sd_insert_iteration_row(
        self, slug: str, regime: str, iter_seed: int | None, idx: int,
    ) -> Optional[int]:
        """Insert a SimIteration DB row for a single iteration and return its id."""
        from backend.api.database import async_session
        from backend.api.models import SimIteration
        from datetime import datetime as _dt, timezone as _tz
        import json as _json

        try:
            async with async_session() as s:
                rec = SimIteration(
                    slug=slug,
                    parent_run_id=self.parent_run_id,
                    iteration_index=idx,
                    iterations_total=self.iterations_total,
                    regime=regime,
                    seed=iter_seed,
                    started_at=_dt.now(_tz.utc),
                    params_json=_json.dumps({
                        **self._iter_start_params,
                        "regime":      regime,
                        "seed":        iter_seed,
                        "max_minutes": self.iteration_max_minutes,
                        "force_close": self.iteration_force_close,
                    }, default=str),
                )
                s.add(rec)
                await s.commit()
                await s.refresh(rec)
                row_id = rec.id
                if self.parent_run_id is None:
                    self.parent_run_id = rec.id
                return row_id
        except Exception as e:
            logger.error(f"[SIM] SimIteration insert failed: {e}")
            return None

    async def _sd_finalize_aborted_iteration(
        self,
        row_id: Optional[int],
        end_reason: str,
        crash_msg: str = "",
    ) -> None:
        """Finalize an in-flight iteration row when scheduler is cancelled or crashes."""
        if row_id is None:
            return
        reason = self.iteration_end_reason or end_reason
        try:
            from backend.api.algo.mode_session_summary import compute_session_summary
            # `total_fees=0.0` — preserves the pre-extraction behaviour of
            # `_compute_iteration_summary()`'s own default (no DB fee
            # query on an aborted/cancelled iteration).
            summary = await compute_session_summary(
                mode="sim",
                session_started_at=self.iteration_started_at,
                tick_index=self.tick_index,
                positions_rows=self._positions_rows,
                regime=self.iteration_regime,
                total_fees=0.0,
                pnl_history=self._pnl_history,
                price_history=self._sd_benchmark_price_series(),
                extra={"lifespan_exhausted_agents": list(
                    self._sim_alert_state.get('lifespan_exhausted_agents') or []
                )},
            )
        except Exception:
            err = crash_msg or "summary computation failed during cancel"
            summary = {"error": err}
        await self._finalize_iteration_row(row_id, end_reason=reason, summary=summary)

    async def _iteration_scheduler(self) -> None:
        """Outer task that walks `_iter_plan` sequentially."""
        from datetime import datetime as _dt

        in_flight_row_id: Optional[int] = None
        try:
            for idx, (regime, iter_seed) in enumerate(self._iter_plan, 1):
                self.iteration_index = idx
                self.iteration_regime = regime
                slug = self._build_iteration_slug(regime, idx)

                row_id = await self._sd_insert_iteration_row(slug, regime, iter_seed, idx)
                in_flight_row_id = row_id
                self.current_sim_iteration_id = row_id
                self.iteration_end_reason = None
                self.iteration_started_at = _dt.now()
                self._sim_alert_state['shadow_lifespan'] = {}
                self._sim_alert_state['lifespan_exhausted_agents'] = []

                params = dict(self._iter_start_params)
                try:
                    # Sprint 22a fix (pre-existing S14 defect found during
                    # investigation) — `start()` is `async`; calling it
                    # without `await` only ever constructed an un-awaited
                    # coroutine, so NO iteration actually ever ran (`self.
                    # active` stayed False, the `while self.active` loop
                    # below exited on its first check). `_session_held=True`
                    # is required too — `start_run()` already acquired the
                    # session once for the whole run; without this flag
                    # each iteration would try to acquire it again and
                    # raise `ModeSessionConflict` against its own run.
                    await self.start(
                        regime,
                        rate_ms=params.get("rate_ms") or 2000,
                        seed_mode=params.get("seed_mode") or "live",
                        only_agent_ids=params.get("agent_ids"),
                        spread_pct=params.get("spread_pct"),
                        custom_positions=params.get("custom_positions"),
                        walk_seed=iter_seed,
                        inputs=params.get("inputs"),
                        accounts=params.get("accounts"),
                        _session_held=True,
                    )
                except SimGuardError as e:
                    logger.warning(f"[SIM] iteration {idx} start failed: {e}")
                    self.iteration_end_reason = "failed"
                    await self._finalize_iteration_row(row_id, end_reason="failed",
                                                       summary={"error": str(e)})
                    in_flight_row_id = None
                    continue

                while self.active:
                    await asyncio.sleep(0.3)

                if not self.iteration_end_reason:
                    self.iteration_end_reason = (
                        "book_empty" if not self._positions_rows else "scenario_complete"
                    )

                from backend.api.algo.mode_session_summary import compute_session_summary
                summary = await compute_session_summary(
                    mode="sim",
                    session_started_at=self.iteration_started_at,
                    tick_index=self.tick_index,
                    positions_rows=self._positions_rows,
                    regime=self.iteration_regime,
                    pnl_history=self._pnl_history,
                    price_history=self._sd_benchmark_price_series(),
                    extra={"lifespan_exhausted_agents": list(
                        self._sim_alert_state.get('lifespan_exhausted_agents') or []
                    )},
                )
                await self._finalize_iteration_row(
                    row_id, end_reason=self.iteration_end_reason, summary=summary,
                )
                in_flight_row_id = None
                await asyncio.sleep(0.5)
        except asyncio.CancelledError:
            logger.warning("[SIM] Iteration scheduler cancelled")
            await self._sd_finalize_aborted_iteration(in_flight_row_id, "stopped")
        except Exception as e:
            logger.error(f"[SIM] Scheduler crashed: {e}")
            await self._sd_finalize_aborted_iteration(
                in_flight_row_id, "failed", crash_msg=str(e),
            )
        finally:
            self._run_active = False
            self._scheduler_task = None
            # Sprint 22a fix (pre-existing S14 defect found during
            # investigation) — `start_run()` acquires the system-wide
            # session ONCE for the whole run, but neither `_internal_stop()`
            # nor `_check_auto_complete()` ever releases it for a
            # multi-iteration run (both gate their own release on `not
            # self._run_active`, which stays True for every iteration
            # boundary EXCEPT this one, reached only once, after the
            # entire plan has been walked or the scheduler itself was
            # cancelled/crashed). Without this, a successfully-completed
            # multi-iteration run leaked the lock forever (within this
            # process's lifetime).
            await self._sd_release_own_session()

    def _build_iteration_slug(self, regime: str, idx: int) -> str:
        """Iteration slug. When the operator supplied a `run_name`, use it
        as the prefix so every iteration in the run carries the operator's
        chosen label (e.g. `weekend-stress-iter-01`). Otherwise fall back
        to the legacy `<regime>-<HHMM>-<NN>` format that reads the regime
        + a short clock stamp at a glance.
        """
        prefix = (getattr(self, "run_name", "") or "").strip()
        if prefix:
            # Lowercase, replace whitespace+slash with '-', strip everything
            # but [a-z0-9-_] so the slug stays URL-safe.
            import re as _re
            slug_prefix = _re.sub(r"[^a-z0-9_-]+", "-", prefix.lower()).strip("-")
            if slug_prefix:
                return f"{slug_prefix}-iter-{idx:02d}"
        ts = datetime.now().strftime("%H%M")
        return f"{regime}-{ts}-{idx:02d}"

    # `_compute_iteration_summary()` / `_compute_iteration_fees()` were
    # extracted to `backend.api.algo.mode_session_summary.
    # compute_session_summary()` (Sprint 27) — the shared function both
    # `SimDriver` and `ReplayDriver` call. See that module's own
    # docstring. Both call sites above pass `mode="sim"`,
    # `positions_rows=self._positions_rows` (sim's own live book) and
    # `self.iteration_started_at`/`self.iteration_regime` as the
    # mode-specific parameters that used to be hardcoded in these two
    # now-removed methods.

    async def _finalize_iteration_row(self, row_id: Optional[int], *,
                                       end_reason: str, summary: dict) -> None:
        if row_id is None:
            return
        from backend.api.database import async_session
        from backend.api.models import SimIteration
        from sqlalchemy import update
        from datetime import datetime as _dt, timezone as _tz
        import json as _json
        try:
            async with async_session() as s:
                await s.execute(
                    update(SimIteration).where(SimIteration.id == row_id).values(
                        ended_at=_dt.now(_tz.utc),
                        end_reason=end_reason,
                        summary_json=_json.dumps(summary, default=str),
                    )
                )
                await s.commit()
        except Exception as e:
            logger.error(f"[SIM] SimIteration finalize failed: {e}")

    # Long-lived alert_state for the simulator — kept separate from the real
    # background task's state so rate-history and suppression don't cross.
    _sim_alert_state: dict = {"sim_mode": True}

    async def _run_cycle_once(self) -> None:
        """Invoke the agent engine against the current sim state."""
        try:
            from backend.api.algo.agent_engine import run_cycle
            from backend.api.routes.algo import _broadcast_event
            from backend.shared.helpers.date_time_utils import (
                timestamp_display, timestamp_indian,
            )

            sum_h, sum_p, df_m = self.dataframes()
            ctx = {
                "sum_holdings":   sum_h,
                "sum_positions":  sum_p,
                "df_margins":     df_m,
                # Watchlist rows from the sim driver flow through to
                # the agent evaluator's Context.watchlist_rows field so
                # agents conditioning on `watchlist.*` scopes can fire.
                "watchlist_rows": list(self._watchlist_rows),
                "now":            timestamp_indian(),
                "ist_display":    timestamp_display(),
                "seg_state":      {},
                "segments":       [],
                "alert_state":    self._sim_alert_state,
                "sim_mode":       True,
                # Simulated clock + segment flags — picked up by run_cycle →
                # _build_context so time-aware agents evaluate against the
                # scenario's market state, not wall-clock time.
                "market_state":   dict(self.market_state),
            }
            # Isolated ("Run in Simulator" per-agent) runs want every tick
            # to fire so the operator gets immediate feedback — they bypass
            # suppression. General sim runs keep suppression on so the same
            # breach doesn't fire on every tick.
            isolated = bool(self.only_agent_ids)
            await run_cycle(
                ctx, _broadcast_event,
                only_agent_ids=self.only_agent_ids,
                bypass_schedule=True,
                bypass_suppression=isolated,
            )
        except Exception as e:
            logger.error(f"[SIM] run_cycle failed: {e}")

    # ── Tick + move application ──────────────────────────────────────

    def _sd_check_phase_change(self, tick: dict) -> None:
        """Record a phase-change tick entry when the scenario phase transitions."""
        phase = tick.get("phase")
        if phase and phase != getattr(self, "_last_phase", None):
            self._record_tick(kind="phase-change", moves=[], changes=[],
                              note=f"phase → {phase}")
            self._last_phase = phase

    def _sd_apply_tick_moves(self, tick: dict) -> tuple[list[dict], list[dict]]:
        """Apply moves or legacy patch from a tick; returns (moves, changes)."""
        moves = tick.get("moves") or []
        if not moves and tick.get("patch"):
            return moves, self._apply_legacy_patch(tick["patch"])
        return moves, self._apply_moves(moves)

    def _apply_next_tick(self) -> None:
        """Apply the next tick in the scenario (wraps at end)."""
        if not self.scenario:
            return
        ticks = self.scenario.get("ticks", []) or []
        if not ticks:
            return
        tick = ticks[self.tick_index % len(ticks)]

        # Regime-switch annotation — log when the phase changes between
        # ticks so the operator can see "calm → crash" in the tick log.
        self._sd_check_phase_change(tick)

        # A tick may carry `moves` (Model B, price-level) or `patch` (legacy
        # aggregate). We support both — moves take precedence.
        moves, changes = self._sd_apply_tick_moves(tick)

        self.tick_index += 1
        self._record_tick(kind="tick", moves=moves, changes=changes)
        self._capture_price_history()
        self._record("tick", {
            "tick_index": self.tick_index,
            "moves":      moves,
            "changes":    [
                {k: v for k, v in c.items() if k != "row"}
                for c in (changes or [])
            ],
        })
        self._paper.step()
        self._sd_sample_pnl_history()
        self._check_auto_complete()

    def _sd_sample_pnl_history(self) -> None:
        """Append this tick's cumulative total P&L (the SAME metric
        `_gross_pnl_from_positions()` sums for `total_pnl_remaining` —
        total P&L including still-open positions) to the in-memory
        `_pnl_history` series. Sampled AFTER `self._paper.step()` so it
        reflects this tick's fills.

        Best-effort — a failure here must never abort the tick loop;
        degrades to a skipped sample (never raises), same discipline
        `_check_auto_complete()`'s own callers rely on."""
        try:
            from backend.api.algo.mode_session_summary import _gross_pnl_from_positions
            total_pnl, _hung = _gross_pnl_from_positions(self._positions_rows)
            self._pnl_history.append((self.tick_index, total_pnl))
        except Exception as e:
            logger.debug(f"[SIM] pnl_history sample failed: {e}")


    def _ref_now(self) -> datetime:
        """Wall clock + simulated offset. Used everywhere we previously
        called `datetime.now()` directly for derivative pricing — keeps
        DTE consistent with the `advance_clock` primitive."""
        return datetime.now() + timedelta(minutes=self._sim_clock_offset_minutes)

    def _refresh(self, section: str, row: dict) -> None:
        if section == "positions":
            _recompute_position_row(row, self.spread_pct)
        elif section == "holdings":
            _recompute_holding_row(row)
        elif section == "watchlist":
            # Watchlist rows: just refresh bid/ask from the new
            # last_price + spread. Day-change derives from close_price
            # the same way holdings does.
            lp    = float(row.get("last_price") or 0)
            close = float(row.get("close_price") or 0) or None
            half  = max(0.0, float(self.spread_pct)) / 2.0
            row["bid"] = lp * (1.0 - half) if lp else 0.0
            row["ask"] = lp * (1.0 + half) if lp else 0.0
            if close:
                row["day_change"]            = lp - close
                row["day_change_percentage"] = (lp - close) / close

    # ── Recording layer ───────────────────────────────────────────────

    def _record(self, kind: str, payload: dict) -> None:
        """Append one event to the recording buffer with a `t` offset
        measured in seconds from `_recording_started_at`. Called from
        every state-mutating path when record_mode is on. Silent no-op
        when not recording so the per-event cost stays at one bool check.

        Called from:
          - SimDriver._apply_next_tick (every tick)
          - _forward_chase_event (when chase fills / unfills / modifies)
          - external hooks for agent fires + actions (added in Phase 2c)

        Payload is stored as-is in the buffer; recipients should keep
        it serialisable (primitives, lists, dicts of the same).
        """
        if not self._recording_active or self._recording_started_at is None:
            return
        from datetime import datetime as _dt
        t = (_dt.now() - self._recording_started_at).total_seconds()
        self._recording_events.append({
            "t":       round(t, 3),
            "kind":    kind,
            "payload": payload,
        })

    # `place_sim_gtt`/`cancel_sim_gtt`/`list_sim_gtts`/`_check_sim_gtts`/
    # `_on_gtt_trigger` removed (Bracket/Template-GTT removal, T3.2,
    # 2026-11) — these were the SimDriver-level facade over
    # `backend.api.algo.sim.gtt_book.SimGttBook`, deleted in the same
    # sub-sprint. The template-attach fan-out that populated the book
    # was already removed (T3.1); nothing placed a sim GTT any more.

    # ── Paper-trade chase engine (delegated to PaperTradeEngine) ─────

    def register_open_order(self, order: dict) -> None:
        """
        Called by `_sim_paper_trade` after the initial AlgoOrder row is
        persisted. Forwards into the PaperTradeEngine the driver was
        constructed with — kept on SimDriver as a thin facade so
        existing callers (`actions.py::_write_sim_order`) don't need to
        know the engine was lifted out.
        """
        self._paper.register_open_order(order)

    def _forward_chase_event(self, evt: dict) -> None:
        """
        Translate PaperTradeEngine events into the simulator's tick-log
        shape so the Simulator log panel keeps rendering chase progress
        the same way it always has. Mode 2's standalone PaperTradeEngine
        keeps its own buffer; only the simulator forwards into the
        scenario tick stream.
        """
        order = evt.get("order") or {}
        self._tick_log.append({
            "ts":         evt.get("ts") or datetime.now().isoformat(timespec="seconds"),
            "tick_index": self.tick_index,
            "scenario":   self.scenario_slug,
            "kind":       evt.get("kind"),
            "moves":      [],
            "changes":    [],
            "note":       evt.get("note"),
            "order":      order,
        })
        # Recording — capture chase lifecycle events (placed / filled /
        # modified / unfilled). The downstream replay driver re-emits
        # these into the same tick log so the operator sees identical
        # chase pills + Activity log entries during playback.
        self._record(f"chase_{evt.get('kind') or 'event'}", {
            "order": order,
            "note":  evt.get("note"),
        })

    def _check_auto_complete(self) -> None:
        """
        Halt the sim when there's nothing left to simulate. Two triggers:
          - _positions_rows is empty (every position closed out — either
            via chase fills or a symbol filter that matched nothing), AND
          - no OPEN sim orders remain (so we're not mid-chase)
        Records a 'completed' entry in the tick log (via the shared
        _finalize_iteration teardown) so the operator sees why the loop
        exited.
        """
        if not self.active:
            return
        if self._positions_rows or self._paper.has_open_orders():
            return
        logger.warning("[SIM] Auto-completed — no positions remaining")
        self.active = False
        if self._task and not self._task.done():
            self._task.cancel()
        self._task = None
        # Same teardown _internal_stop() gives a normal operator Stop
        # (Sprint 12). Also records the terminal "completed" tick-log
        # entry — this REPLACES the old standalone _record_tick call
        # that used to sit here; do not restore it, or "completed" would
        # be recorded twice.
        self._finalize_iteration(
            "completed",
            "Simulation complete — no positions left to simulate.",
        )
        # Sprint 14 (D3) — this method is sync and never goes through
        # _internal_stop(), so without this the session-ownership lock
        # would be held forever (within this process's lifetime) once a
        # sim naturally runs out of positions to simulate. Fire-and-forget
        # via asyncio.create_task — same convention _finalize_iteration()
        # already uses just above for _flush_recording(). Gated the same
        # way _internal_stop() is: never release mid-multi-iteration-run.
        if not self._run_active and self._session_value is not None:
            try:
                # `_sd_release_with_computed_summary()` — this method is
                # sync, so the summary computation (async) is scheduled
                # inside the same fire-and-forget task as the release
                # itself, not awaited here.
                asyncio.create_task(self._sd_release_with_computed_summary())
            except Exception as e:
                logger.debug(f"[SIM] could not schedule session release: {e}")

    def _change(self, section: str, row: dict, prev: float, new: float,
                *, reason: str) -> dict:
        return {
            "section": section,
            "account": row.get("account"),
            "symbol":  row.get("tradingsymbol", ""),
            "col":     "last_price",
            "prev":    prev,
            "next":    new,
            "delta":   new - prev,
            "reason":  reason,
            # Derived bid/ask included so the tick log panel can show the
            # spread that each position currently quotes.
            "bid":     row.get("bid"),
            "ask":     row.get("ask"),
        }

    # ── Legacy aggregate patch (kept so older scenarios still work) ───

    def _apply_legacy_patch(self, patch: dict) -> list[dict]:
        """
        Apply a flat-dotted-key patch (old Model-A shape). Kept so scenarios
        written before the price-driver cutover keep working — the sim
        mutates the per-symbol state if the row exists, else synthesises an
        aggregate stub row.
        """
        changes: list[dict] = []
        for key, val in patch.items():
            parts = key.split(".", 2)
            if len(parts) != 3:
                logger.warning(f"[SIM] malformed legacy patch key '{key}'")
                continue
            section, account, col = parts
            rows = {
                "holdings":  self._holdings_rows,
                "positions": self._positions_rows,
                "margins":   self._margins_rows,
            }.get(section)
            if rows is None:
                logger.warning(f"[SIM] unknown section '{section}' in patch")
                continue
            match = next((r for r in rows if r.get("account") == account), None)
            if match is None:
                match = {"account": account}
                rows.append(match)
            prev = match.get(col)
            match[col] = val
            changes.append({
                "section": section, "account": account, "symbol": "",
                "col": col, "prev": prev, "next": val,
                "delta": (val - prev) if isinstance(prev, (int, float)) and isinstance(val, (int, float)) else None,
                "reason": "legacy-patch",
            })
        return changes


    def seed_live(self, user_id: int | None = None,
                  accounts: list[str] | None = None) -> dict:
        """
        Snapshot holdings + positions + margins from the real book into
        the driver's `_live_snapshot` field. Holdings are included so
        the simulator can exercise day_pct / day_rate_abs / day_rate_pct
        agents that condition on holdings P&L.

        `accounts` (optional) scopes the snapshot to only the listed
        account codes (e.g. ["ZG0790"]). None or [] = all loaded
        accounts (historical behaviour). The filter is applied AFTER
        the broker fetch so the @for_all_accounts decorator still
        runs as designed; we just drop unwanted rows from the
        snapshot.

        When `user_id` is given, additionally fetches that user's
        watchlists and seeds zero-qty rows for every watchlist item so
        the sim can drive watchlist symbol prices independent of the
        operator's actual book. Watchlist rows live in their own
        `watchlist` section; move primitives address them via
        `watchlist.<list_name>.<symbol>` scopes.

        Note: when called from sync paths (e.g. SimDriver.start auto-
        seed), user_id should be left None — only the async route
        handlers pass user_id and call seed_live_async() instead.
        """
        assert_enabled()
        holdings, positions, margins = self._sd_fetch_live_frames()

        if accounts:
            scoped = {str(a).strip().upper() for a in accounts if a}
            holdings  = self._sd_filter_by_accounts(holdings,  scoped)
            positions = self._sd_filter_by_accounts(positions, scoped)
            margins   = self._sd_filter_by_accounts(margins,   scoped)

        for row in positions:
            _recompute_position_row(row)
        for row in holdings:
            _recompute_holding_row(row)

        snap_at = datetime.now().isoformat(timespec="seconds")
        self._live_snapshot = {
            "holdings":        holdings,
            "positions":       positions,
            "margins":         margins,
            "watchlist":       [],
            "snapshot_at":     snap_at,
            "accounts_filter": sorted([str(a).strip().upper()
                                       for a in (accounts or []) if a]),
        }
        logger.info(
            f"[SIM] seed-live: {len(positions)} positions · {len(margins)} margins · "
            f"{len(holdings)} holdings"
        )
        return self._sd_build_live_manifest(snap_at, positions, margins)

    async def seed_live_async(self, user_id: int | None = None) -> dict:
        """Async wrapper around `seed_live()` that additionally fetches
        the user's watchlist items + quotes. The sync core (broker
        fetches via @for_all_accounts) runs the same as before; the
        watchlist fetch runs in the same event loop without blocking.
        """
        # Run the sync seed first — its broker calls are wrapped in a
        # ThreadPoolExecutor by Connections() / broker_apis, so the
        # event loop isn't blocked.
        manifest = self.seed_live(user_id=None)
        if user_id is not None:
            try:
                watchlist_rows = await _fetch_user_watchlist_rows(user_id)
                self._live_snapshot["watchlist"] = watchlist_rows
                manifest["watchlist_count"] = len(watchlist_rows)
                logger.info(f"[SIM] seed-live watchlist: {len(watchlist_rows)} rows for user_id={user_id}")
            except Exception as exc:  # noqa: BLE001
                logger.warning(f"[SIM] watchlist seed failed for user_id={user_id}: {exc}")
        return manifest

    # ── Convenience ──────────────────────────────────────────────────

    @staticmethod
    def _sd_extract_tick_pcts(s: dict) -> list[float | None]:
        """Return the first pct move value per tick (None if no pct move in that tick)."""
        tick_pcts: list[float | None] = []
        for t in (s.get("ticks") or []):
            pct = None
            for m in (t.get("moves") or []):
                if (m.get("type") or "").lower() == "pct":
                    try:
                        pct = float(m.get("value"))
                    except (TypeError, ValueError):
                        pass
                    break
            tick_pcts.append(pct)
        return tick_pcts

    @staticmethod
    def _sd_detect_walk_shape(s: dict) -> bool:
        """Return True when any tick in the scenario contains a random_walk move."""
        return any(
            (m.get("type") or "").lower() in ("random_walk", "underlying_random_walk")
            for t in (s.get("ticks") or [])
            for m in (t.get("moves") or [])
        )

    @staticmethod
    def _sd_initial_symbols(initial: dict) -> list[str]:
        """Return sorted distinct tradingsymbols from the scenario's scripted positions."""
        return sorted({
            str(p.get("tradingsymbol", ""))
            for p in (initial.get("positions") or [])
            if p.get("tradingsymbol")
        })

    @staticmethod
    def _sd_manifest_entry(s: dict) -> dict:
        """Build a single manifest dict for one scenario."""
        initial = s.get("initial") or {}
        has_initial = bool(
            initial.get("holdings") or initial.get("positions") or initial.get("margins")
        )
        ticks_list = s.get("ticks") or []
        mode = s.get("mode") or (
            "symbol" if (ticks_list and ticks_list[0].get("moves")) else "aggregate"
        )
        return {
            "slug":            s.get("slug"),
            "name":            s.get("name") or s.get("slug"),
            "description":     s.get("description", ""),
            "mode":            mode,
            "ticks":           len(ticks_list),
            "has_initial":     has_initial,
            "tick_pcts":       SimDriver._sd_extract_tick_pcts(s),
            "initial_symbols": SimDriver._sd_initial_symbols(initial),
            "has_walk":        SimDriver._sd_detect_walk_shape(s),
        }

    def scenarios_manifest(self) -> list[dict]:
        return [self._sd_manifest_entry(s) for s in load_scenarios()]


def get_driver() -> SimDriver:
    return SimDriver.instance()
