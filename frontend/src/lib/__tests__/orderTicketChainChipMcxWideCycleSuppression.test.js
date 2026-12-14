/**
 * orderTicketChainChipMcxWideCycleSuppression.test.js
 *
 * 2026-12-14 follow-up audit fix — behavioral coverage for `OrderTicket.svelte`'s
 * `_chainChip` derived block's suppression of an UNHELD MCX option header on one
 * of the four bimonthly-cycle roots (GOLD, GOLDM, SILVER, SILVERM).
 *
 * Background: an earlier same-day fix (see `order_ticket_underlying_anchor_
 * resolver.spec.js` items 1-4) made `_rootSym` resolve for the FIRST time on any
 * MCX/CDS OPTION ticket — previously `rootOf()` returned the contract unchanged
 * for an option (its own "options / equities pass through" comment), so
 * `_rootSym` was always null and nothing rendered. That fix had a confirmed side
 * effect: for an UNHELD GOLD/GOLDM/SILVER/SILVERM option ticket specifically (the
 * four MCX roots whose real futures trade on a wider-than-monthly cycle than
 * their options — see `resolveUnderlying.js`'s own `resolveChainHeaderChip`/
 * `pickHeldAnchorContract` docstrings and the backend's
 * `resolve_mcx_option_underlying_future()` docstring, derivatives.py), with no
 * held position to anchor against, the only fallback left is the front-month
 * future — CONFIRMED WRONG for these four roots specifically (~₹2,100 off on
 * GOLD: a December GOLD option ticket showed the December future's price and
 * computed ATM/ITM/OTM moneyness against it, when the real anchor is the
 * February future). Before the earlier fix, nothing rendered at all (a silent
 * gap); after it, the header rendered confidently wrong data — worse.
 *
 * Fix (this file covers): `_chainChip` now suppresses the header entirely
 * (`{ ltpSym: null, ltp: null, resolvedSym: null }`) for exactly this case —
 * exchange MCX, root in `MCX_WIDE_CYCLE_ROOTS`, ticket symbol is an option, and
 * `pickHeldAnchorContract` resolves nothing on the ticket's own month-filtered
 * rows — restoring the PRE-earlier-fix behaviour (no header) for that one case
 * only. `_underlyingLtp` becomes null in this case, which the template's own
 * `{#if _rootSym && _underlyingLtp != null}` gate (A1 header) and the B6
 * moneyness guard (`if (!_strike || !_optType || !_underlyingLtp) return null;`)
 * both already treat as "nothing to show" — the header element is genuinely
 * ABSENT from the DOM, not present-but-blank (see the structural assertion in
 * the sibling Playwright spec).
 *
 * No exported constant for this exact 4-root set exists anywhere in the
 * codebase (confirmed by grep across backend and frontend) — the backend's old
 * hardcoded `_MCX_VERIFIED_MONTHLY_FUTURES` name-list was deliberately removed
 * 2026-11-28, and both the backend and `resolveUnderlying.js` now derive this
 * purely from live instrument data, which an unheld ticket has no access to
 * here. `OrderTicket.svelte`'s own `MCX_WIDE_CYCLE_ROOTS` therefore mirrors the
 * set documented identically in `resolveUnderlying.js` (~line 389-390) and the
 * backend's `resolve_mcx_option_underlying_future()` docstring
 * (derivatives.py:751), rather than reusing a constant that does not exist.
 *
 * These tests extract the REAL `_chainChip` derived block out of
 * OrderTicket.svelte (not a hand-written shadow copy) and EXECUTE it with the
 * REAL `decomposeSymbol`/`pickHeldAnchorContract`/`resolveChainHeaderChip`/
 * `filterHeldRowsByContractMonth` imports from `resolveUnderlying.js` and
 * `decomposeSymbol.js` — same `new Function` extraction pattern as
 * `orderTicketAutoFillStaleness.test.js`'s `storeLtp` coverage. Playwright (the
 * sibling structural spec) cannot do this: this repo's playwright.config.js has
 * no SvelteKit `$lib` alias resolution, so a genuine behavioral check belongs in
 * Vitest.
 *
 * Five quality dimensions per feedback_test_dimensions.md:
 *  1. SSOT   — executes the REAL `_chainChip` logic and the REAL
 *              resolveUnderlying.js helpers it calls, never a reimplementation
 *              that could silently diverge from the shipped formula
 *  2. Perf   — pure function calls, no DOM, no network, no component mount
 *  3. Stale  — explicitly guards against the over-suppression failure mode (an
 *              unheld NFO option or an unheld non-wide-cycle MCX commodity
 *              option must still render) and the held-position-unaffected case
 *  4. Reuse  — no new resolution logic invented; this only exercises the real
 *              `pickHeldAnchorContract`/`resolveChainHeaderChip` tier chain
 *  5. UX     — the exact confirmed-wrong-price regression (wrong contract's
 *              price shown confidently) is reproduced pre-fix-shape and proven
 *              absent post-fix; the genuinely-correct cases (NFO, other MCX
 *              commodities, held GOLD) are proven to still render
 */

import { describe, it, expect } from 'vitest';
import SRC from '../order/OrderTicket.svelte?raw';
import { decomposeSymbol } from '$lib/data/decomposeSymbol.js';
import {
  pickHeldAnchorContract,
  resolveChainHeaderChip,
  filterHeldRowsByContractMonth,
} from '$lib/data/resolveUnderlying.js';

const scriptStart = SRC.indexOf('<script');
const scriptEnd = SRC.indexOf('</script>');
const script = SRC.slice(scriptStart, scriptEnd);

/** Balanced-brace slice starting at a `const NAME = $derived(.by)?(` marker —
 *  same convention as the sibling Playwright spec's `sliceDerivedBlock`. */
function sliceDerivedBlock(/** @type {string} */ name) {
  const re = new RegExp(`const ${name}\\s*=\\s*\\$derived(?:\\.by)?\\(`);
  const m = script.match(re);
  expect(m, `could not locate "const ${name} = $derived..." in OrderTicket.svelte`).toBeTruthy();
  const idx = m.index;
  let depth = 0, i = idx + m[0].length - 1, seenOpen = false;
  for (; i < script.length; i++) {
    if (script[i] === '(') { depth++; seenOpen = true; }
    else if (script[i] === ')') { depth--; if (seenOpen && depth === 0) { i++; break; } }
  }
  return script.slice(idx, i);
}

/** Extracts the REAL `MCX_WIDE_CYCLE_ROOTS` constant's literal array text and
 *  evaluates it — proves the shipped set is exactly the four documented
 *  roots, never a reimplementation of it. */
function _realMcxWideCycleRoots() {
  const idx = script.indexOf('const MCX_WIDE_CYCLE_ROOTS');
  expect(idx).toBeGreaterThan(-1);
  const lineEnd = script.indexOf('\n', idx);
  const line = script.slice(idx, lineEnd);
  const m = line.match(/new Set\((\[[^\]]*\])\)/);
  expect(m).not.toBeNull();
  // eslint-disable-next-line no-new-func
  return new Function(`return new Set(${m[1]});`)();
}

/**
 * Extracts the REAL `_chainChip` arrow-function BODY (everything between the
 * `$derived.by(() => {` and its matching closing brace) and compiles it into a
 * callable fed the exact free variables the block references, so the test
 * exercises the shipped logic verbatim — never a hand-written reimplementation
 * that could silently diverge.
 *
 * The `$instrumentsCacheVersion` reactive-dependency read at the top of the
 * block is a bare expression statement with no assignment — harmless to
 * execute as a plain value read inside the extracted function (it's passed in
 * as a parameter, value unused beyond being read).
 */
function _realChainChipFn() {
  const re = /const _chainChip\s*=\s*\$derived\.by\(\(\) => \{/;
  const m = script.match(re);
  expect(m, 'could not locate "const _chainChip = $derived.by(() => {" in OrderTicket.svelte').toBeTruthy();
  const idx = m.index;
  const bodyStart = idx + m[0].length; // just past the opening `{`
  let depth = 1, i = bodyStart;
  for (; i < script.length; i++) {
    if (script[i] === '{') depth++;
    else if (script[i] === '}') { depth--; if (depth === 0) break; }
  }
  const body = script.slice(bodyStart, i);
  // eslint-disable-next-line no-new-func
  return new Function(
    '$instrumentsCacheVersion',
    '_rootSym',
    '_resolvedSymbol',
    'symbol',
    'decomposeSymbol',
    'portfolioStore',
    'filterHeldRowsByContractMonth',
    'MCX_WIDE_CYCLE_ROOTS',
    '_exchange',
    '_resolvedExchange',
    'exchange',
    'pickHeldAnchorContract',
    'resolveChainHeaderChip',
    'findNearestFuture',
    'liveSnap',
    body,
  );
}

describe('OrderTicket.svelte — _chainChip MCX wide-cycle-root suppression (2026-12-14 follow-up audit fix)', () => {
  it('MCX_WIDE_CYCLE_ROOTS is exactly GOLD, GOLDM, SILVER, SILVERM (the documented bimonthly-cycle set, not a reimplementation)', () => {
    const roots = _realMcxWideCycleRoots();
    expect([...roots].sort()).toEqual(['GOLD', 'GOLDM', 'SILVER', 'SILVERM']);
  });

  it('unheld GOLD option (no held position anywhere) suppresses the header — ltp/ltpSym/resolvedSym all null', () => {
    const chainChipFn = _realChainChipFn();
    const result = chainChipFn(
      1,                        // $instrumentsCacheVersion
      'GOLD',                   // _rootSym
      'GOLD26DEC125000CE',      // _resolvedSymbol (unheld Dec GOLD call)
      '',                       // symbol
      decomposeSymbol,
      { positions: { rows: [] }, holdings: { rows: [] } }, // portfolioStore — no held rows anywhere
      filterHeldRowsByContractMonth,
      _realMcxWideCycleRoots(),
      'MCX',                    // _exchange
      '',                       // _resolvedExchange
      '',                       // exchange
      pickHeldAnchorContract,
      resolveChainHeaderChip,
      () => null,               // findNearestFuture — must never even be consulted
      () => undefined,          // liveSnap — must never even be consulted
    );
    expect(result).toEqual({ ltpSym: null, ltp: null, resolvedSym: null });
  });

  it('unheld GOLD option still suppresses even when _exchange is stale "NSE" (cold-cache mount default) — the gate does not depend on exchange', () => {
    // Regression guard: GOLD/GOLDM/SILVER/SILVERM options exist ONLY on
    // MCX, so root-in-set + option-kind already implies MCX structurally.
    // `_exchange` initializes to 'NSE' ($state default) and
    // `_resolvedExchange` can sit at that same stale default for one
    // render during a cold instruments-cache mount — an earlier draft of
    // this fix gated on `exch === 'MCX'` too, which would have let the
    // confirmed-wrong front-month price render during exactly this
    // window. The shipped gate has no exchange check at all.
    const chainChipFn = _realChainChipFn();
    const findNearestFuture = () => ({ s: 'GOLD26DECFUT', e: 'MCX' });
    const liveSnap = () => ({ ltp: 79800.0, day_change_pct: 0.1 });
    const result = chainChipFn(
      1,
      'GOLD',
      'GOLD26DEC125000CE',
      '',
      decomposeSymbol,
      { positions: { rows: [] }, holdings: { rows: [] } },
      filterHeldRowsByContractMonth,
      _realMcxWideCycleRoots(),
      'NSE',                    // _exchange — stale cold-cache default, NOT 'MCX'
      '',                       // _resolvedExchange — also not yet resolved
      '',                       // exchange
      pickHeldAnchorContract,
      resolveChainHeaderChip,
      findNearestFuture,
      liveSnap,
    );
    expect(result).toEqual({ ltpSym: null, ltp: null, resolvedSym: null });
  });

  it('control: unheld NFO option (non-MCX, non-wide-cycle) still renders via the front-month fallback — no over-suppression', () => {
    const chainChipFn = _realChainChipFn();
    const liveSnap = (sym) => (sym === 'NIFTY 50' ? { ltp: 24500.25, day_change_pct: 0.42 } : undefined);
    const result = chainChipFn(
      1,
      'NIFTY',
      'NIFTY26DEC22000CE',
      '',
      decomposeSymbol,
      { positions: { rows: [] }, holdings: { rows: [] } },
      filterHeldRowsByContractMonth,
      _realMcxWideCycleRoots(),
      'NFO',                    // _exchange — not MCX, so the gate never engages
      '',
      '',
      pickHeldAnchorContract,
      resolveChainHeaderChip,
      () => null,
      liveSnap,
    );
    expect(result.ltp).toBe(24500.25);
    expect(result.ltpSym).toBe('NIFTY 50');
  });

  it('control: unheld CRUDEOIL option (MCX, but NOT a wide-cycle root) still renders via the front-month fallback — no over-suppression', () => {
    const chainChipFn = _realChainChipFn();
    const findNearestFuture = (root) => (root === 'CRUDEOIL' ? { s: 'CRUDEOIL26JUNFUT', e: 'MCX' } : null);
    const liveSnap = (sym) => (sym === 'CRUDEOIL26JUNFUT' ? { ltp: 5420.0, day_change_pct: -0.3 } : undefined);
    const result = chainChipFn(
      1,
      'CRUDEOIL',
      'CRUDEOIL26JUN5400PE',   // unheld CRUDEOIL Jun option — same-month-as-future is genuinely correct here
      '',
      decomposeSymbol,
      { positions: { rows: [] }, holdings: { rows: [] } },
      filterHeldRowsByContractMonth,
      _realMcxWideCycleRoots(), // the REAL shipped set — CRUDEOIL is correctly absent from it
      'MCX',
      '',
      '',
      pickHeldAnchorContract,
      resolveChainHeaderChip,
      findNearestFuture,
      liveSnap,
    );
    expect(result.ltp).toBe(5420.0);
    expect(result.ltpSym).toBe('CRUDEOIL26JUNFUT');
  });

  it('control: unheld GOLD FUTURE ticket (not an option) still renders — the suppression only ever applies to an option kind', () => {
    const chainChipFn = _realChainChipFn();
    const findNearestFuture = (root) => (root === 'GOLD' ? { s: 'GOLD26DECFUT', e: 'MCX' } : null);
    const liveSnap = (sym) => (sym === 'GOLD26DECFUT' ? { ltp: 79800.0, day_change_pct: 0.1 } : undefined);
    const result = chainChipFn(
      1,
      'GOLD',
      'GOLD26DECFUT',
      '',
      decomposeSymbol,
      { positions: { rows: [] }, holdings: { rows: [] } },
      filterHeldRowsByContractMonth,
      _realMcxWideCycleRoots(),
      'MCX',
      '',
      '',
      pickHeldAnchorContract,
      resolveChainHeaderChip,
      findNearestFuture,
      liveSnap,
    );
    expect(result.ltp).toBe(79800.0);
    expect(result.ltpSym).toBe('GOLD26DECFUT');
  });

  it('held GOLD position (real backend-resolved anchor) still resolves its real anchor correctly — completely unaffected by this fix', () => {
    const chainChipFn = _realChainChipFn();
    // A held GOLD Feb option position, carrying the backend's own
    // real-anchor field — exactly the shape positions.py's
    // `_enrich_position_greeks` attaches to a live MCX option row.
    const heldRow = {
      tradingsymbol: 'GOLD26FEB124000PE',
      underlying_anchor_contract: 'GOLD26FEBFUT',
    };
    const liveSnap = (sym) => (sym === 'GOLD26FEBFUT' ? { ltp: 81900.5, day_change_pct: 0.65 } : undefined);
    const result = chainChipFn(
      1,
      'GOLD',
      'GOLD26FEB125000CE',     // the ticket itself — same contract month (26FEB) as the held row
      '',
      decomposeSymbol,
      { positions: { rows: [heldRow] }, holdings: { rows: [] } },
      filterHeldRowsByContractMonth,
      _realMcxWideCycleRoots(),
      'MCX',
      '',
      '',
      pickHeldAnchorContract,
      resolveChainHeaderChip,
      () => null,              // front-month fallback must never be consulted — the anchor wins
      liveSnap,
    );
    expect(result.ltpSym).toBe('GOLD26FEBFUT');
    expect(result.resolvedSym).toBe('GOLD26FEBFUT');
    expect(result.ltp).toBe(81900.5);
    // Confirms the real anchor (Feb), never the confirmed-wrong
    // front-month fallback (Dec) a naive reversion of this fix could
    // reintroduce for the held case too.
    expect(result.ltpSym).not.toBe('GOLD26DECFUT');
  });

  it('a held row in a DIFFERENT contract month is excluded by filterHeldRowsByContractMonth — the unheld-month GOLD ticket still suppresses', () => {
    const chainChipFn = _realChainChipFn();
    // Held GOLD Feb position exists, but THIS ticket is for Dec — month
    // scoping (Fix #3) must exclude the Feb row, so pickHeldAnchorContract
    // resolves nothing and the Dec ticket still suppresses.
    const heldRow = {
      tradingsymbol: 'GOLD26FEB124000PE',
      underlying_anchor_contract: 'GOLD26FEBFUT',
    };
    const result = chainChipFn(
      1,
      'GOLD',
      'GOLD26DEC125000CE',
      '',
      decomposeSymbol,
      { positions: { rows: [heldRow] }, holdings: { rows: [] } },
      filterHeldRowsByContractMonth,
      _realMcxWideCycleRoots(),
      'MCX',
      '',
      '',
      pickHeldAnchorContract,
      resolveChainHeaderChip,
      () => null,
      () => undefined,
    );
    expect(result).toEqual({ ltpSym: null, ltp: null, resolvedSym: null });
  });

  it('SILVERM (the mini-contract sibling) is also suppressed when unheld — not just the four names hand-picked for GOLD', () => {
    const chainChipFn = _realChainChipFn();
    const result = chainChipFn(
      1,
      'SILVERM',
      'SILVERM26DEC95000CE',
      '',
      decomposeSymbol,
      { positions: { rows: [] }, holdings: { rows: [] } },
      filterHeldRowsByContractMonth,
      _realMcxWideCycleRoots(),
      'MCX',
      '',
      '',
      pickHeldAnchorContract,
      resolveChainHeaderChip,
      () => null,
      () => undefined,
    );
    expect(result).toEqual({ ltpSym: null, ltp: null, resolvedSym: null });
  });
});
