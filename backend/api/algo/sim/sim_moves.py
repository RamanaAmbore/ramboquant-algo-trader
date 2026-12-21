"""Sim driver move-application mixin: row iteration, tick moves, underlying propagation, derivative re-pricing, IV moves, settings overrides.

Moved verbatim out of sim/driver.py (no behaviour change); driver.py re-exports
every name so existing imports and patch targets keep working.
"""

from __future__ import annotations

import fnmatch
from typing import Any

from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger("backend.api.algo.sim.driver")


from backend.api.algo.sim.sim_rows import _match_glob


class SimMovesMixin:
    """Move-application methods of SimDriver (verbatim)."""

    def _iter_rows(self, section: str):
        """Yield (row, section) pairs for a given section name."""
        if section == "holdings":
            return self._holdings_rows
        if section == "positions":
            return self._positions_rows
        if section == "margins":
            return self._margins_rows
        if section == "watchlist":
            return self._watchlist_rows
        return []

    # Unscoped move types that run every tick regardless of positions cadence.
    _UNSCOPED_MOVE_TYPES: frozenset = frozenset({
        "set_margin", "advance_clock", "set_iv", "set_iv_skew",
        "set_setting", "underlying_pct", "underlying_abs",
        "underlying_target", "underlying_random_walk",
    })

    def _sd_apply_unscoped_move(self, mtype: str, scope: str,
                                 move: dict) -> list[dict] | None:
        """Dispatch scope-independent move types. Returns None when mtype is not unscoped."""
        if mtype == "set_margin":
            return self._apply_set_margin(scope, move)
        if mtype == "advance_clock":
            return self._apply_advance_clock(move)
        if mtype == "set_iv":
            return self._apply_set_iv(scope, move)
        if mtype == "set_iv_skew":
            return self._apply_set_iv_skew(scope, move)
        if mtype == "set_setting":
            return self._apply_set_setting(move)
        if mtype in ("underlying_pct", "underlying_abs", "underlying_target",
                     "underlying_random_walk"):
            return self._apply_underlying_move(mtype, scope, move)
        return None  # not an unscoped type

    def _sd_dispatch_matched_move(
        self, mtype: str, move: dict, matched: list[tuple[str, dict]],
    ) -> list[dict]:
        """Dispatch a matched scope to the appropriate primitive handler."""
        if mtype == "pct":
            return self._apply_pct(matched, float(move.get("value") or 0))
        if mtype == "abs":
            return self._apply_abs(matched, float(move.get("value") or 0))
        if mtype == "random_walk":
            return self._apply_random_walk(
                matched, float(move.get("drift") or 0.0), float(move.get("vol") or 0.0)
            )
        if mtype == "target_pnl":
            return self._apply_target_pnl(matched, float(move.get("value") or 0))
        logger.warning(f"[SIM] unknown move type '{mtype}'")
        return []

    def _sd_apply_scoped_move(self, mtype: str, scope: str,
                               move: dict) -> list[dict]:
        """Match scope then dispatch pct/abs/random_walk/target_pnl primitives."""
        matched = self._scope_matches(scope)
        if not matched:
            logger.info(f"[SIM] move {mtype} scope='{scope}' matched nothing")
            return []
        return self._sd_dispatch_matched_move(mtype, move, matched)

    def _apply_moves(self, moves: list[dict]) -> list[dict]:
        """Apply a list of price moves and return change diffs for the tick log."""
        changes: list[dict] = []
        # Positions refresh every Nth tick per the cadence setting.
        # Tick 0 always refreshes so market open feels right.
        positions_tick = (self.tick_index % self.positions_every_n_ticks) == 0
        for move in moves:
            mtype = (move.get("type") or "").lower()
            scope = move.get("scope") or ""
            # Unscoped types (margin patch, clock, IV shocks, underlying moves)
            # run every tick — not gated by the positions cadence.
            result = self._sd_apply_unscoped_move(mtype, scope, move)
            if result is not None:
                changes.extend(result)
                continue
            # Scoped primitives (pct/abs/walk/target_pnl) are gated by
            # the positions cadence when targeting positions.* scope.
            if scope.startswith("positions.") and not positions_tick:
                continue
            changes.extend(self._sd_apply_scoped_move(mtype, scope, move))
        return changes

    # ── Derivatives ──────────────────────────────────────────────────

    def _sd_group_positions_by_underlying(self, parse_tradingsymbol: Any) -> None:
        """Parse each position row once and group by underlying root into _positions_by_underlying."""
        for r in self._positions_rows:
            sym    = str(r.get("tradingsymbol") or "")
            parsed = parse_tradingsymbol(sym) if sym else None
            r["_parsed"] = parsed
            if not parsed:
                continue
            self._positions_by_underlying.setdefault(parsed["root"], []).append(r)

    @staticmethod
    def _sd_median_option_strike(rows: list[dict]) -> float | None:
        """Return the median strike from option rows; None if no options present."""
        strikes = [
            (r.get("_parsed") or {}).get("strike") for r in rows
            if (r.get("_parsed") or {}).get("kind") == "opt"
        ]
        strikes = [s for s in strikes if s is not None]
        if not strikes:
            return None
        strikes.sort()
        return strikes[len(strikes) // 2]

    @staticmethod
    def _sd_infer_spot_from_rows(rows: list[dict]) -> float | None:
        """Return a spot estimate from position rows: futures price → median option strike.
        Returns None when neither can be resolved."""
        fut = next(
            (r for r in rows
             if (r.get("_parsed") or {}).get("kind") == "fut" and r.get("last_price")),
            None,
        )
        if fut:
            return float(fut["last_price"])
        return SimMovesMixin._sd_median_option_strike(rows)

    def _sd_resolve_underlying_spots(self, explicit: dict) -> None:
        """Fill _underlyings from explicit overrides, futures proxy, or ATM strike median."""
        for name, spot in explicit.items():
            self._underlyings[name] = spot
        for name, rows in self._positions_by_underlying.items():
            if name in self._underlyings:
                continue
            spot = self._sd_infer_spot_from_rows(rows)
            if spot is not None:
                self._underlyings[name] = spot

    def _sd_calibrate_option_ivs(self, calibrate_iv_for_row: Any) -> None:
        """Calibrate implied volatility for every option position and populate _iv_cache."""
        ref_now = self._ref_now()
        for r in self._positions_rows:
            p = r.get("_parsed")
            if not p or p.get("kind") != "opt":
                continue
            spot = self._underlyings.get(p["root"])
            if spot is None:
                continue
            sigma = calibrate_iv_for_row(r, spot, ref_now=ref_now)
            if sigma is not None:
                self._iv_cache[str(r.get("tradingsymbol") or "")] = sigma

    def _seed_derivatives(self, scen: dict) -> None:
        """Walk the seeded position book, detect underlyings, resolve each
        one's spot, and calibrate per-option IV. Underlyings are sourced
        from (in order):
          1. `scen.initial.underlyings: {NAME: spot}` — explicit override.
          2. The futures contract on that underlying — its last_price IS
             effectively spot for our purposes (intraday cost-of-carry is
             well below the tick).
          3. The ATM call+put midpoint via crude proxy: the strike of the
             nearest-to-money option (no put-call parity needed in v1).
        Anything that can't be resolved is left out — those positions will
        only respond to per-symbol pct/abs moves, not underlying moves."""
        from backend.api.algo.derivatives import (
            calibrate_iv_for_row, parse_tradingsymbol,
        )

        self._underlyings.clear()
        self._iv_cache.clear()
        self._positions_by_underlying.clear()

        explicit = (scen.get("initial") or {}).get("underlyings") or {}
        explicit = {str(k).upper(): float(v) for k, v in explicit.items()}

        self._sd_group_positions_by_underlying(parse_tradingsymbol)
        self._sd_resolve_underlying_spots(explicit)
        self._sd_calibrate_option_ivs(calibrate_iv_for_row)

        if self._underlyings:
            spots = ", ".join(f"{n}={v:,.2f}" for n, v in self._underlyings.items())
            logger.info(
                f"[SIM] derivatives seeded · underlyings: {spots} · "
                f"iv-calibrated: {len(self._iv_cache)}"
            )

    # Default beta table for cross-underlying correlation propagation.
    # When a `underlying_*` move fires without an explicit `propagate:`
    # list, the engine looks the leading underlying up here and applies
    # derived moves to the listed peers at `beta × primary_delta`.
    # Betas roughly match observed NSE intraday correlations:
    #   - NIFTY moves typically lead BANKNIFTY by 1.25-1.35×
    #   - FINNIFTY tracks NIFTY at ~1.10×
    #   - BANKNIFTY ↔ NIFTY relationship in reverse uses 1/beta ≈ 0.77
    # Operator can override per scenario by putting an explicit
    # `propagate: [{to: "X", beta: 0.5}, …]` on the underlying move.
    _DEFAULT_BETAS: dict = {
        "NIFTY":     [{"to": "BANKNIFTY", "beta": 1.30},
                      {"to": "FINNIFTY",  "beta": 1.10}],
        "BANKNIFTY": [{"to": "NIFTY",     "beta": 0.77}],
        "FINNIFTY":  [{"to": "NIFTY",     "beta": 0.91}],
    }

    def _sd_match_underlying_names(self, scope: str) -> list[str]:
        """Resolve scope `underlying.<NAME|glob>` to matching underlying names."""
        if not scope.startswith("underlying."):
            logger.warning(f"[SIM] underlying move expects 'underlying.*' scope, got '{scope}'")
            return []
        which = scope.split(".", 1)[1].upper()
        if "*" in which or "?" in which:
            names = [n for n in self._underlyings if fnmatch.fnmatch(n, which)]
        else:
            names = [which] if which in self._underlyings else []
        if not names:
            logger.info(f"[SIM] underlying move '{scope}' matched no known underlying "
                        f"(known: {sorted(self._underlyings)})")
        return names

    def _sd_compute_new_spot(self, mtype: str, old_spot: float,
                              value: float, drift: float, vol: float) -> float:
        """Compute updated spot price for the given move type."""
        if mtype == "underlying_pct":
            return old_spot * (1.0 + value)
        if mtype == "underlying_abs":
            return old_spot + value
        if mtype == "underlying_target":
            return value
        if mtype == "underlying_random_walk":
            shock = drift + vol * self._rng.gauss(0.0, 1.0)
            return old_spot * (1.0 + shock)
        return old_spot

    def _sd_apply_one_peer_propagation(
        self, peer: dict, primary_pct: float, changes: list[dict],
    ) -> None:
        """Apply a beta-scaled underlying_pct move for one propagation peer."""
        peer_name = (peer.get("to") or "").upper()
        if not peer_name or peer_name not in self._underlyings:
            return
        try:
            beta = float(peer.get("beta") or 0)
        except (TypeError, ValueError):
            beta = 0.0
        if beta == 0.0:
            return
        changes.extend(self._apply_underlying_move(
            "underlying_pct",
            f"underlying.{peer_name}",
            {"value": primary_pct * beta},
            _propagate_depth=1,
        ))

    def _sd_propagate_underlying_to_peers(self, name: str, old_spot: float,
                                           new_spot: float, move: dict) -> list[dict]:
        """Fan out a beta-scaled pct move to correlated peer underlyings (max 1 hop)."""
        if old_spot <= 0:
            return []
        propagate = move.get("propagate")
        if propagate is None:
            propagate = self._DEFAULT_BETAS.get(name, [])
        if not propagate:
            return []
        primary_pct = (new_spot - old_spot) / old_spot
        changes: list[dict] = []
        for peer in propagate:
            self._sd_apply_one_peer_propagation(peer, primary_pct, changes)
        return changes

    def _apply_underlying_move(self, mtype: str, scope: str,
                               move: dict, _propagate_depth: int = 0) -> list[dict]:
        """
        Underlying scope is `underlying.<NAME>` or `underlying.*`. The move
        types are:
          underlying_pct          value=0.03                     → spot × 1.03
          underlying_abs          value=25                       → spot + 25
          underlying_target       value=22000                    → spot ← 22000
          underlying_random_walk  drift=-0.001 vol=0.005         → spot ×
                                                                   (1 + drift + vol·N(0,1))
        After updating the spot, every option/future position whose
        underlying matches is re-priced (BS for options using cached σ;
        spot 1:1 for futures).

        Cross-underlying correlation: after the primary move resolves, if
        the move carries `propagate: [{to: NAME, beta: X}, ...]` OR the
        underlying has an entry in `_DEFAULT_BETAS`, derived
        `underlying_pct` moves fire at `beta × primary_delta_pct` on each
        peer. `_propagate_depth` caps at 1 hop so NIFTY→BANKNIFTY
        doesn't recurse back to NIFTY.
        """
        names = self._sd_match_underlying_names(scope)
        if not names:
            return []

        value = float(move.get("value") or 0)
        drift = float(move.get("drift") or 0.0)
        vol   = float(move.get("vol")   or 0.0)
        changes: list[dict] = []
        for name in names:
            old_spot = float(self._underlyings[name])
            new_spot = self._sd_compute_new_spot(mtype, old_spot, value, drift, vol)
            self._underlyings[name] = new_spot
            # Synthetic change row for the tick log / chart overlays.
            if mtype == "underlying_random_walk":
                reason = f"{mtype} drift={drift:+.4f} vol={vol:.4f} → {new_spot - old_spot:+.2f}"
            else:
                reason = f"{mtype} {value:+.4f} (underlying)"
            changes.append({
                "section":  "underlying",
                "account":  None,
                "symbol":   name,
                "col":      "last_price",
                "prev":     old_spot,
                "next":     new_spot,
                "delta":    new_spot - old_spot,
                "reason":   reason,
                "bid":      None,
                "ask":      None,
            })
            changes.extend(self._reprice_derivatives_for(name, new_spot))
            # Cross-underlying propagation — skipped at depth >= 1.
            if _propagate_depth >= 1:
                continue
            changes.extend(self._sd_propagate_underlying_to_peers(name, old_spot, new_spot, move))
        return changes

    def _reprice_derivatives_for(self, underlying: str, spot: float) -> list[dict]:
        """Re-price every position on `underlying` using BS (opts) or 1:1
        spot (futures). Reads from the per-underlying index built at seed
        so this is O(matched) instead of O(positions) — important when a
        50-position book has a single 3-position NIFTY chain."""
        from backend.api.algo.derivatives import reprice_row
        ref_now = self._ref_now()
        changes: list[dict] = []
        rows = self._positions_by_underlying.get(underlying, [])
        for row in rows:
            parsed = row.get("_parsed")
            if not parsed:
                continue
            sym   = str(row.get("tradingsymbol") or "")
            sigma = self._iv_cache.get(sym)
            new   = reprice_row(row, spot=spot, sigma=sigma, ref_now=ref_now)
            if new is None:
                continue
            prev = float(row.get("last_price") or 0)
            row["last_price"] = float(new)
            self._refresh("positions", row)
            kind = parsed["kind"]
            tag  = (f"BS@σ={sigma:.3f}" if (kind == "opt" and sigma is not None)
                    else "fut↔spot" if kind == "fut" else "BS")
            changes.append(self._change("positions", row, prev, new,
                                        reason=f"{tag} (spot={spot:,.2f})"))
        return changes

    def _scope_matches(self, scope: str) -> list[tuple[str, dict]]:
        """Return every (section, row) pair whose path matches the glob."""
        out: list[tuple[str, dict]] = []
        section = scope.split(".", 1)[0]
        for row in self._iter_rows(section):
            acct = str(row.get("account", ""))
            sym  = str(row.get("tradingsymbol", ""))
            if _match_glob(scope, section, acct, sym):
                out.append((section, row))
        return out

    def _apply_pct(self, matched: list[tuple[str, dict]], pct: float) -> list[dict]:
        changes = []
        for section, row in matched:
            prev = float(row.get("last_price") or 0)
            new  = prev * (1.0 + pct)
            row["last_price"] = new
            self._refresh(section, row)
            changes.append(self._change(section, row, prev, new, reason=f"pct {pct*100:+.2f}%"))
        return changes

    def _apply_abs(self, matched: list[tuple[str, dict]], delta: float) -> list[dict]:
        changes = []
        for section, row in matched:
            prev = float(row.get("last_price") or 0)
            new  = prev + delta
            row["last_price"] = new
            self._refresh(section, row)
            changes.append(self._change(section, row, prev, new, reason=f"abs {delta:+.2f}"))
        return changes

    def _apply_random_walk(self, matched: list[tuple[str, dict]],
                            drift: float, vol: float) -> list[dict]:
        changes = []
        for section, row in matched:
            prev = float(row.get("last_price") or 0)
            shock = drift + vol * self._rng.gauss(0.0, 1.0)
            new  = prev * (1.0 + shock)
            row["last_price"] = new
            self._refresh(section, row)
            changes.append(self._change(section, row, prev, new,
                                        reason=f"walk drift={drift:+.4f} vol={vol:.4f}"))
        return changes

    @staticmethod
    def _sd_accumulate_qty_pnl(
        matched: list[tuple[str, dict]],
    ) -> tuple[float, float, set[int]]:
        """Accumulate (qty_sum, pnl_sum, direction_signs) across matched rows."""
        qty_sum = 0.0
        cur_pnl_sum = 0.0
        signs: set[int] = set()
        for _, row in matched:
            q = float(row.get("quantity") or row.get("opening_quantity") or 0)
            qty_sum += q
            cur_pnl_sum += float(row.get("pnl") or 0)
            if q != 0:
                signs.add(1 if q > 0 else -1)
        return qty_sum, cur_pnl_sum, signs

    def _apply_target_pnl(self, matched: list[tuple[str, dict]], target: float) -> list[dict]:
        """
        Drive the matched rows' aggregate pnl toward `target` by moving each
        LTP uniformly. Solves `ΔLTP × Σqty = target − currentPnl`. Rejects
        mixed-sign position sets (long + short) where a uniform ΔLTP makes
        no physical sense — documented in the Model-B plan.
        """
        if not matched:
            return []
        qty_sum, cur_pnl_sum, signs = self._sd_accumulate_qty_pnl(matched)
        if len(signs) > 1:
            logger.warning("[SIM] target_pnl refused — scope has mixed long/short")
            return []
        if qty_sum == 0:
            return []
        delta_ltp = (target - cur_pnl_sum) / qty_sum
        changes = []
        for section, row in matched:
            prev = float(row.get("last_price") or 0)
            new  = prev + delta_ltp
            row["last_price"] = new
            self._refresh(section, row)
            changes.append(self._change(section, row, prev, new,
                                        reason=f"target_pnl={target:.0f}"))
        return changes

    def _apply_set_margin(self, scope: str, move: dict) -> list[dict]:
        """
        Direct margin patch — price-decoupled by design. `scope` is
        `margins.<account>` and `fields` is a dict of column overrides.
        """
        changes = []
        parts = scope.split(".", 1)
        if len(parts) != 2 or parts[0] != "margins":
            logger.warning(f"[SIM] set_margin bad scope '{scope}'")
            return changes
        acct_glob = parts[1]
        fields = move.get("fields") or {}
        for row in self._margins_rows:
            if not fnmatch.fnmatchcase(str(row.get("account", "")), acct_glob):
                continue
            for k, v in fields.items():
                prev = row.get(k)
                row[k] = v
                changes.append({
                    "section": "margins", "account": row.get("account"), "symbol": "",
                    "col": k, "prev": prev, "next": v,
                    "delta": (v - prev) if isinstance(prev, (int, float)) and isinstance(v, (int, float)) else None,
                    "reason": "set_margin",
                })
        return changes

    def _apply_advance_clock(self, move: dict) -> list[dict]:
        """
        Advance the simulated clock by N minutes. Two downstream effects:
          1. `minutes_since_nse_open` is bumped on the market_state dict
             the agent engine reads — lets rate agents pass the baseline
             gate without waiting real wall-clock time.
          2. Subsequent `reprice_row` calls receive `ref_now = now() +
             clock_offset`, shrinking DTE — drives theta decay and
             expiry-day auto-close behaviour.

        Accepts: `{minutes: N}` or `{days: N}` (days = minutes × 1440).
        """
        minutes = int(move.get("minutes") or 0)
        days    = int(move.get("days")    or 0)
        delta   = minutes + days * 1440
        if delta == 0:
            return []
        self._sim_clock_offset_minutes += delta
        # Apply to whichever side of market_state is non-zero so the
        # advance reads intuitively: at-open + advance 60 min = 60 min
        # since open; at-close + advance 60 min = 60 min since close.
        if self.market_state.get("minutes_since_nse_open"):
            self.market_state["minutes_since_nse_open"] += delta
        elif self.market_state.get("minutes_since_nse_close"):
            self.market_state["minutes_since_nse_close"] += delta
        else:
            self.market_state["minutes_since_nse_open"] = delta
        return [{
            "section": "clock",
            "account": None,
            "symbol":  "",
            "col":     "sim_clock_offset_min",
            "prev":    self._sim_clock_offset_minutes - delta,
            "next":    self._sim_clock_offset_minutes,
            "delta":   delta,
            "reason":  f"advance_clock {delta:+d} min",
            "bid":     None,
            "ask":     None,
        }]

    def _apply_set_iv(self, scope: str, move: dict) -> list[dict]:
        """
        Vega shock — directly overwrite `_iv_cache[symbol]` for every
        option position matched by `scope`. The new σ is consumed by
        the next `reprice_row` call (typically triggered by a
        subsequent `underlying_*` move in the same or later tick).

        Accepts: `{value: 0.30}` for an absolute σ set, OR
                 `{delta: 0.05}` to add to the existing σ.
        """
        matched = self._scope_matches(scope)
        value   = move.get("value")
        delta   = move.get("delta")
        changes: list[dict] = []
        for section, row in matched:
            if section != "positions":
                continue
            sym = str(row.get("tradingsymbol") or "")
            old = self._iv_cache.get(sym)
            if value is not None:
                new = float(value)
            elif delta is not None and old is not None:
                new = float(old) + float(delta)
            else:
                continue
            new = max(0.0001, min(5.0, new))
            self._iv_cache[sym] = new
            changes.append({
                "section": "positions", "account": row.get("account"),
                "symbol":  sym, "col": "iv",
                "prev":    old, "next": new,
                "delta":   (new - old) if old is not None else None,
                "reason":  "set_iv",
                "bid":     None, "ask": None,
            })
        return changes

    @staticmethod
    def _sd_compute_skew_extra(
        strike: float, spot: float, put_skew: float, call_skew: float,
    ) -> float:
        """Moneyness-dependent skew adjustment on top of atm_delta.
        OTM put (K<S): put_skew*(1-K/S); OTM call (K>S): call_skew*(K/S-1); ATM: 0."""
        if strike <= 0 or spot <= 0:
            return 0.0
        m = strike / spot
        if m < 1.0:
            return put_skew * (1.0 - m)
        if m > 1.0:
            return call_skew * (m - 1.0)
        return 0.0

    def _sd_apply_iv_skew_row(
        self, row: dict, sym: str, old_iv: float,
        atm_delta: float, put_skew: float, call_skew: float,
        parse_tradingsymbol: object,
    ) -> dict | None:
        """Compute updated IV + change record for one option row; None if not an option."""
        parsed = row.get("_parsed") or parse_tradingsymbol(sym)  # type: ignore[operator]
        if not parsed or parsed.get("kind") != "opt":
            return None
        strike = float(parsed.get("strike") or 0)
        und    = (parsed.get("root") or "").upper()
        spot   = float(self._underlyings.get(und) or 0)
        skew_extra = self._sd_compute_skew_extra(strike, spot, put_skew, call_skew)
        new = max(0.0001, min(5.0, float(old_iv) + atm_delta + skew_extra))
        self._iv_cache[sym] = new
        return {
            "section": "positions", "account": row.get("account"),
            "symbol":  sym, "col": "iv",
            "prev":    old_iv, "next": new,
            "delta":   new - old_iv,
            "reason":  f"set_iv_skew (atm{atm_delta:+.2f} extra{skew_extra:+.3f})",
            "bid":     None, "ask": None,
        }

    def _apply_set_iv_skew(self, scope: str, move: dict) -> list[dict]:
        """
        Skew-aware IV shift. new_iv = old_iv + atm_delta + skew_extra
        OTM put  (K<S): put_skew*(1-K/S); OTM call (K>S): call_skew*(K/S-1); ATM: 0.
        Accepts: {atm_delta: 0.30, put_skew: 0.50, call_skew: 0.10}
        scope: e.g. "positions.**" or "positions.*.NIFTY*"
        """
        from backend.api.algo.derivatives import parse_tradingsymbol

        matched = self._scope_matches(scope)
        atm_delta  = float(move.get("atm_delta")  or 0.0)
        put_skew   = float(move.get("put_skew")   or 0.0)
        call_skew  = float(move.get("call_skew")  or 0.0)
        changes: list[dict] = []
        for section, row in matched:
            if section != "positions":
                continue
            sym = str(row.get("tradingsymbol") or "")
            old = self._iv_cache.get(sym)
            if old is None:
                continue
            rec = self._sd_apply_iv_skew_row(
                row, sym, old, atm_delta, put_skew, call_skew, parse_tradingsymbol,
            )
            if rec is not None:
                changes.append(rec)
        return changes

    def _apply_set_setting(self, move: dict) -> list[dict]:
        """
        Non-market event primitive — override a DB-backed setting in
        the live cache for the duration of this sim run. Examples:
          - lower an alert threshold to verify an agent that wouldn't
            otherwise fire on a small sim move
          - flip a capability flag to test gating behaviour

        Reverted on Stop / Clear via `_revert_settings()`. Does NOT
        touch the settings table — purely an in-memory override.
        """
        from backend.shared.helpers.settings import _CACHE
        key   = move.get("key")
        value = move.get("value")
        if not isinstance(key, str) or value is None:
            return []
        old = _CACHE.get(key)
        if not hasattr(self, "_setting_overrides"):
            self._setting_overrides = {}
        if key not in self._setting_overrides:
            self._setting_overrides[key] = old  # remember pre-sim value
        _CACHE[key] = value
        return [{
            "section": "settings",
            "account": None,
            "symbol":  "",
            "col":     key,
            "prev":    old,
            "next":    value,
            "delta":   None,
            "reason":  "set_setting",
            "bid":     None,
            "ask":     None,
        }]

    def _revert_settings(self) -> None:
        """Restore any settings the sim mutated via `set_setting`. Called
        from `stop()` so the operator's prod values aren't left changed
        after a sim run."""
        if not getattr(self, "_setting_overrides", None):
            return
        from backend.shared.helpers.settings import _CACHE
        for key, old in self._setting_overrides.items():
            if old is None:
                _CACHE.pop(key, None)
            else:
                _CACHE[key] = old
        self._setting_overrides = {}
