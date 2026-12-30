/**
 * symbolStoreArbitration — pure, rune-free helpers for symbolStore's
 * per-field write arbitration (staleness comparisons, close-source
 * priority ordering, and the day_change/day_change_pct recompute).
 *
 * Extracted from symbolStore.svelte.js so it can be unit-tested directly:
 * .svelte.js files can't be imported by the current Vitest config (Svelte 5
 * rune compilation), which is why symbolStore has never had a real unit test.
 * `computeSymbolMerge()` below is the FULL per-symbol merge decision —
 * symbolStore.svelte.js's `_mergeSymbolWrite` calls it directly and only
 * does the side effects (SvelteMap write, dirty-set tracking, tickBus
 * emit), so the Vitest property-style interleaving tests exercise the
 * real shipped decision logic, never a hand-mirrored copy that can drift.
 *
 * Defect 1 — the `ltp` one-way ratchet (see docs/specs, PLAN.md):
 * symbolStore restores each symbol's last-tick timestamp (`ltp_ts`) from
 * localStorage on load. REST polls always write with `ltp_ts: 0`. The raw
 * staleness guard (`if (incomingTs < storedTs) continue`) means a restored
 * *yesterday's* `ltp_ts` permanently blocks every subsequent poll write for
 * that symbol — only a genuinely new SSE tick (which carries `Date.now()`)
 * can beat it. A symbol that hasn't ticked yet today (pre-market, evening
 * MCX-only window, illiquid contract, failed subscribe) then shows
 * yesterday's last price indefinitely, with no recovery short of a reload.
 * Fix (session-boundary gate): gate the comparison on the trading-session
 * boundary (08:00 IST, see sessionBoundaryMs), not raw timestamp ordering. A stored
 * `ltp_ts` from *before* today's session start is treated as 0
 * (unstamped) for comparison purposes only — the stored value itself is
 * never mutated, so it remains valid for display/pruning until something
 * newer arrives.
 *
 * Defect 1b — the SAME-DAY freeze: even within today's session, once a
 * WebSocket tick has stamped `ltp_ts`, `ltp_ts: 0 < any real same-day
 * timestamp` is always true, so a REST poll can never win again — even
 * after the WS feed has gone permanently silent for that symbol (e.g. a
 * pruned contract-rollover token alias in `kite_ticker.py`). Fix
 * (`isTimestampStale` / `STALE_THRESHOLD_MS`): once the stored `ltp_ts`
 * has itself gone quiet for longer than the threshold, a REST write is
 * let through regardless of the raw `0 < storedTs` comparison. A WS tick
 * arriving within the threshold still wins exactly as before — this is a
 * fallback that only engages once the live channel has genuinely gone
 * dark, not a weakening of the "WS always wins while fresh" rule.
 *
 * Defect 2 — `close` has no priority ordering between its five possible
 * writers (`position`/`holding`-sourced `daily_book` prev_close vs.
 * `pulse`/`watch`/`mover`-sourced Kite's documented-stale `ohlc.close`),
 * only last-write-wins recency. Fix (`CLOSE_SOURCE_PRIORITY` /
 * `shouldAcceptCloseWrite`): a lower-priority source may not overwrite a
 * fresher higher-priority one for the same symbol. Unlike the `ltp`
 * ratchet fix, this does NOT use a short wall-clock staleness window —
 * `close` (prev_close) is constant for the whole trading session, so a
 * 45-75s fallback would flip-flop the value every time a slower poller's
 * cadence exceeded that window (or paused overnight / backgrounded tab).
 * Instead the stored close's own timestamp is gated on the SAME
 * session-boundary rule as `ltp_ts` (`effectiveStoredLtpTs`, which is
 * generic despite its name — see its own docstring): a close carried over
 * from a prior session is treated as unstamped, so any source (even the
 * lowest priority) may set the session's first value.
 *
 * Defect 3 — `day_change`/`day_change_pct` were accepted as independent
 * publisher-supplied values with their own (recency-only) arbitration,
 * so a consumer could read an `ltp` from one write, a `close` from an
 * earlier write, and a `day_change_pct` from a THIRD write that was
 * computed against neither — three different cross-channel snapshots
 * presented as "the same" symbol state. Fix (`recomputeDayChange`):
 * these two fields are no longer accepted as input at all (removed from
 * `NUMERIC_FIELDS`); the store recomputes them itself from whichever
 * `ltp`/`close` pair it currently holds, every time either one changes.
 * Mirrors `underlyingQuoteUtils.js:buildUnderlyingQuoteUpdate`'s existing
 * recompute-on-write formula (`(ltp - close) / close * 100`) rather than
 * inventing a new one.
 */

import { tradingSessionDateIST, lastWeekdayIsoBefore } from '$lib/dateFormat.js';
import exchangeRegistry from '$lib/generated/exchanges.json';
import { exchangeRank } from '$lib/data/exchangeSegment.js';

/**
 * Session boundary: epoch-ms of 08:00 IST of the latest weekday session that has
 * opened (CLAUDE.md "Market daily window"). Before 08:00 IST, and all weekend,
 * the previous session is still current. Weekday holidays are not known here.
 * Memoized per 08:00-to-08:00 window: this runs on every tick write.
 *
 * @param {number} [now]
 * @returns {number}
 */
export function sessionBoundaryMs(now = Date.now()) {
  if (now < _windowStart || now >= _windowStart + 86_400_000) {
    let day = tradingSessionDateIST(now);
    _windowStart = Date.parse(`${day}T08:00:00+05:30`);
    const dow = new Date(`${day}T00:00:00Z`).getUTCDay();
    if (dow === 0 || dow === 6) day = lastWeekdayIsoBefore(day);
    _boundary = Date.parse(`${day}T08:00:00+05:30`);
  }
  return _boundary;
}
let _windowStart = Infinity;
let _boundary = 0;

/**
 * Rank of a book row's `prev_close` as "the last completed settlement", higher
 * wins: explicit settlement stamp (`prev_close_at`, not on the wire yet), then
 * not flagged stale/estimated by the backend, then carried overnight (a contract
 * re-opened after a gap has overnight_quantity 0 and may carry its own old row).
 *
 * @param {any} row - position or holding row
 * @returns {number}
 */
export function settlementRank(row) {
  const stamp = Date.parse(row?.prev_close_at ?? '') || 0;
  const fresh = row?.price_estimated === true ? 0 : 2;
  const carried = row?.overnight_quantity == null || Number(row.overnight_quantity) !== 0 ? 1 : 0;
  return stamp * 4 + fresh + carried;
}

/**
 * ONE settlement close per symbol across accounts. Equal ranks resolve by
 * account name, so the result never depends on row order.
 *
 * @param {any[]} rows
 * @returns {Map<string, {close: number, rank: number, account: string}>}
 */
export function pickSettlementRows(rows) {
  /** @type {Map<string, {close: number, rank: number, account: string}>} */
  const out = new Map();
  for (const r of rows || []) {
    const sym = String(r?.tradingsymbol || r?.symbol || '').toUpperCase();
    const close = Number(r?.prev_close);
    if (!sym || !(close > 0)) continue;
    const rank = settlementRank(r);
    const account = String(r?.account ?? '');
    const cur = out.get(sym);
    if (!cur || rank > cur.rank || (rank === cur.rank && account < cur.account)) {
      out.set(sym, { close, rank, account });
    }
  }
  return out;
}

/**
 * Drop a `close` that was not written in the current session (mutates). Used on
 * cache hydration: yesterday's previous close is not today's.
 *
 * @param {Record<string, any>} snap
 * @param {number} boundaryMs
 */
export function blankPriorSessionClose(snap, boundaryMs) {
  if (snap.close == null || Number(snap.close_ts) >= boundaryMs) return;
  delete snap.close;
  delete snap.close_source;
  delete snap.close_ts;
  delete snap.close_rank;
  delete snap.day_change;
  delete snap.day_change_pct;
}

/**
 * Returns the stored `ltp_ts` value to use for staleness *comparison*
 * purposes — 0 when the stored timestamp predates today's session boundary
 * (treated as "unstamped", so any poll/tick write is accepted), otherwise
 * the stored value unchanged.
 *
 * Never mutates or returns anything other than 0 or the input — this is a
 * comparison-time gate only, not a reset of the underlying stored value.
 *
 * @param {number} storedTs   - the symbol's currently-stored ltp_ts
 * @param {number} boundaryMs - session boundary from sessionBoundaryMs()
 * @returns {number}
 */
export function effectiveStoredLtpTs(storedTs, boundaryMs) {
  const ts = Number(storedTs);
  if (!Number.isFinite(ts) || ts <= 0) return 0;
  return ts < boundaryMs ? 0 : ts;
}

// ── Field classification (shared by computeSymbolMerge) ────────────────────

/** LTP-class fields — arbitrated by `ltp_ts`, with the same-day staleness
 *  fallback (`isTimestampStale`). Everything else that's numeric is
 *  snapshot-class (arbitrated by `snapshot_ts` only). */
export const LTP_FIELDS = new Set(['ltp']);

/**
 * Numeric fields accepted from a publisher's `fields` payload. Deliberately
 * EXCLUDES `day_change`/`day_change_pct` (Defect 3, see module docstring) —
 * those two are never accepted as input; `computeSymbolMerge` recomputes
 * them itself from whichever `ltp`/`close` pair it currently holds.
 */
export const NUMERIC_FIELDS = new Set([
  'ltp', 'close', 'open', 'high', 'low',
  'volume', 'oi', 'bid', 'ask',
]);

/**
 * Non-numeric metadata fields — arbitrated the same way `exchange` always
 * was (snapshot_ts-gated, direct value compare, no Number() coercion).
 *
 * Point 4 of the plan (`price_source`/`is_animating`) was investigated and
 * NOT included here. First pass wrongly assumed this was dormant (a
 * grep for the literal `.price_source`/`.is_animating` property access
 * missed it) — `pulseUnified.js:mergeWatchlistRows` calls
 * `_propagateStaleAndSource(row, snap)` where `snap = snapOf(sym)` IS the
 * symbolStore snapshot (comment there: "Propagate is_animating/
 * price_source from the symbolStore snapshot ... so watchlist rows don't
 * default to animating during closed hours"). Today these two fields are
 * silently dropped by the old `_NUMERIC_FIELDS` allowlist, so that
 * propagation path is effectively dead — `snap.price_source`/
 * `snap.is_animating` are always undefined. Adding them here would
 * ACTIVATE that dead path, visibly changing watchlist rows' closed-hours
 * flash suppression and price-source badge (pulseColumns.js:223/238) — a
 * real consumer-visible behavior change this phase is explicitly scoped
 * to avoid (this task touches only the store). Left as a follow-up for a
 * dedicated design pass, per the plan's own fallback guidance ("if it
 * needs its own design discussion, leave it").
 */
// ── Cross-exchange write guard (2026-12-15) ────────────────────────────────
// NCO shares tradingsymbols with MCX (GOLD27FEBFUT) but its quotes are dead.
// symbolStore is keyed by bare tradingsymbol, so an NCO REST write could
// stale-reclaim an MCX tick and the two exchanges flipped the price back and
// forth. Rule: an incoming write whose `exchange` is LOWER priority (registry
// order) than the stored entry's exchange, WITHIN THE SAME SEGMENT CLASS, is
// dropped ENTIRELY by computeSymbolMerge (no field, no stamp changes).
// Segment classes (backend/shared/exchanges.py): commodity {MCX,NCO},
// {NFO,BFO}, {CDS,BCD}. Writes across classes (e.g. NSE vs MCX, which collide
// on virtual-root names like SILVER/GOLD) and NSE/BSE cash dual-listings are
// never demoted — they behave exactly as before the guard existed.
// Classes come from the generated registry (`demotion_classes`), never a
// hand-kept list. Unknown exchanges are in no class, so they are never demoted.
const _GUARD_CLASSES = exchangeRegistry.demotion_classes.map((c) => new Set(c));

/**
 * @param {string | null | undefined} incoming
 * @param {string | null | undefined} stored
 * @returns {boolean} true when `incoming` is a lower-priority different exchange of the same segment class as `stored`
 */
export function isDemotedExchangeWrite(incoming, stored) {
  if (!incoming || !stored) return false;
  const a = String(incoming).toUpperCase();
  const b = String(stored).toUpperCase();
  if (a === b) return false;
  if (!_GUARD_CLASSES.some((c) => c.has(a) && c.has(b))) return false; // cross-class / NSE-BSE: never block
  return exchangeRank(a) > exchangeRank(b);
}

export const META_FIELDS = new Set(['exchange']);

/**
 * Threshold (ms) of WS-tick silence before a stored `ltp_ts` is considered
 * stale enough that a REST poll should be allowed to reclaim the `ltp`
 * field (Defect 1b above). Intentionally matches `tickStaleness.svelte.js`'s
 * `TICK_STALE_MS` (75s) — same "the live feed has gone quiet" judgment call,
 * reused rather than re-litigated. Kept as its own literal (not imported)
 * because `tickStaleness.svelte.js` is a `$state`-using `.svelte.js` module
 * with `window`/toast/market-hours dependencies that this pure,
 * Vitest-importable file must not pull in — `symbolStoreMergeWiring.test.js`
 * pins both literals to the same value so they can't silently drift apart.
 */
export const STALE_THRESHOLD_MS = 75_000;

/**
 * Defect 4 (Fix B, 2026-12-14 live incident) — `touched_at` is
 * `max(ltp_ts, snapshot_ts)`, so a symbol whose OTHER fields (close,
 * volume, OI, bid, ask, open, high, low, exchange) keep legitimately
 * changing while its `ltp` itself arrives null/0/non-finite (so the
 * price-zero guard rejects writing it every time, never touching the
 * `ltp` key at all) kept looking "fresh" — `touched_at` kept advancing
 * off the OTHER fields, with nothing bounding how long the STALE `ltp`
 * specifically could survive riding on that unrelated churn.
 *
 * `ltp_written_at` (new per-entry field) is stamped on every ACCEPTED
 * `ltp` observation — including a value-identical one (an illiquid
 * contract re-confirming the same last_price on every poll is still a
 * genuine, current observation; only stamping on VALUE CHANGE would
 * itself wrongly make that legitimate case look "unwritten" and get
 * blanked by this very threshold). `computeSymbolMerge` blanks a stored
 * `ltp` whose own `ltp_written_at` has aged past this threshold,
 * independent of whether other fields on the same entry are still
 * actively refreshing `touched_at`.
 *
 * Deliberately the SAME 7-day value as symbolStore.svelte.js's own
 * `_PRUNE_AGE_MS` whole-entry prune age (pinned equal by a source-grep
 * test, same convention as the STALE_THRESHOLD_MS/TICK_STALE_MS pin
 * above) rather than a short, session-boundary-aware window:
 *   - Consistency: one mental model for "how old can symbolStore data
 *     get before it's worthless" across the whole module, instead of two
 *     independently-tuned thresholds for the same kind of judgment call.
 *   - A short (same-session) window risks a false-positive blank for a
 *     genuinely illiquid contract whose real LAST TRADE simply hasn't
 *     been overtaken by a newer one for several hours mid-session — that
 *     stale-but-real last price is still meaningful intraday data, not
 *     the "survives FOREVER" defect this constant exists to bound.
 *   - 7 days still fully closes the "indefinitely" defect: the value is
 *     now provably bounded, just not aggressively so.
 */
export const LTP_FIELD_STALE_MS = 7 * 24 * 60 * 60 * 1000;

/**
 * True when a stored timestamp is old enough (relative to `now`) that a
 * lower-authority write should be allowed to reclaim the field it guards.
 * A `storedTs` of 0/absent is "not stale" here — that case already lets
 * any write through via the plain `incomingTs < storedTs` comparison, so
 * this gate only matters for a REAL, aging timestamp.
 *
 * @param {number} storedTs
 * @param {number} now
 * @param {number} [staleMs]
 * @returns {boolean}
 */
export function isTimestampStale(storedTs, now, staleMs = STALE_THRESHOLD_MS) {
  const ts = Number(storedTs);
  if (!Number.isFinite(ts) || ts <= 0) return false;
  return (Number(now) - ts) > staleMs;
}

/**
 * Priority tiers for `close` writes, highest wins. An unspecified source
 * (no tag passed) resolves to the LOWEST tier. All five publishers in
 * marketDataStores.svelte.js now pass `closeSource` (position/holding 3,
 * pulse/watch 2, mover 1); an untagged write only arises from a caller
 * outside those publishers and compares lowest.
 */
export const CLOSE_SOURCE_PRIORITY = Object.freeze({
  position: 3,
  holding: 3,
  pulse: 2,
  watch: 2,
  mover: 1,
});

/**
 * @param {string | undefined | null} source
 * @returns {number}
 */
export function closeSourcePriority(source) {
  return (source && CLOSE_SOURCE_PRIORITY[source]) || 0;
}

/**
 * Priority gate for a `close` write (Defect 2, see module docstring).
 * Accepted when the incoming source's priority is >= the currently-stored
 * source's priority, OR the stored close has gone stale past the session
 * boundary (a close carried over from a prior session is never allowed to
 * permanently outrank every source in a NEW session — the very first
 * write of the day always wins regardless of its tag).
 *
 * @param {string | undefined | null} incomingSource
 * @param {string | undefined | null} storedSource
 * @param {number} storedCloseTs - epoch-ms of the last accepted close write (0 if never written)
 * @param {number} boundaryMs - session boundary from sessionBoundaryMs()
 * @returns {boolean}
 */
export function shouldAcceptCloseWrite(incomingSource, storedSource, storedCloseTs, boundaryMs) {
  const incomingPriority = closeSourcePriority(incomingSource);
  const effectiveStoredCloseTs = effectiveStoredLtpTs(storedCloseTs, boundaryMs);
  const storedPriority = effectiveStoredCloseTs > 0 ? closeSourcePriority(storedSource) : 0;
  return incomingPriority >= storedPriority;
}

/**
 * Recompute `day_change`/`day_change_pct` from a ltp/close pair (Defect 3).
 * Mirrors `underlyingQuoteUtils.js:buildUnderlyingQuoteUpdate`'s existing
 * `(ltp - close) / close * 100` formula. Returns `null` when either value
 * is missing/non-positive — the caller should then DELETE both fields
 * rather than leave a stale value from a previous ltp/close pair.
 *
 * @param {number | null | undefined} ltp
 * @param {number | null | undefined} close
 * @returns {{ day_change: number, day_change_pct: number } | null}
 */
export function recomputeDayChange(ltp, close) {
  const l = Number(ltp);
  const c = Number(close);
  if (!(c > 0) || !(l > 0)) return null;
  const day_change = l - c;
  return { day_change, day_change_pct: (day_change / c) * 100 };
}

/**
 * The full per-symbol merge decision — the pure core of what
 * symbolStore.svelte.js's `_mergeSymbolWrite` applies as a side effect
 * (SvelteMap write, dirty-set tracking, tickBus emit, localStorage
 * persist scheduling all stay in that file; this function touches none
 * of it). Exported so the Vitest property-style tests exercise this
 * exact logic directly.
 *
 * @param {Record<string, any> | null | undefined} prev - current stored snapshot, or null/undefined for a brand-new symbol
 * @param {Record<string, any> | null | undefined} fields - fields to merge; null/undefined values are skipped
 * @param {{ ltp_ts?: number, snapshot_ts?: number, closeSource?: string, closeRank?: number } | null | undefined} ts
 * @param {{ now: number, boundaryMs?: number, exchangeOpen?: boolean }} ctx
 * @returns {{ next: Record<string, any>, changed: boolean }}
 */
export function computeSymbolMerge(prev, fields, ts, ctx) {
  const now = Number(ctx?.now ?? Date.now());
  const boundaryMs = Number(ctx?.boundaryMs ?? 0);
  const ltp_ts      = Number(ts?.ltp_ts      ?? now);
  const snapshot_ts = Number(ts?.snapshot_ts ?? now);
  const closeSource = ts?.closeSource;
  const closeRank = Number(ts?.closeRank ?? 0);

  /** @type {Record<string, any>} */
  const next = prev ? { ...prev } : { ltp_ts: 0, snapshot_ts: 0, touched_at: 0 };
  let changed = false;
  // Cross-exchange guard: a demoted write is dropped whole — no field, no stamp.
  if (prev && isDemotedExchangeWrite(fields?.exchange, prev.exchange)) {
    return { next, changed: false };
  }

  for (const [k, raw] of Object.entries(fields || {})) {
    if (raw == null) continue;

    if (META_FIELDS.has(k)) {
      if (snapshot_ts < next.snapshot_ts) continue; // stale write — reject
      const coerced = String(raw); // only 'exchange' today — see META_FIELDS docstring
      if (next[k] === coerced) continue; // no-op
      next[k] = coerced;
      changed = true;
      continue;
    }

    if (!NUMERIC_FIELDS.has(k)) continue;
    const v = Number(raw);
    if (!Number.isFinite(v)) continue;

    const isLtp = LTP_FIELDS.has(k);
    const incomingTs = isLtp ? ltp_ts : snapshot_ts;
    const storedTs   = isLtp ? effectiveStoredLtpTs(next.ltp_ts, boundaryMs) : next.snapshot_ts;

    if (incomingTs < storedTs) {
      // Defect 1b fix: once the stored (WS-sourced) ltp_ts has gone quiet
      // for longer than the staleness threshold, let a REST write through
      // even though 0 < storedTs — see module docstring. A fresh WS tick
      // within the threshold still wins via the plain comparison above.
      if (!(isLtp && isTimestampStale(storedTs, now))) continue; // stale write — reject
    }

    if (k === 'close' && !shouldAcceptCloseWrite(closeSource, next.close_source, next.close_ts || 0, boundaryMs)) {
      continue; // Defect 2 fix: lower-priority source, stored close still fresh — reject
    }

    if (isLtp) {
      // Defect 4 fix (Fix B, 2026-12-14): stamp `ltp_written_at` on EVERY
      // accepted observation that passes the price-zero guard — even a
      // value-identical one — not only a value CHANGE. See
      // LTP_FIELD_STALE_MS's docstring for why: an illiquid contract
      // re-confirming the same last_price on every poll must not look
      // "unwritten" to the staleness gate below.
      if (!(v > 0)) continue; // price-zero guard
      const valueChanged = next.ltp !== v;
      // Operator "*" rule: the estimate flag is set/cleared by the positions /
      // holdings publishers (an explicit `price_estimated` key). A write without
      // the key (SSE tick, quote poll) leaves it alone, because during pre-open
      // the estimate IS the live last_price and a quote returns the same number.
      // It clears only on a genuinely new accepted price after the row's own
      // exchange opened (`ctx.exchangeOpen`). A rejected write never reaches here.
      const hasEstKey = fields != null && Object.prototype.hasOwnProperty.call(fields, 'price_estimated');
      const wantEst = hasEstKey
        ? fields.price_estimated === true
        : (next.price_estimated === true && !(ctx?.exchangeOpen === true && valueChanged));
      const estFlip = (next.price_estimated === true) !== wantEst;
      const stampAge = now - (Number(next.ltp_written_at) || 0);
      if (!valueChanged && !estFlip && !(stampAge > STALE_THRESHOLD_MS)) {
        // True no-op: identical value, and the stamp is still fresh
        // enough that re-stamping it now wouldn't change any staleness
        // decision. Skipping `changed` here avoids re-triggering a
        // SvelteMap write + persist-schedule on every poll cycle for an
        // unchanging price — the same saturation class the BH6 fix
        // already closed once for a different cause.
        continue;
      }
      next.ltp = v;
      if (wantEst || next.price_estimated !== undefined) next.price_estimated = wantEst;
      next.ltp_written_at = now;
      changed = true;
      continue; // ltp fully handled — skip the generic numeric tail below
    }

    if (k === 'close') {
      const current = effectiveStoredLtpTs(next.close_ts, boundaryMs) > 0;
      const samePriority = closeSourcePriority(closeSource) === closeSourcePriority(next.close_source);
      const storedRank = current ? Number(next.close_rank ?? 0) : 0;
      if (next.close === v) {
        // Re-confirmed: re-stamp a prior-session value (else it is blanked on
        // the next hydrate and loses its priority) or upgrade its authority.
        const upgrade = closeSourcePriority(closeSource) > closeSourcePriority(next.close_source) || closeRank > storedRank;
        if (current && !upgrade) continue;
      } else if (current && samePriority && closeRank < storedRank) {
        continue; // an older settlement (another account's row) never replaces a newer one
      }
    } else if (next[k] === v) continue;  // no-op (non-ltp numeric fields)

    // Price-zero guard (unchanged from the pre-extraction implementation —
    // see symbolStore.svelte.js's own historical comment on this rule).
    if (k === 'close' && !(v > 0)) continue;

    next[k] = v;
    if (k === 'close') {
      const keepRank = effectiveStoredLtpTs(prev?.close_ts, boundaryMs) > 0 && prev?.close === v
        ? Number(prev?.close_rank ?? 0) : 0;
      next.close_source = closeSource;
      next.close_ts = snapshot_ts;
      if (closeRank || keepRank || next.close_rank != null) next.close_rank = Math.max(closeRank, keepRank);
    }
    changed = true;
  }

  if (!changed) return { next, changed: false };

  // Bump stamps to reflect what was written. Use max() so a partial
  // update (e.g. SSE tick = ltp only) doesn't backslide the snapshot_ts.
  if (fields?.ltp != null && Number.isFinite(Number(fields.ltp))) {
    next.ltp_ts = Math.max(effectiveStoredLtpTs(next.ltp_ts, boundaryMs), ltp_ts);
  }
  const wroteAnySnapshot = Object.keys(fields || {}).some(
    (k) => META_FIELDS.has(k) || (NUMERIC_FIELDS.has(k) && !LTP_FIELDS.has(k))
  );
  if (wroteAnySnapshot) {
    next.snapshot_ts = Math.max(next.snapshot_ts, snapshot_ts);
  }
  next.touched_at = Math.max(next.ltp_ts, next.snapshot_ts);

  // Defect 4 fix (Fix B, 2026-12-14): this call already wrote SOMETHING
  // (`changed` is true, from the field loop above) — proving the symbol
  // is genuinely still being tracked/refreshed. If the STORED `ltp` has
  // its own `ltp_written_at` older than LTP_FIELD_STALE_MS, blank it —
  // it has been carried forward, unconfirmed, for far too long while
  // other fields kept this entry looking "fresh" via `touched_at`. An
  // entry that receives NO writes at all (a genuinely closed/frozen
  // symbol) never reaches this function, so this never touches the
  // ordinary overnight/weekend freeze the whole-entry 7-day prune
  // already protects. An `ltp_written_at` of 0/absent (unknown age —
  // e.g. a pre-Fix-B cached entry) is never treated as stale here.
  if (next.ltp != null) {
    const writtenAt = Number(next.ltp_written_at) || 0;
    if (writtenAt > 0 && (now - writtenAt) > LTP_FIELD_STALE_MS) {
      delete next.ltp;
      next.ltp_ts = 0;
      delete next.ltp_written_at;
      delete next.price_estimated;
    }
  }

  // Defect 3 fix: the exposed day_change/day_change_pct are ALWAYS
  // recomputed from whichever ltp/close pair this write just settled on —
  // never a publisher-supplied value (those two keys aren't even in
  // NUMERIC_FIELDS, so they were already silently dropped above).
  const derived = recomputeDayChange(next.ltp, next.close);
  if (derived) {
    next.day_change = derived.day_change;
    next.day_change_pct = derived.day_change_pct;
  } else {
    delete next.day_change;
    delete next.day_change_pct;
  }

  return { next, changed: true };
}
