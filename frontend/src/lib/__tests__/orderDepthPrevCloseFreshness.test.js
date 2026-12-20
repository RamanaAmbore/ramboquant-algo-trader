/**
 * orderDepthPrevCloseFreshness.test.js
 *
 * 2026-12-14 audit follow-up fix — `OrderDepth.svelte`'s `_prevClose`
 * `$derived.by` (the ticket's "Prev" chip above the bid/ask depth ladder)
 * prefers the canonical, priority-arbitrated `liveSnap(symbol)?.close`
 * over this component's own 2s REST quote poll `q.ohlc.close` (which is
 * BHAV-copy-sourced and documented stale overnight — docs/reference/nav-pnl.md "Kite
 * close_price stale overnight").
 *
 * Gap this closes: the first cut of that preference had NO freshness
 * check on the store's own `close` value. A symbol an operator hasn't
 * actively viewed in a while can carry a `close` restored from
 * localStorage that is one or more full trading SESSIONS old — and that
 * stale value would silently beat a genuinely fresh, correct
 * `ohlc.close` from the CURRENT session's live quote.
 *
 * Fix: only trust the store's `close` when `close_ts` (symbolStore's own
 * per-field write timestamp) is from the CURRENT trading session —
 * `close_ts >= sessionBoundaryMs()`, the exact same session-boundary
 * convention `symbolStoreArbitration.js` already uses for `close`'s own
 * write arbitration (docs/reference/frontend-ui.md "Single arbitrated value per field — close
 * is priority-ordered"). A stale or never-timestamped store `close` falls
 * through to the raw `ohlc.close`, exactly as the original fix intended.
 *
 * These tests extract the REAL `_prevClose` expression text out of
 * OrderDepth.svelte (not a hand-written shadow copy) and evaluate it with
 * the REAL `sessionBoundaryMs` import, so a regression to the unguarded
 * shape — or a freshness gate that silently stops gating — fails these
 * tests directly, and a drift between this test and the shipped formula
 * is impossible. Same `new Function` extraction pattern as
 * `orderTicketAutoFillStaleness.test.js`'s `storeLtp` coverage.
 *
 * Five quality dimensions per feedback_test_dimensions.md:
 *  1. SSOT   — extracts and evaluates the real shipped `_prevClose` body,
 *              with the real `sessionBoundaryMs` import, never a
 *              reimplemented copy that could silently diverge.
 *  2. Perf   — pure text/regex + one small function eval, no DOM/network.
 *  3. Stale  — explicitly guards against the pre-follow-up unguarded
 *              shape (`liveSnap(symbol)?.close` with no `close_ts` check)
 *              reappearing.
 *  4. Reuse  — no new freshness helper invented; reuses `sessionBoundaryMs`.
 *  5. UX     — a symbol's stale, full-session(s)-old cached `close` never
 *              beats a genuinely fresh same-session `ohlc.close`; a
 *              genuinely current-session store `close` is still preferred
 *              over the raw REST poll field (today's earlier fix is not
 *              reverted by this freshness gate).
 */

import { describe, it, expect } from 'vitest';
import SRC from '../order/OrderDepth.svelte?raw';
import { sessionBoundaryMs } from '$lib/data/symbolStoreArbitration.js';

const scriptStart = SRC.indexOf('<script');
const scriptEnd = SRC.indexOf('</script>');
const script = SRC.slice(scriptStart, scriptEnd);

/**
 * Pulls the real `const _prevClose = $derived.by(() => { ... });` body out
 * of OrderDepth.svelte and compiles it into a callable so the test
 * exercises the shipped logic verbatim, not a reimplementation that could
 * silently diverge. The body references `symbol`, `liveSnap`, `q` and
 * `sessionBoundaryMs` as free variables (all component-scope in the real
 * file) — injected here as function parameters.
 */
function _realPrevCloseFn() {
  const marker = 'const _prevClose = $derived.by(() => {';
  const idx = script.indexOf(marker);
  expect(idx, 'could not locate "const _prevClose = $derived.by(() => {" in OrderDepth.svelte').toBeGreaterThan(-1);
  const bodyStart = idx + marker.length;
  const blockEnd = script.indexOf('});', bodyStart);
  expect(blockEnd).toBeGreaterThan(-1);
  const body = script.slice(bodyStart, blockEnd);
  // eslint-disable-next-line no-new-func
  return new Function('symbol', 'liveSnap', 'q', 'sessionBoundaryMs', body);
}

describe('OrderDepth.svelte — _prevClose session-freshness gate (2026-12-14 follow-up)', () => {
  it('requires a close_ts check gated on sessionBoundaryMs() (pre-follow-up regression guard)', () => {
    const marker = 'const _prevClose = $derived.by(() => {';
    const idx = script.indexOf(marker);
    const blockEnd = script.indexOf('});', idx);
    const body = script.slice(idx, blockEnd);
    expect(body).toMatch(/close_ts/);
    expect(body).toMatch(/sessionBoundaryMs\(\)/);
    // Pre-follow-up unguarded shape must be gone — a bare
    // `Number(liveSnap(symbol)?.close)` with no close_ts/session gate.
    expect(script).not.toMatch(/const store = symbol \? Number\(liveSnap\(symbol\)\?\.close\) : NaN;/);
  });

  it('a stale store close (timestamped from a PRIOR session) loses to a fresh ohlc.close', () => {
    const fn = _realPrevCloseFn();
    const boundary = sessionBoundaryMs();
    const priorSessionTs = boundary - 24 * 60 * 60 * 1000; // yesterday's session
    const liveSnap = (sym) => (sym === 'GOLD26DECFUT'
      ? { close: 151000, close_ts: priorSessionTs }
      : null);
    const q = { ohlc: { close: 152500 } };
    const result = fn('GOLD26DECFUT', liveSnap, q, sessionBoundaryMs);
    expect(result).toBe(152500);
    expect(result).not.toBe(151000);
  });

  it('a store close with NO close_ts at all (pre-fix cached entry) also falls through to ohlc.close', () => {
    const fn = _realPrevCloseFn();
    const liveSnap = (sym) => (sym === 'GOLD26DECFUT' ? { close: 151000 } : null);
    const q = { ohlc: { close: 152500 } };
    const result = fn('GOLD26DECFUT', liveSnap, q, sessionBoundaryMs);
    expect(result).toBe(152500);
  });

  it('a CURRENT-session store close is still preferred over ohlc.close (control — today\'s earlier fix is not reverted)', () => {
    const fn = _realPrevCloseFn();
    const boundary = sessionBoundaryMs();
    const currentSessionTs = boundary + 60_000; // 1 minute into today's session
    const liveSnap = (sym) => (sym === 'GOLD26DECFUT'
      ? { close: 151000, close_ts: currentSessionTs }
      : null);
    const q = { ohlc: { close: 152500 } };
    const result = fn('GOLD26DECFUT', liveSnap, q, sessionBoundaryMs);
    expect(result).toBe(151000);
    expect(result).not.toBe(152500);
  });

  it('no symbol, no store entry, and no raw ohlc.close resolves to null (never blank-crashes)', () => {
    const fn = _realPrevCloseFn();
    const liveSnap = () => null;
    const result = fn(null, liveSnap, {}, sessionBoundaryMs);
    expect(result).toBeNull();
  });

  it('no symbolStore entry at all falls back to the raw ohlc.close (never-visited symbol, matches earlier fix)', () => {
    const fn = _realPrevCloseFn();
    const liveSnap = () => null;
    const q = { ohlc: { close: 152500 } };
    const result = fn('BRAND_NEW_SYMBOL', liveSnap, q, sessionBoundaryMs);
    expect(result).toBe(152500);
  });

  it('a current-session store close of 0/negative is not trusted, falls through to ohlc.close', () => {
    const fn = _realPrevCloseFn();
    const boundary = sessionBoundaryMs();
    const liveSnap = (sym) => (sym === 'X' ? { close: 0, close_ts: boundary + 1000 } : null);
    const q = { ohlc: { close: 100 } };
    const result = fn('X', liveSnap, q, sessionBoundaryMs);
    expect(result).toBe(100);
  });
});
