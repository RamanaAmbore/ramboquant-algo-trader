/**
 * symbolStore — symbol-centric reactive store (BH1–BH5 complete).
 *
 * The single source of truth for per-symbol market state across the
 * whole frontend. Every grid + card reads from `getSnapshot(sym)` so
 * pinned, watchlist, positions, holdings, and movers all see the same
 * LTP / day_change / volume / OI for a given symbol — fixing the
 * pinned-shows-zeros asymmetry that motivated the BH migration.
 *
 * Status:
 *   BH1 — shadow dual-write (this file shipped)
 *   BH2 — PositionStrip + MarketPulse pinned read from symbolStore
 *   BH3 — liveLtp writable deleted; SSE writes only here
 *   BH4 — watchQuotesStore deleted; inline /quotes fetch publishes here
 *   BH5 — pulseQuotes contracts published here; mover branch reads here
 *
 * Writers (publishers in marketDataStores.svelte.js):
 *   - publishPositionsRows  ← /api/positions  (poll, ltp_ts=0)
 *   - publishHoldingsRows   ← /api/holdings   (poll, ltp_ts=0)
 *   - publishWatchQuotes    ← /api/watchlist/{id}/quotes (poll, ltp_ts=0)
 *   - publishMoverRows      ← batchQuote(mover universe) (poll, ltp_ts=0)
 *   - publishPulseQuotes    ← batchQuote(in-view) (poll, ltp_ts=0)
 *   - quoteStream.js        ← SSE ticks (ltp_ts=Date.now())
 *
 * Per-field timestamp arbitration
 * ────────────────────────────────
 * SSE ticks (real-time) carry `ltp` only and ALWAYS win for the ltp field;
 * polls carry the whole snapshot but the broker's quote-at-fetch-start is
 * always older than the most recent SSE tick. Two stamps per symbol:
 * `ltp_ts` and `snapshot_ts`. Merges accept new `ltp` only if incoming
 * `ltp_ts >= stored.ltp_ts`, non-LTP fields only if `snapshot_ts >=
 * stored.snapshot_ts`. Polls publish with `ltp_ts=0` so they seed when
 * no SSE has stamped the LTP yet but defer to live ticks otherwise. This
 * kills the SSE-tick-then-late-poll-clobber race the multi-source layout
 * used to have.
 *
 * `stored.ltp_ts` above is gated through `effectiveStoredLtpTs()`
 * (symbolStoreArbitration.js) before comparison: a hydrated `ltp_ts` from
 * before today's session boundary is treated as 0 (unstamped), so a
 * restored yesterday's timestamp can never permanently block today's
 * poll/tick writes. See symbolStoreArbitration.js for the full rationale.
 *
 * Once a WS tick HAS stamped `ltp_ts` today, `isTimestampStale()` gives a
 * REST poll a way to reclaim the field anyway once that stamp itself has
 * gone quiet for `STALE_THRESHOLD_MS` (75s, matching
 * tickStaleness.svelte.js) — closes the "frozen forever" one-way ratchet
 * a permanently-dead WS feed used to create for one symbol.
 *
 * `close` is additionally priority-ordered (`shouldAcceptCloseWrite()`):
 * a lower-priority source (`pulse`/`watch`/`mover`, Kite's documented-
 * stale `ohlc.close`) can't clobber a fresher higher-priority one
 * (`position`/`holding`, the `daily_book`-derived canonical prev_close)
 * for the same symbol. `day_change`/`day_change_pct` are never accepted
 * from a publisher payload — the exposed values are always recomputed
 * (`recomputeDayChange()`) from whichever `ltp`/`close` pair the store
 * currently holds. All three mechanisms, plus the full field-merge loop,
 * live in `computeSymbolMerge()` (symbolStoreArbitration.js) — this file
 * calls it and only performs the side effects (SvelteMap write, dirty-set
 * tracking, tickBus emit, persist scheduling).
 *
 * Persistence
 * ───────────
 * SvelteMap is in-memory. We mirror to localStorage as `{sym: snapshot}`
 * under `rbq.cache.md.symbolStore` so cold mounts paint from cache like
 * positions/holdings already do. Writes are debounced (500ms) to coalesce
 * SSE tick bursts. Prune-on-load drops entries with `touched_at` older
 * than 7 days so closing values survive Fri→Mon dark windows and
 * Diwali-style holiday clusters; anything older with no re-touch is
 * genuinely stale and safe to drop.
 */

import { browser } from '$app/environment';
import { SvelteMap } from 'svelte/reactivity';
import { writable } from 'svelte/store';
import { untrack } from 'svelte';
import { cachedRead, cachedWrite, TTL } from './persistentCache.js';
import { createTickBus } from './tickFlash.svelte.js';
import { setEstSnapReader } from './priceEstimate.js';
import { segmentOpenForExchange } from '../marketHours.js';
import { sessionBoundaryMs, computeSymbolMerge, recomputeDayChange, blankPriorSessionClose, LTP_FIELD_STALE_MS } from './symbolStoreArbitration.js';

const _STORE_KEY = 'md.symbolStore';
// 7 days so closing values for actively-traded symbols survive Friday
// close → Monday open (~65 h dark) plus holiday clusters (Diwali week
// can push 5 trading days dark). Operator: "all stats should show
// closing values after market is closed until it reopens." Anything
// older than a week with no re-touch is genuinely stale and safe to
// prune.
const _PRUNE_AGE_MS = 7 * 24 * 60 * 60 * 1000;

/**
 * @typedef {object} MarketSnapshot
 * @property {number=}  ltp
 * @property {number=}  close
 * @property {number=}  open
 * @property {number=}  high
 * @property {number=}  low
 * @property {number=}  day_change
 * @property {number=}  day_change_pct
 * @property {number=}  volume
 * @property {number=}  oi
 * @property {number=}  bid
 * @property {number=}  ask
 * @property {string=}  exchange
 * @property {string=}  close_source  // priority tag of whoever last won the `close` field (see symbolStoreArbitration.js CLOSE_SOURCE_PRIORITY)
 * @property {number=}  close_ts      // epoch-ms of the last accepted `close` write (session-boundary gated, like ltp_ts)
 * @property {boolean=} price_estimated // the held ltp is a best-estimate/proxy (UI shows "*"); bound to the ltp write
 * @property {number}   ltp_ts        // epoch-ms of last LTP write
 * @property {number}   snapshot_ts   // epoch-ms of last snapshot-field write
 * @property {number}   touched_at    // max(ltp_ts, snapshot_ts) — prune key
 */

/**
 * The shared map. SvelteMap gives fine-grained reactivity: a
 * `$derived(symbolStore.get('TCS'))` only re-runs when TCS specifically
 * changes, not when any symbol changes. Cheap for the 200-500 symbol
 * working set we see in practice.
 *
 * @type {SvelteMap<string, MarketSnapshot>}
 */
export const symbolStore = new SvelteMap();

/**
 * Monotonic write counter — bumps on every mergeSymbolUpdate call that
 * actually wrote at least one field. Consumers that need a "something
 * changed" reactive trigger across the whole map (e.g. MarketPulse's
 * throttle/flash $effect calling ag-Grid refreshCells) subscribe to
 * this writable instead of iterating every entry. Cheaper than
 * `SvelteMap.size` (which only fires on add/remove) and cheaper than
 * scanning the map on every render.
 */
export const symbolTickCount = writable(0);

// Throttled $state tick counter. Incremented by _bumpSnapTick() on every
// SSE update (250ms debounce). liveSnap() reads this to register a reactive
// dependency — consumers use liveSnap() instead of this directly.
let snapTick = $state(0);
let _snapTickTimer = /** @type {ReturnType<typeof setTimeout> | null} */ (null);
function _bumpSnapTick() {
  if (_snapTickTimer) return;
  _snapTickTimer = setTimeout(() => { snapTick++; _snapTickTimer = null; }, 250);
}

/**
 * Single-origin directional tick bus — emits {sym, dir, at} on every
 * real LTP write (throttled 250ms per sym). Consumers (RefreshButton,
 * MarketPulse, PositionStrip) subscribe in onMount and tear down in
 * onDestroy. Direction is computed inside _mergeSymbolWrite where
 * prev + next LTP are both in scope — no extra LTP state here.
 *
 * Additive alongside symbolTickCount: symbolTickCount stays for poll-
 * cadence liveness signals (RefreshButton halo, _liveLtpSnap rebuild);
 * tickBus is the per-tick directional signal for flash animations.
 */
export const tickBus = createTickBus({ throttleMs: 250 });

// ── Dirty-symbol tracking (perf fix, 2026-10) ───────────────────────────────
//
// Lets a consumer building an incremental snapshot (MarketPulse's
// _liveLtpSnap) apply ONLY the symbols that actually changed since its
// last drain instead of rescanning the entire map on every tick.
// Deliberately NOT built on tickBus: tickBus throttles to 250ms PER SYM
// and skips entirely while the tab is hidden or on a symbol's FIRST
// write (no baseline yet, so no direction to report) — none of those
// gates are acceptable here, where a consumer needs to know about every
// write, including a brand-new symbol's first appearance, even while
// backgrounded.
//
// `_resetGen` is bumped by softReset/hardReset — removals aren't tracked
// by the dirty set (it only ever grows with written symbols), so a
// consumer MUST do a full rebuild (not an incremental apply) whenever
// the generation it last observed differs from the current one.
let _dirtySyms = /** @type {Set<string>} */ (new Set());
let _resetGen = 0;

/**
 * Drain and return the symbols written since the last drain, plus the
 * current reset-generation counter.
 * @returns {{ syms: Set<string>, gen: number }}
 */
export function drainDirtySyms() {
  const syms = _dirtySyms;
  _dirtySyms = new Set();
  return { syms, gen: _resetGen };
}

/** Current reset-generation counter (no drain). */
export function getResetGen() {
  return _resetGen;
}

// ── Hydrate from localStorage ────────────────────────────────────────────
//
// Done at module-evaluation time so any consumer reading symbolStore.get(sym)
// before its onMount fires sees cached data immediately. Mirrors the
// positionsStore / holdingsStore pattern in createDataStore.
(function _hydrate() {
  if (!browser) return;
  try {
    const cached = cachedRead(_STORE_KEY);
    if (!cached?.value || typeof cached.value !== 'object') return;
    const now = Date.now();
    for (const [sym, snap] of Object.entries(cached.value)) {
      if (!snap || typeof snap !== 'object') continue;
      const touched = Number(/** @type {any} */ (snap).touched_at) || 0;
      // Defect 4 sibling fix (2026-12-14): `touched_at === 0` used to be
      // treated as "never touched, keep forever" — a defensive guess that
      // was actually backwards. A real, written entry always ends up with
      // a non-zero `touched_at` (every accepted write bumps it); a 0 means
      // the entry never got a genuine accepted write at all, which is
      // itself "immediately prunable/stale", not something to protect.
      if (!touched || now - touched > _PRUNE_AGE_MS) continue;
      // Defect 4 fix (Fix B, 2026-12-14): a stored `ltp` can look fresh
      // via `touched_at` (bumped by OTHER fields) while `ltp` itself has
      // gone stale for far longer — mirrors the same blank computeSymbolMerge
      // applies on write; applied here too so a value that went stale
      // WHILE the tab was closed isn't served as fresh on the next load.
      const _ltpWrittenAt = Number(/** @type {any} */ (snap).ltp_written_at) || 0;
      if (_ltpWrittenAt > 0 && now - _ltpWrittenAt > LTP_FIELD_STALE_MS) {
        delete (/** @type {any} */ (snap).ltp);
        /** @type {any} */ (snap).ltp_ts = 0;
        delete (/** @type {any} */ (snap).ltp_written_at);
      } else if (_ltpWrittenAt === 0) {
        // Defect 4 back-compat gap (2026-12-14, real live incident: a
        // months-old GOLD futures `ltp` served from localStorage during a
        // closed weekend). Fix B's blanking above only fires when
        // `ltp_written_at` exists — but every entry cached BEFORE Fix B
        // shipped has no such field at all, so that path can never reach
        // a pre-fix stale `ltp`; it would otherwise ride forever on
        // `touched_at` bumped by other fields (the exact defect Fix B
        // closes for post-fix entries, left open here for pre-fix ones).
        // Back-compat-safe fallback: blank only when the stored `ltp_ts`
        // itself predates the CURRENT trading session's own boundary. A
        // value from TODAY's session (e.g. loaded minutes before this fix
        // shipped, genuinely current) must never be blanked merely for
        // lacking the new field; a value from a PRIOR session is
        // unambiguously stale regardless of field provenance.
        const _ltpTs = Number(/** @type {any} */ (snap).ltp_ts) || 0;
        if (_ltpTs > 0 && _ltpTs < sessionBoundaryMs()) {
          delete (/** @type {any} */ (snap).ltp);
          /** @type {any} */ (snap).ltp_ts = 0;
        }
      }
      // A previous close written in an earlier session is not this session's.
      blankPriorSessionClose(/** @type {any} */ (snap), sessionBoundaryMs());
      // Defect 3 fix (point 3, PLAN.md): a cached entry may have been
      // written by a pre-fix session and carry a publisher-supplied
      // day_change/day_change_pct computed against a DIFFERENT ltp/close
      // pair than the one it's cached alongside. Recompute from the
      // cached pair itself so the invariant holds immediately on cold
      // load, not only after the next live write.
      const _derived = recomputeDayChange(
        /** @type {any} */ (snap).ltp,
        /** @type {any} */ (snap).close
      );
      if (_derived) {
        /** @type {any} */ (snap).day_change = _derived.day_change;
        /** @type {any} */ (snap).day_change_pct = _derived.day_change_pct;
      } else {
        delete (/** @type {any} */ (snap).day_change);
        delete (/** @type {any} */ (snap).day_change_pct);
      }
      symbolStore.set(String(sym).toUpperCase(), /** @type {any} */ (snap));
    }
  } catch { /* localStorage unavailable (SSR / private mode) */ }
})();

// ── Debounced persistence ────────────────────────────────────────────────
//
// SSE tick bursts (10-30/sec under load) would write to localStorage every
// tick without throttling, which hits a known ~50ms write penalty on some
// browsers. Coalesce to one write per _PERSIST_DEBOUNCE_MS.
//
// 2026-10 perf fix: was 500ms — while ticks flow continuously (the arm-
// once timer resets its OWN deadline on every `_dirty = true` write, but
// since a new write lands well inside the 500ms window virtually every
// time during an active session, the EFFECTIVE write cadence was close
// to 500-700ms, every one of them serialising the ENTIRE symbolStore map
// — growing unboundedly across the session, since the only eviction was
// the one-time prune at hydration (module-load). Bumped the debounce to
// 5s (still an arm-once timer, not a resetting one — see _schedulePersist,
// unchanged logic) AND apply `_PRUNE_AGE_MS` eviction on every write, not
// just at hydration, so entries don't accumulate indefinitely before the
// next cold reload happens to re-prune them.

/** @type {ReturnType<typeof setTimeout> | null} */
let _persistTimer = null;
let _dirty = false;
const _PERSIST_DEBOUNCE_MS = 5000;

/**
 * Build the persist payload from the live symbolStore entries, evicting
 * any entry whose `touched_at` is older than `pruneAgeMs` — same rule as
 * the one-time hydration-time prune above, now also applied on every
 * write so the localStorage blob can't grow across a session between
 * cold reloads. `touched === 0` (never properly stamped — Defect 4
 * sibling fix, 2026-12-14) is now treated as IMMEDIATELY prunable, not
 * kept forever: a real written entry always ends up with a non-zero
 * `touched_at` (every accepted write bumps it), so a 0 means the entry
 * never got a genuine accepted write at all — nothing worth persisting.
 * Matches the hydration prune's own (now-corrected) convention.
 *
 * Exported (pure, entries-in/object-out) so Vitest can test the eviction
 * rule directly — see symbolStorePersist.test.js's mirror + source-grep
 * (this file has top-level $state calls and can't be imported directly).
 *
 * @param {Iterable<[string, MarketSnapshot]>} entries
 * @param {number} now
 * @param {number} pruneAgeMs
 * @returns {Record<string, MarketSnapshot>}
 */
export function buildPersistPayload(entries, now, pruneAgeMs) {
  /** @type {Record<string, MarketSnapshot>} */
  const out = {};
  for (const [sym, snap] of entries) {
    const touched = Number(/** @type {any} */ (snap)?.touched_at) || 0;
    if (!touched || now - touched > pruneAgeMs) continue;
    out[sym] = snap;
  }
  return out;
}

function _schedulePersist() {
  if (!browser) return;
  _dirty = true;
  if (_persistTimer != null) return;
  _persistTimer = setTimeout(() => {
    _persistTimer = null;
    if (!_dirty) return;
    _dirty = false;
    try {
      const out = buildPersistPayload(symbolStore.entries(), Date.now(), _PRUNE_AGE_MS);
      cachedWrite(_STORE_KEY, out, TTL.week);
    } catch { /* quota / privacy mode — non-fatal */ }
  }, _PERSIST_DEBOUNCE_MS);
}

// ── Merge helpers ────────────────────────────────────────────────────────
//
// The full field-arbitration decision — LTP vs snapshot timestamp gating,
// the Defect 1b staleness-ratchet fallback, the Defect 2 close-source
// priority ordering, and the Defect 3 day_change/day_change_pct recompute
// — lives in `computeSymbolMerge()` (symbolStoreArbitration.js), a pure
// function the Vitest suite exercises directly. This file only applies
// the result as a side effect.

/**
 * Merge a single symbol update.
 *
 * @param {string} sym                            — tradingsymbol (case-insensitive)
 * @param {Partial<MarketSnapshot>} fields        — fields to merge; nulls/undef skipped
 * @param {{ ltp_ts?: number, snapshot_ts?: number, closeSource?: string }} [ts]
 *   ltp_ts:      timestamp tied to the LTP value specifically (SSE: receive ts;
 *                poll: poll-completion ts). Defaults to Date.now().
 *   snapshot_ts: timestamp tied to non-LTP fields. Defaults to Date.now().
 *   closeSource: optional priority tag for the `close` field — one of
 *                'position'/'holding' (highest), 'pulse'/'watch', 'mover'
 *                (lowest); omitted = lowest tier (see symbolStoreArbitration.js
 *                CLOSE_SOURCE_PRIORITY). All five publishers in marketDataStores.svelte.js pass it.
 *
 * @returns {boolean} true if any field was written; false if all were
 *                    stale-rejected by ts-arbitration or value-identical.
 */
/**
 * Internal per-symbol write. Same arbitration + field semantics as
 * `mergeSymbolUpdate` but does NOT bump `symbolTickCount` and does
 * NOT schedule persist — callers do that once per batch to avoid
 * N fan-outs on the writable subscriber + N persist timer-arms.
 */
function _mergeSymbolWrite(sym, fields, ts = {}) {
  if (!sym || !fields) return false;
  const key = String(sym).toUpperCase();
  const prev = symbolStore.get(key);
  // Capture prev LTP before any writes so the tickBus diff below can
  // compare against it.
  const _prevLtp = prev?.ltp;

  const { next, changed } = /** @type {{ next: MarketSnapshot, changed: boolean }} */ (computeSymbolMerge(prev, fields, ts, {
    now: Date.now(),
    boundaryMs: sessionBoundaryMs(),
    // estimate-flag clearing needs the row's own exchange state (symbolStoreArbitration.js)
    exchangeOpen: prev?.price_estimated === true ? segmentOpenForExchange(String(prev.exchange || fields?.exchange || '').toUpperCase()) : false,
  }));
  if (!changed) return false;

  symbolStore.set(key, next);
  _dirtySyms.add(key);

  // Emit to tickBus when LTP actually changed — subscribers drive
  // unified flash animations (RefreshButton, MarketPulse, PositionStrip).
  // Gate: prev must be non-null (first write = baseline, no direction) and
  // the new LTP value must have been written (not stale-rejected or zeroed).
  const _newLtp = next.ltp;
  if (_prevLtp != null && _newLtp != null && _newLtp !== _prevLtp) {
    const dir = _newLtp > _prevLtp ? 'up' : _newLtp < _prevLtp ? 'down' : 'flat';
    const _pct = _prevLtp > 0 ? Math.abs((_newLtp - _prevLtp) / _prevLtp * 100) : 0;
    tickBus.emit(key, dir, _pct);
  }

  return true;
}

export function mergeSymbolUpdate(sym, fields, ts = {}) {
  const wrote = _mergeSymbolWrite(sym, fields, ts);
  if (wrote) _schedulePersist();
  // Always bump symbolTickCount, even on a no-op write (value-identical
  // tick or stale-ts reject). The counter is a "tick arrived" liveness
  // signal — RefreshButton's halo + MarketPulse's _liveLtpSnap rebuild
  // depend on it. Bumping only on value changes left the UI looking
  // dead during heavy flat-market ticks because every tick was a no-op
  // write. Throttles downstream (50ms snap rebuild, 250ms halo + 250ms
  // _liveDeltaByRow) absorb the call rate regardless of write outcome.
  if (sym) { symbolTickCount.update(n => n + 1); _bumpSnapTick(); }
  return wrote;
}

/**
 * Batch variant. BH6 fix: coalesces BOTH the persist scheduling AND
 * the `symbolTickCount` writable bump to one each per batch — a
 * fetcher writing 300 mover rows used to fire 300 subscriber callbacks
 * (the flush-timer guard prevented 300 ag-Grid refreshes but didn't
 * stop Svelte's scheduler from running every $effect that subscribed
 * to symbolTickCount 300×).
 *
 * @param {Array<{ sym: string, fields: Partial<MarketSnapshot>, ts?: { ltp_ts?: number, snapshot_ts?: number } }>} updates
 * @returns {number} count of updates that wrote at least one field
 */
export function mergeSymbolBatch(updates) {
  if (!Array.isArray(updates)) return 0;
  let n = 0;
  for (const u of updates) {
    if (_mergeSymbolWrite(u.sym, u.fields, u.ts)) n++;
  }
  if (n > 0) _schedulePersist();
  // Always bump — even on empty batches (which represent "a fetch
  // cycle completed with no rows", still a liveness signal that
  // RefreshButton + MarketPulse should see). One bump per call
  // (not per item) preserves the BH6 anti-saturation fix.
  symbolTickCount.update(c => c + 1);
  _bumpSnapTick();
  return n;
}

/**
 * Convenience lookup — null if the symbol has never been written.
 * Consumers in BH2 use `$derived(getSnapshot(sym))` to scope re-runs
 * to that sym specifically.
 *
 * @param {string | null | undefined} sym
 * @returns {MarketSnapshot | null}
 */
export function getSnapshot(sym) {
  if (!sym) return null;
  return symbolStore.get(String(sym).toUpperCase()) ?? null;
}
setEstSnapReader(getSnapshot); // "*" estimate marker reads the held price's flag (priceEstimate.js)

/**
 * Reactive snapshot getter safe for use inside $derived / $derived.by().
 *
 * Plain getSnapshot() reads directly from the SvelteMap, which tracks its
 * internal per-key sources as reactive dependencies. When a tick updates
 * any key, Svelte calls increment(version) on the map — if that write lands
 * while a $derived is evaluating a different source, Svelte throws
 * state_unsafe_mutation. liveSnap() avoids this by:
 *   1. Tracking snapTick (a throttled $state counter, ≤4Hz) as the
 *      reactive trigger — the $derived re-runs when new data arrives.
 *   2. Reading the map inside untrack() — no SvelteMap source dependency,
 *      so the unsafe write path is never triggered.
 *
 * Usage:
 *   import { liveSnap } from '$lib/data/symbolStore.svelte.js';
 *
 *   // Safe inside $derived — replaces getSnapshot() + manual untrack pattern
 *   const ltp = $derived(liveSnap(sym)?.ltp ?? null);
 *   const _hByAcct = $derived.by(() => liveSnap(sym)?.ltp);
 *
 * @param {string | null | undefined} sym
 * @returns {import('./symbolStore.svelte.js').MarketSnapshot | null}
 */
export function liveSnap(sym) {
  void snapTick;
  return untrack(() => getSnapshot(sym));
}

// ── Refresh-cycle reset paths (BH1) ──────────────────────────────────────
//
// Mirrors the backend's runtime_state.set_mode("off"|"soft"|"hard") flow.
// When the operator flips refresh mode from /admin/health:
//
//   soft — backend bypasses cache+DB and re-fetches from broker.
//          Frontend symbolStore drops in-memory entries so the next
//          poll/tick populates from the freshly-fetched broker data.
//          localStorage is kept as a stale-while-revalidate fallback
//          (no UI blank-flash; replaced field-by-field as new data lands).
//
//   hard — soft + backend recycles ticker (TickerManager.recycle()).
//          Frontend additionally wipes localStorage so a page reload
//          doesn't resurrect potentially-bad cached values, AND triggers
//          an SSE restart so the rebuilt backend ticker re-snapshots
//          cleanly into a clean frontend store. Same intent as the
//          ticker recycle: nothing pre-recycle survives.
//
// Both are called from the refreshCycle.applyPersistenceMode() wrapper
// (frontend/src/lib/data/refreshCycle.js) so every surface that flips
// modes gets identical cleanup. Direct callers should not call these
// in isolation — the backend call must succeed first.

/**
 * Soft reset: drop in-memory state; localStorage preserved.
 * @returns {number} count of entries dropped
 */
export function softReset() {
  const n = symbolStore.size;
  symbolStore.clear();
  // Cancel any pending persist write so we don't silently clobber the
  // localStorage blob the operator just kept on purpose. Without this,
  // a write scheduled before softReset fires after the .clear() and
  // serializes the empty map to disk — defeating the stale-while-
  // revalidate intent for the SOFT path. (BH1 audit RISK fix.)
  if (_persistTimer != null) {
    clearTimeout(_persistTimer);
    _persistTimer = null;
  }
  _dirty = false;
  // Bump the reset generation so a dirty-set-driven incremental consumer
  // (MarketPulse's _liveLtpSnap) knows removals happened and does a full
  // rebuild on its next flush instead of trusting the (removal-blind)
  // dirty set.
  _resetGen++;
  // BH6 fix: bump tickCount so consumers tracking symbolTickCount
  // (MarketPulse's _liveLtpSnap rebuilder, refresh-pulse $effects)
  // see the cleared state immediately. Without this, _liveLtpSnap
  // kept the pre-reset values until the next SSE tick fired —
  // operator-visible as a stale-looking UI after flipping to SOFT.
  symbolTickCount.update(c => c + 1);
  return n;
}

/**
 * Hard reset: drop in-memory state AND localStorage.
 * Cancels any pending persist write so we don't immediately
 * re-persist an empty map on top of the freshly-cleared blob.
 * @returns {number} count of entries dropped
 */
export function hardReset() {
  const n = symbolStore.size;
  symbolStore.clear();
  if (_persistTimer != null) {
    clearTimeout(_persistTimer);
    _persistTimer = null;
  }
  _dirty = false;
  // See softReset's matching comment — removals aren't dirty-set-tracked.
  _resetGen++;
  if (browser) {
    try {
      // Write an empty object through the cache layer so the next
      // hydrate() pass sees the cleared state immediately (also
      // covers the edge where another tab read mid-clear).
      cachedWrite(_STORE_KEY, {}, TTL.week);
    } catch { /* quota / privacy mode — non-fatal */ }
  }
  // BH6 fix: bump tickCount (see softReset note).
  symbolTickCount.update(c => c + 1);
  return n;
}
