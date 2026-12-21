"""Sim driver live-frame helpers, tick log and price-history mixin.

Moved verbatim out of sim/driver.py (no behaviour change); driver.py re-exports
every name so existing imports and patch targets keep working.
"""

from __future__ import annotations

from collections import deque
from datetime import datetime

import pandas as pd

from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger("backend.api.algo.sim.driver")


from backend.api.algo.sim.sim_rows import PRICE_HISTORY_LIMIT, TICK_LOG_LIMIT, SimGuardError


class SimLiveSeedMixin:
    """Live-frame helpers / tick log / price-history methods of SimDriver (verbatim)."""

    # ── Live-book seeding ────────────────────────────────────────────

    def _sd_fetch_live_frames(self) -> tuple[list, list, list]:
        """Fetch holdings/positions/margins from broker and convert to records."""
        from backend.brokers import broker_apis
        try:
            df_h = pd.concat(broker_apis.fetch_holdings(),  ignore_index=True)
            df_p = pd.concat(broker_apis.fetch_positions(), ignore_index=True)
            df_m = pd.concat(broker_apis.fetch_margins(),   ignore_index=True)
        except Exception as e:
            raise SimGuardError(f"Live-book fetch failed: {e}")
        holdings  = df_h.fillna(0).to_dict(orient="records") if not df_h.empty else []
        positions = df_p.fillna(0).to_dict(orient="records") if not df_p.empty else []
        margins   = df_m.fillna(0).to_dict(orient="records") if not df_m.empty else []
        return holdings, positions, margins

    @staticmethod
    def _sd_filter_by_accounts(rows: list[dict],
                                scoped: set[str]) -> list[dict]:
        """Return only rows whose `account` field is in the scoped set."""
        return [r for r in rows
                if str(r.get("account") or "").strip().upper() in scoped]

    @staticmethod
    def _sd_build_live_manifest(
        snap_at: str,
        positions: list[dict],
        margins: list[dict],
    ) -> dict:
        """Build the seed_live() return manifest from seeded frames.

        This manifest IS the HTTP response body for
        `POST /api/simulator/seed-live` (Sprint 3, 2026-12-05) — any
        account code it carries must be masked via `mask_account()`
        before it leaves this function, same convention as every other
        account-bearing response in this codebase. Only the `accounts`
        list carries account data; `positions`/`margins` rows
        themselves are never echoed back raw, only their counts.
        """
        from backend.shared.helpers.utils import mask_account
        return {
            "snapshot_at":     snap_at,
            "positions_count": len(positions),
            "margins_count":   len(margins),
            "watchlist_count": 0,
            "accounts": sorted({
                mask_account(str(r.get("account", "")))
                for r in positions + margins if r.get("account")
            }),
            "symbols": sorted({
                str(r.get("tradingsymbol", ""))
                for r in positions if r.get("tradingsymbol")
            }),
        }

    # ── Tick log ─────────────────────────────────────────────────────

    def _record_tick(self, *, kind: str, moves: list, changes: list[dict],
                     note: str = "") -> None:
        self._tick_log.append({
            "ts":         datetime.now().isoformat(timespec="seconds"),
            "tick_index": self.tick_index,
            "scenario":   self.scenario_slug,
            "kind":       kind,
            "moves":      moves,
            "changes":    changes,
            "note":       note,
        })

    def recent_ticks(self, limit: int = 100) -> list[dict]:
        """Return the most recent `limit` ticks (oldest-first)."""
        limit = max(1, min(int(limit), TICK_LOG_LIMIT))
        return list(self._tick_log)[-limit:]

    # ── Price history ────────────────────────────────────────────────

    def _sd_capture_position_prices(self, ts: str) -> None:
        """Append ltp/bid/ask for every position row to _price_history.

        Sprint 30 — also stamps `"tick": self.tick_index` on each entry
        (the SAME value `_sd_sample_pnl_history()` records for this
        same tick, called right after this in `_apply_next_tick()`), so
        `_sd_benchmark_price_series()` can align its buy-and-hold
        benchmark exactly onto `_pnl_history`'s own tick grid — never
        reconstructed from deque POSITION, which breaks the moment a
        symbol's `ltp` is momentarily invalid (silently skipped below)
        or the position stops being captured (closed/removed). Purely
        additive — `charts.py`'s `price_history()` consumer only reads
        `ts`/`ltp`/`bid`/`ask`, so the extra key is inert there.

        Also records the FIRST valid price ever observed for a symbol
        this run into `_benchmark_first_price` (never evicted by
        `PRICE_HISTORY_LIMIT`) — see that dict's own `__init__` comment.
        """
        for r in self._positions_rows:
            sym = str(r.get("tradingsymbol") or "")
            if not sym:
                continue
            ltp = r.get("last_price")
            if ltp is None or float(ltp) <= 0:
                continue
            ltp_f = float(ltp)
            if sym not in self._benchmark_first_price:
                self._benchmark_first_price[sym] = (self.tick_index, ltp_f)
            buf = self._price_history.get(sym)
            if buf is None:
                buf = deque(maxlen=PRICE_HISTORY_LIMIT)
                self._price_history[sym] = buf
            buf.append({
                "ts":   ts,
                "ltp":  ltp_f,
                "bid":  float(r["bid"]) if r.get("bid") is not None else None,
                "ask":  float(r["ask"]) if r.get("ask") is not None else None,
                "tick": self.tick_index,
            })

    def _sd_capture_underlying_prices(self, ts: str) -> None:
        """Append spot price for every known underlying to _underlying_history."""
        for name, spot in self._underlyings.items():
            buf = self._underlying_history.get(name)
            if buf is None:
                buf = deque(maxlen=PRICE_HISTORY_LIMIT)
                self._underlying_history[name] = buf
            buf.append({"ts": ts, "ltp": float(spot), "bid": None, "ask": None})

    def _capture_price_history(self) -> None:
        """Append one (ts, ltp, bid, ask) per active symbol to the rolling
        per-symbol buffer. Called once per tick, after moves are applied.
        Also captures every known underlying spot into a parallel buffer
        so the chart UI can render the underlying line alongside its
        derived options.

        Uses millisecond precision so sub-second tick rates produce unique
        x-values for the chart frontend (seconds-rounded ts collapses ticks
        and renders an empty chart).
        """
        ts = datetime.now().isoformat(timespec="milliseconds")
        self._sd_capture_position_prices(ts)
        self._sd_capture_underlying_prices(ts)

    def price_history(self, symbol: str, *, since: str | None = None,
                      limit: int = 600) -> list[dict]:
        """Per-symbol tick stream for the chart endpoint. `since` is an
        ISO timestamp; entries strictly after `since` are returned. Looks
        up underlyings and contracts in the same flat namespace — chart
        clients don't have to know whether a name is a derivative or its
        underlying."""
        buf = self._price_history.get(symbol) or self._underlying_history.get(symbol)
        if not buf:
            return []
        out: list[dict] = []
        for entry in buf:
            if since and entry["ts"] <= since:
                continue
            out.append(entry)
        if limit and len(out) > limit:
            out = out[-limit:]
        return out

    def price_history_symbols(self) -> list[str]:
        """Sorted list of symbols with at least one captured tick. Includes
        underlyings (e.g. NIFTY) alongside contracts so the chart panel
        can render both."""
        names = {s for s, buf in self._price_history.items() if buf}
        names.update(s for s, buf in self._underlying_history.items() if buf)
        return sorted(names)

    def _sd_benchmark_price_series(self) -> dict[str, list[tuple[int, float]]]:
        """Sprint 30 — normalize `_price_history` into the plain
        `{symbol: [(tick_index, price), ...]}` shape `compute_session_
        summary()`'s buy-and-hold benchmark (`price_history=`) expects.

        Only POSITION-level prices (`_price_history`), never
        `_underlying_history` — the benchmark is buy-and-hold of the
        actual TRADED instrument (the tradingsymbol an `AlgoOrder` row
        is keyed on), never its underlying index.

        Each entry's own stamped `"tick"` (added by `_sd_capture_
        position_prices()`) is used directly — no positional
        reconstruction. When `PRICE_HISTORY_LIMIT` has evicted a
        symbol's true opening observation (a run longer than 600
        ticks), `_benchmark_first_price`'s own, never-evicted record is
        prepended so the benchmark's baseline price is always the
        run's REAL first observation. This leaves a gap between that
        prepended point and the deque's own oldest surviving entry —
        `_build_benchmark_return_series()`'s forward-fill treats that
        gap as a flat (unchanging) price, which understates any real
        move inside it. Documented residual, not a full fix: the
        evicted MIDDLE of a very long run's price history still isn't
        anywhere in this series.
        """
        out: dict[str, list[tuple[int, float]]] = {}
        for sym, buf in self._price_history.items():
            series = [(int(d["tick"]), float(d["ltp"])) for d in buf if "tick" in d]
            if not series:
                continue
            first = self._benchmark_first_price.get(sym)
            if first is not None and series[0][0] != first[0]:
                series = [first] + series
            out[sym] = series
        return out

    def underlying_for(self, symbol: str) -> str | None:
        """Return the underlying name for a contract, or None if `symbol`
        is itself an underlying / not a derivative. Used by the chart UI
        to overlay the spot line on each option chart."""
        if symbol in self._underlying_history:
            return None
        from backend.api.algo.derivatives import parse_tradingsymbol
        parsed = parse_tradingsymbol(symbol)
        if not parsed:
            return None
        und = parsed["root"]
        return und if und in self._underlyings else None
