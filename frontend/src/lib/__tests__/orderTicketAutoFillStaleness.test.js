/**
 * orderTicketAutoFillStaleness.test.js
 *
 * 2026-12-14 pre-merge audit fix — `OrderTicket.svelte`'s `_autoFillFromQuote()`
 * (added the same day, same audit pass) prefers the canonical, SSE-tick-driven
 * `liveSnap(sym)?.ltp` over the ticket's own 2s depth-poll `_lastQuote.ltp`,
 * gated on `isTimestampStale(snap.ltp_ts, Date.now())`.
 *
 * Bug: `isTimestampStale(storedTs, now)` (symbolStoreArbitration.js) returns
 * `false` ("not stale") whenever `storedTs <= 0` — by design, for ITS OWN
 * caller (`computeSymbolMerge`'s write-arbitration gate), where `ltp_ts: 0`
 * stored means "nothing authoritative yet, accept any write". Reusing that
 * same function here, with no `ltp_ts > 0` guard, answers a DIFFERENT
 * question ("is this a recent live tick?") incorrectly: EVERY REST publisher
 * in this codebase (`marketDataStores.svelte.js` — positions, holdings,
 * watchlist, pulse, movers — confirmed via grep, 5/5 call sites) writes
 * `ltp_ts: 0` on purpose, including the pre-open `ltp = prev_close` pin. Any
 * such REST-origin entry — or one simply cold-hydrated from localStorage with
 * no `ltp_ts` ever stamped — read as "fresh" under the unguarded check and
 * could silently override the ticket's own genuinely fresh depth-poll price
 * for a LIVE order's LIMIT-price auto-fill.
 *
 * Verified exhaustively (not assumed) that `ltp_ts > 0` means "written by a
 * real SSE tick, stamped at receive time": `mergeSymbolUpdate`/
 * `mergeSymbolBatch` (symbolStore.svelte.js) are called from exactly two
 * places in the whole frontend —
 *   - quoteStream.js `_onSnapshot`/`_onTick`: always `{ ltp_ts: Date.now() }`
 *   - marketDataStores.svelte.js (5 REST publishers): always `{ ltp_ts: 0 }`
 * — and `computeSymbolMerge` only ever bumps the STORED `ltp_ts` when the
 * write actually carries an `ltp` field (symbolStoreArbitration.js:392), so
 * a snapshot-only/close-only write can never backslide it to a false
 * `Date.now()` default either. No writer anywhere leaks a positive `ltp_ts`
 * with no genuine WS tick behind it.
 *
 * Fix: require `snap.ltp_ts > 0` in addition to the existing non-stale
 * check, so a REST-origin (`ltp_ts === 0`) or never-ticked entry always
 * falls through to the depth-poll's own `_lastQuote.ltp` — exactly as it
 * did before the 2026-12-14 change that introduced this guard.
 *
 * These tests extract the REAL `storeLtp` expression text out of
 * OrderTicket.svelte (not a hand-written shadow copy) and evaluate it with
 * the REAL `isTimestampStale` import, so a regression to the unguarded shape
 * fails the first test directly and a drift between this test and the
 * shipped formula is impossible — same `new Function` extraction pattern as
 * `orderCardLimitPrice.test.js`'s `_filled` coverage.
 *
 * Five quality dimensions per feedback_test_dimensions.md:
 *  1. SSOT   — the real `isTimestampStale` (symbolStoreArbitration.js) and
 *              the real extracted `storeLtp` expression, never reimplemented
 *  2. Perf   — pure text/regex + one small function eval, no DOM, no network
 *  3. Stale  — explicitly guards against the pre-fix unguarded shape
 *              (`snap?.ltp && !isTimestampStale(...)` with no `ltp_ts > 0`)
 *              reappearing
 *  4. Reuse  — no new staleness helper invented; reuses `isTimestampStale`
 *  5. UX     — a REST-origin/cold-hydrated price never wins over a fresh
 *              depth-poll price on a live order's price auto-fill
 */

import { describe, it, expect } from 'vitest';
import SRC from '../order/OrderTicket.svelte?raw';
import { isTimestampStale } from '$lib/data/symbolStoreArbitration.js';

const scriptStart = SRC.indexOf('<script');
const scriptEnd = SRC.indexOf('</script>');
const script = SRC.slice(scriptStart, scriptEnd);

/** Pulls the real `return (...)` predicate out of the `const storeLtp =
 *  untrack(() => { ... return (...) ? snap.ltp : null; });` block and
 *  compiles it into a callable so the test exercises the shipped logic
 *  verbatim, not a reimplementation that could silently diverge. The
 *  surrounding `untrack(() => { ... })` wrapper (added so `sym`/`liveSnap`
 *  reads don't register as reactive dependencies of the calling $effect —
 *  see the sibling Playwright spec's "wraps the sym + liveSnap read in
 *  untrack" assertion) has no bearing on the VALUE this predicate returns,
 *  so stripping it here is safe and keeps this extraction robust to that
 *  wrapper's own exact formatting. */
function _realStoreLtpFn() {
  const idx = script.indexOf('const storeLtp');
  expect(idx).toBeGreaterThan(-1);
  const blockEnd = script.indexOf('});', idx);
  expect(blockEnd).toBeGreaterThan(-1);
  const block = script.slice(idx, blockEnd);
  const exprMatch = block.match(/return\s*(\(.*\))\s*\?\s*snap\.ltp\s*:\s*null;/);
  expect(exprMatch).not.toBeNull();
  // eslint-disable-next-line no-new-func
  return new Function('snap', 'isTimestampStale', 'Date', `return (${exprMatch[1]}) ? snap.ltp : null;`);
}

describe('OrderTicket.svelte — _autoFillFromQuote storeLtp staleness gate (2026-12-14)', () => {
  it('requires snap.ltp_ts > 0 in addition to the non-stale check (pre-fix regression guard)', () => {
    const idx = script.indexOf('const storeLtp');
    const blockEnd = script.indexOf('});', idx);
    const block = script.slice(idx, blockEnd);
    expect(block).toMatch(/snap\?\.ltp\s*&&\s*snap\.ltp_ts\s*>\s*0\s*&&\s*!isTimestampStale\(snap\.ltp_ts,\s*Date\.now\(\)\)/);
    // Pre-fix unguarded shape must be gone — it would also match the
    // broader regex above if present without the `ltp_ts > 0` clause, so
    // this is a belt-and-suspenders literal-absence check too.
    expect(script).not.toMatch(/\(snap\?\.ltp && !isTimestampStale\(snap\.ltp_ts, Date\.now\(\)\)\) \? snap\.ltp : null;/);
  });

  it('wraps the sym/liveSnap read in untrack() so the calling $effect keeps its pre-change dependency set', () => {
    const idx = script.indexOf('const storeLtp');
    const line = script.slice(idx, script.indexOf('\n', idx));
    expect(line).toMatch(/const storeLtp = untrack\(\(\) => \{/);
    const blockEnd = script.indexOf('});', idx);
    const block = script.slice(idx, blockEnd + 3);
    // liveSnap() and the _resolvedSymbol/symbol read must be INSIDE the
    // untrack callback, not after it closes.
    expect(block).toMatch(/liveSnap\(sym\)/);
    expect(block).toMatch(/_resolvedSymbol \|\| symbol/);
  });

  it('a REST-origin entry (ltp_ts: 0) with a wrong/stale price is rejected — storeLtp resolves null', () => {
    const storeLtpFn = _realStoreLtpFn();
    // A position/holding/watchlist/pulse/mover REST poll, or a
    // cold-hydrated-from-localStorage entry that never got a real SSE
    // tick — both write/carry ltp_ts: 0.
    const snap = { ltp: 999.99, ltp_ts: 0 };
    const storeLtp = storeLtpFn(snap, isTimestampStale, Date);
    expect(storeLtp).toBeNull();
  });

  it('end-to-end: depth-poll price wins over a REST-origin stale store price', () => {
    const storeLtpFn = _realStoreLtpFn();
    const snap = { ltp: 999.99, ltp_ts: 0 };
    const storeLtp = storeLtpFn(snap, isTimestampStale, Date);
    const lastQuote = { ltp: 123.45, bid: 123.0, ask: 123.5 };
    // Reproduces the real `pick` chain from _autoFillFromQuote.
    const pick = (storeLtp && storeLtp > 0)
      ? storeLtp
      : (lastQuote.ltp && lastQuote.ltp > 0)
        ? lastQuote.ltp
        : null;
    expect(pick).toBe(123.45);
    expect(pick).not.toBe(999.99);
  });

  it('a genuinely recent WS tick (ltp_ts within the staleness window) is still trusted and wins', () => {
    const storeLtpFn = _realStoreLtpFn();
    const snap = { ltp: 777.77, ltp_ts: Date.now() - 1_000 };
    const storeLtp = storeLtpFn(snap, isTimestampStale, Date);
    expect(storeLtp).toBe(777.77);
    const lastQuote = { ltp: 123.45 };
    const pick = (storeLtp && storeLtp > 0) ? storeLtp : lastQuote.ltp;
    expect(pick).toBe(777.77);
  });

  it('a stale-but-positive WS ltp_ts (feed gone quiet beyond the threshold) falls through', () => {
    const storeLtpFn = _realStoreLtpFn();
    const snap = { ltp: 777.77, ltp_ts: Date.now() - 10 * 60_000 };
    const storeLtp = storeLtpFn(snap, isTimestampStale, Date);
    expect(storeLtp).toBeNull();
  });

  it('no snap / null ltp resolves to null (no-op, falls through to depth poll)', () => {
    const storeLtpFn = _realStoreLtpFn();
    expect(storeLtpFn(null, isTimestampStale, Date)).toBeNull();
    expect(storeLtpFn({ ltp: null, ltp_ts: Date.now() }, isTimestampStale, Date)).toBeNull();
  });
});
