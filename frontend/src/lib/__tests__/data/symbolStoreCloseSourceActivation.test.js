/**
 * symbolStoreCloseSourceActivation.test.js
 *
 * Activation regression test for the `closeSource` priority-tag mechanism
 * (symbolStoreArbitration.js's `CLOSE_SOURCE_PRIORITY` / `closeSourcePriority` /
 * `shouldAcceptCloseWrite`). That mechanism was built and unit-tested in an
 * earlier session but shipped INERT — no real publisher in
 * marketDataStores.svelte.js passed a `closeSource` tag, so every write
 * compared equal (priority 0) and the pre-existing last-write-wins-by-
 * recency behavior was unchanged in production.
 *
 * This session tags the five real publishers:
 *   _publishPositionsRows → 'position'   _publishHoldingsRows → 'holding'
 *   _publishWatchQuotes   → 'watch'      publishPulseQuotes   → 'pulse'
 *   _publishMoverRows     → 'mover'
 *
 * marketDataStores.svelte.js has top-level `$state(...)` calls elsewhere in
 * the file (documented in marketDataStoresMeta.test.js's own header) and
 * cannot be imported directly in this harness (no svelte-compiler plugin in
 * vitest.config.js). This file follows the SAME verbatim-execution
 * convention already used by orderCardLimitPrice.test.js: extract the real
 * function source text via a Vite `?raw` import and brace-matching, then
 * compile it with `new Function(...)` so the test runs the ACTUAL shipped
 * publisher bodies — never a hand-written mirror that could silently
 * diverge from the real wiring the prior agent built.
 *
 * `computeSymbolMerge` (symbolStoreArbitration.js) IS imported directly
 * here — it's a plain pure module with no runes, which is exactly why it
 * was extracted out of symbolStore.svelte.js in the first place. The fake
 * `mergeSymbolBatch` below reproduces only the trivial per-update loop
 * `_mergeSymbolWrite`/`mergeSymbolBatch` perform in symbolStore.svelte.js
 * (confirmed byte-for-byte via symbolStoreMergeWiring.test.js's own
 * source-grep: `computeSymbolMerge(prev, fields, ts, { now: Date.now(),
 * boundaryMs: sessionBoundaryMs() })`) — the real decision logic under
 * test is 100% the shipped `computeSymbolMerge`, not a reimplementation.
 *
 * Five quality dimensions:
 *  1. SSOT   — exercises the REAL extracted publisher bodies + the REAL
 *              imported computeSymbolMerge; no parallel reimplementation
 *              of either side of the merge decision.
 *  2. Perf   — no I/O; `new Function` compilation is a one-time cost per
 *              test, consistent with the existing orderCardLimitPrice.js
 *              convention.
 *  3. Stale  — the core assertion is a regression guard for exactly the
 *              "mechanically correct but inert" gap this session closes:
 *              a later-arriving, lower-priority write must still lose to
 *              an earlier higher-priority one for the SAME symbol.
 *  4. Reuse  — reuses the identical CLOSE_SOURCE_PRIORITY tiers already
 *              unit-tested in symbolStoreArbitration.test.js; this file
 *              adds the missing "wired through the real publishers" leg.
 *  5. UX     — proves a held position's canonical daily_book-derived
 *              prev_close can no longer be clobbered by a stale Kite
 *              ohlc.close arriving from a watchlist/pulse/mover poll that
 *              merely happens to run later — the exact defect
 *              CLOSE_SOURCE_PRIORITY exists to prevent.
 */

import { describe, it, expect } from 'vitest';
import src from '$lib/data/marketDataStores.svelte.js?raw';
import { computeSymbolMerge, pickSettlementRows } from '$lib/data/symbolStoreArbitration.js';
import { estimatedField } from '$lib/data/moverShape.js';

/**
 * Extract the FULL function declaration text (including the `function
 * name(...)` header and body) by brace-matching from the first `{` after
 * the name. Works for both `function name(` and `export function name(`
 * since indexOf matches the substring regardless of the `export ` prefix.
 * @param {string} name
 */
function extractFunctionSource(name) {
  const marker = `function ${name}(`;
  const start = src.indexOf(marker);
  expect(start, `${name} not found in marketDataStores.svelte.js`).toBeGreaterThan(-1);
  const bodyStart = src.indexOf('{', start);
  let depth = 0;
  for (let i = bodyStart; i < src.length; i++) {
    if (src[i] === '{') depth++;
    else if (src[i] === '}') {
      depth--;
      if (depth === 0) return src.slice(start, i + 1);
    }
  }
  throw new Error(`unterminated function body for ${name}`);
}

/**
 * Compiles the real extracted function text into a callable, closing over
 * a `mergeSymbolBatch` implementation supplied by the caller — the free
 * variables the real publisher bodies reference (imported at the top of the
 * real module): mergeSymbolBatch, plus the real `estimatedField` (#141) and `pickSettlementRows` (#186).
 * @param {string} name
 * @param {(updates: any[]) => void} mergeSymbolBatchImpl
 */
function compileRealPublisher(name, mergeSymbolBatchImpl) {
  const text = extractFunctionSource(name);
  // eslint-disable-next-line no-new-func
  const factory = new Function('mergeSymbolBatch', 'estimatedField', 'pickSettlementRows', `${text}\nreturn ${name};`);
  return factory(mergeSymbolBatchImpl, estimatedField, pickSettlementRows);
}

/**
 * A minimal store standing in for symbolStore's SvelteMap + the real
 * mergeSymbolBatch/_mergeSymbolWrite side-effect wrapper, backed by the
 * REAL computeSymbolMerge decision logic. No SvelteMap, no dirty-set
 * tracking, no tickBus — those are symbolStore.svelte.js side effects,
 * irrelevant to the close-priority decision under test (and exactly the
 * runes-bearing code this file can't import directly — see header).
 */
function makeFakeStore() {
  const map = new Map();
  return {
    map,
    mergeSymbolBatch(updates) {
      for (const u of updates) {
        const prev = map.get(u.sym);
        const { next, changed } = computeSymbolMerge(prev, u.fields, u.ts, {
          now: Date.now(),
          boundaryMs: 0, // isolate from the day-boundary gate — covered elsewhere
        });
        if (changed) map.set(u.sym, next);
      }
    },
  };
}

describe('closeSource activation — real publisher functions wired to CLOSE_SOURCE_PRIORITY', () => {
  it('_publishPositionsRows tags closeSource: "position"', () => {
    const txt = extractFunctionSource('_publishPositionsRows');
    expect(txt).toMatch(/closeSource:\s*'position'/);
  });

  it('_publishHoldingsRows tags closeSource: "holding"', () => {
    const txt = extractFunctionSource('_publishHoldingsRows');
    expect(txt).toMatch(/closeSource:\s*'holding'/);
  });

  it('_publishWatchQuotes tags closeSource: "watch"', () => {
    const txt = extractFunctionSource('_publishWatchQuotes');
    expect(txt).toMatch(/closeSource:\s*'watch'/);
  });

  it('publishPulseQuotes tags closeSource: "pulse"', () => {
    const txt = extractFunctionSource('publishPulseQuotes');
    expect(txt).toMatch(/closeSource:\s*'pulse'/);
  });

  it('_publishMoverRows tags closeSource: "mover"', () => {
    const txt = extractFunctionSource('_publishMoverRows');
    expect(txt).toMatch(/closeSource:\s*'mover'/);
  });

  it('a later pulse-tagged write cannot overwrite a fresher position-tagged close for the same symbol — through the REAL _publishPositionsRows and publishPulseQuotes bodies', () => {
    const { map, mergeSymbolBatch } = makeFakeStore();
    const _publishPositionsRows = compileRealPublisher('_publishPositionsRows', mergeSymbolBatch);
    const publishPulseQuotes = compileRealPublisher('publishPulseQuotes', mergeSymbolBatch);

    // 1) Position publisher writes the canonical daily_book-derived prev_close.
    _publishPositionsRows([
      { tradingsymbol: 'TCS', last_price: 4010, prev_close: 4000, day_change: 10, exchange: 'NSE' },
    ]);
    expect(map.get('TCS').close).toBe(4000);
    expect(map.get('TCS').close_source).toBe('position');

    // 2) A LATER pulse poll (Kite's documented-stale ohlc.close) tries to
    // overwrite it with a different value. Despite genuinely running
    // after (snapshot_ts is later or equal), it must lose on priority.
    publishPulseQuotes([
      { tradingsymbol: 'TCS', ltp: 4012, close: 9999, exchange: 'NSE' },
    ]);
    expect(map.get('TCS').close).toBe(4000); // unchanged — position's close survives
    expect(map.get('TCS').close_source).toBe('position');
  });

  it('a later watch-tagged write cannot overwrite a fresher holding-tagged close for the same symbol — through the REAL _publishHoldingsRows and _publishWatchQuotes bodies', () => {
    const { map, mergeSymbolBatch } = makeFakeStore();
    const _publishHoldingsRows = compileRealPublisher('_publishHoldingsRows', mergeSymbolBatch);
    const _publishWatchQuotes = compileRealPublisher('_publishWatchQuotes', mergeSymbolBatch);

    _publishHoldingsRows([
      {
        tradingsymbol: 'INFY', last_price: 1510, prev_close: 1500,
        day_change: 10, day_change_percentage: 0.67, exchange: 'NSE',
      },
    ]);
    expect(map.get('INFY').close).toBe(1500);
    expect(map.get('INFY').close_source).toBe('holding');

    _publishWatchQuotes({
      1: { quote_symbol: 'INFY', ltp: 1512, close: 7777, exchange: 'NSE' },
    });
    expect(map.get('INFY').close).toBe(1500); // holding's close survives the later watch write
    expect(map.get('INFY').close_source).toBe('holding');
  });

  it('mover (lowest tier) cannot overwrite either position or holding, through the REAL _publishMoverRows body', () => {
    const { map, mergeSymbolBatch } = makeFakeStore();
    const _publishPositionsRows = compileRealPublisher('_publishPositionsRows', mergeSymbolBatch);
    const _publishMoverRows = compileRealPublisher('_publishMoverRows', mergeSymbolBatch);

    _publishPositionsRows([
      { tradingsymbol: 'RELIANCE', last_price: 2510, prev_close: 2500, day_change: 10, exchange: 'NSE' },
    ]);
    expect(map.get('RELIANCE').close).toBe(2500);

    _publishMoverRows([
      { tradingsymbol: 'RELIANCE', last_price: 2512, previous_close: 1234, change_pct: 0.5, exchange: 'NSE' },
    ]);
    expect(map.get('RELIANCE').close).toBe(2500); // mover never wins over position
  });

  it('a same-or-higher priority source (e.g. holding overwriting position, equal tier) is still accepted — the fix narrows WHO can overwrite, it does not freeze the field', () => {
    const { map, mergeSymbolBatch } = makeFakeStore();
    const _publishPositionsRows = compileRealPublisher('_publishPositionsRows', mergeSymbolBatch);
    const _publishHoldingsRows = compileRealPublisher('_publishHoldingsRows', mergeSymbolBatch);

    _publishPositionsRows([
      { tradingsymbol: 'WIPRO', last_price: 510, prev_close: 500, day_change: 10, exchange: 'NSE' },
    ]);
    expect(map.get('WIPRO').close).toBe(500);

    // holding is tier 3, same as position — equal priority is accepted
    // per shouldAcceptCloseWrite's `incomingPriority >= storedPriority`.
    _publishHoldingsRows([
      {
        tradingsymbol: 'WIPRO', last_price: 515, prev_close: 505,
        day_change: 10, day_change_percentage: 1.98, exchange: 'NSE',
      },
    ]);
    expect(map.get('WIPRO').close).toBe(505);
    expect(map.get('WIPRO').close_source).toBe('holding');
  });

  it('publishPulseQuotes\' pre-existing skipCloseSymbols opt-in still coexists with the new closeSource tag (not removed, not short-circuited)', () => {
    const { map, mergeSymbolBatch } = makeFakeStore();
    const publishPulseQuotes = compileRealPublisher('publishPulseQuotes', mergeSymbolBatch);

    // First write establishes a baseline close so skip-vs-write is observable.
    publishPulseQuotes([{ tradingsymbol: 'HDFCBANK', ltp: 1600, close: 1590, exchange: 'NSE' }]);
    expect(map.get('HDFCBANK').close).toBe(1590);
    expect(map.get('HDFCBANK').close_source).toBe('pulse');

    // Caller passes skipCloseSymbols for a held position — close omitted
    // entirely for that symbol, regardless of the closeSource tag.
    publishPulseQuotes(
      [{ tradingsymbol: 'HDFCBANK', ltp: 1605, close: 4242, exchange: 'NSE' }],
      { skipCloseSymbols: new Set(['HDFCBANK']) }
    );
    expect(map.get('HDFCBANK').close).toBe(1590); // untouched — close was never offered, not just outranked
    expect(map.get('HDFCBANK').ltp).toBe(1605); // ltp still updates normally
  });
});
