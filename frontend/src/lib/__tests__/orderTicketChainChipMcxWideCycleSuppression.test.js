/**
 * orderTicketChainChipMcxWideCycleSuppression.test.js
 *
 * REWRITTEN 2026-12-15: the hardcoded MCX_WIDE_CYCLE_ROOTS list (GOLD, GOLDM,
 * SILVER, SILVERM) is gone. OrderTicket's `_chainChip` now calls the shared
 * `resolveScopedHeaderChip`, which blanks an UNHELD MCX option's header only
 * when the front-month future is NOT the option's real underlying future —
 * computed from listed instruments (earliest future with expiry >= the
 * option's expiry). Same observable behaviour for the wide-cycle roots, but
 * data-driven.
 *
 * The REAL `_chainChip` body is extracted from OrderTicket.svelte and executed
 * with the REAL resolveUnderlying.js / decomposeSymbol.js helpers.
 */
import { describe, it, expect } from 'vitest';
import SRC from '../order/OrderTicket.svelte?raw';
import { decomposeSymbol } from '$lib/data/decomposeSymbol.js';
import { resolveScopedHeaderChip } from '$lib/data/resolveUnderlying.js';

const script = SRC.slice(SRC.indexOf('<script'), SRC.indexOf('</script>'));

function _realChainChipFn() {
  const m = script.match(/const _chainChip\s*=\s*\$derived\.by\(\(\) => \{/);
  expect(m, 'could not locate _chainChip in OrderTicket.svelte').toBeTruthy();
  const bodyStart = m.index + m[0].length;
  let depth = 1, i = bodyStart;
  for (; i < script.length; i++) {
    if (script[i] === '{') depth++;
    else if (script[i] === '}') { depth--; if (depth === 0) break; }
  }
  // eslint-disable-next-line no-new-func
  return new Function(
    '$instrumentsCacheVersion', '_rootSym', '_resolvedSymbol', 'symbol', 'decomposeSymbol',
    'portfolioStore', 'getInstrument', 'findNearestFuture', 'liveSnap', 'listFutures',
    'resolveScopedHeaderChip', script.slice(bodyStart, i),
  );
}

const FUTS = {
  GOLD: [{ s: 'GOLD26DECFUT', e: 'MCX', x: '2026-12-04' }, { s: 'GOLD27FEBFUT', e: 'MCX', x: '2027-02-05' }],
  SILVERM: [{ s: 'SILVERM26DECFUT', e: 'MCX', x: '2026-11-30' }, { s: 'SILVERM27FEBFUT', e: 'MCX', x: '2027-02-26' }],
  CRUDEOIL: [{ s: 'CRUDEOIL26JUNFUT', e: 'MCX', x: '2026-06-19' }],
  NIFTY: [{ s: 'NIFTY26DECFUT', e: 'NFO', x: '2026-12-29' }],
};
const INST = {
  GOLD26DEC125000CE: { u: 'GOLD', t: 'CE', x: '2026-12-31', e: 'MCX' },
  GOLD26FEB125000CE: { u: 'GOLD', t: 'CE', x: '2027-02-05', e: 'MCX' },
  SILVERM26DEC95000CE: { u: 'SILVERM', t: 'CE', x: '2026-12-31', e: 'MCX' },
  CRUDEOIL26JUN5400PE: { u: 'CRUDEOIL', t: 'PE', x: '2026-06-15', e: 'MCX' },
  NIFTY26DEC22000CE: { u: 'NIFTY', t: 'CE', x: '2026-12-29', e: 'NFO' },
};
const getInstrument = (s) => INST[String(s).toUpperCase()] || null;
const listFutures = (u) => FUTS[u] || [];
const findNearestFuture = (root) => (FUTS[root]?.[0] ? { s: FUTS[root][0].s, e: FUTS[root][0].e } : null);
const empty = { positions: { rows: [] }, holdings: { rows: [] } };

function run(rootSym, sym, portfolio = empty, liveSnap = () => undefined) {
  return _realChainChipFn()(1, rootSym, sym, '', decomposeSymbol, portfolio,
    getInstrument, findNearestFuture, liveSnap, listFutures, resolveScopedHeaderChip);
}
const BLANK = { ltpSym: null, ltp: null, resolvedSym: null };

describe('OrderTicket _chainChip — data-driven unheld-option suppression', () => {
  it('no hardcoded root list remains in the component', () => {
    expect(script).not.toMatch(/const MCX_WIDE_CYCLE_ROOTS/);
  });
  it('unheld GOLD Dec option (real future = Feb, front = Dec) blanks the header', () => {
    expect(run('GOLD', 'GOLD26DEC125000CE', empty, () => ({ ltp: 79800 }))).toEqual(BLANK);
  });
  it('SILVERM sibling blanks too — derived from data, not a hand-picked name', () => {
    expect(run('SILVERM', 'SILVERM26DEC95000CE')).toEqual(BLANK);
  });
  it('unheld NFO option still renders (not an MCX future set)', () => {
    const r = run('NIFTY', 'NIFTY26DEC22000CE', empty, (s) => (s === 'NIFTY 50' ? { ltp: 24500.25 } : undefined));
    expect(r.ltp).toBe(24500.25);
  });
  it('unheld CRUDEOIL option whose real future IS front-month still renders', () => {
    const r = run('CRUDEOIL', 'CRUDEOIL26JUN5400PE', empty, (s) => (s === 'CRUDEOIL26JUNFUT' ? { ltp: 5420 } : undefined));
    expect(r).toMatchObject({ ltpSym: 'CRUDEOIL26JUNFUT', ltp: 5420 });
  });
  it('unheld GOLD FUTURE ticket (not an option) is never suppressed', () => {
    const r = run('GOLD', 'GOLD26DECFUT', empty, (s) => (s === 'GOLD26DECFUT' ? { ltp: 79800 } : undefined));
    expect(r).toMatchObject({ ltpSym: 'GOLD26DECFUT', ltp: 79800 });
  });
  it('held GOLD Feb position resolves its real anchor', () => {
    const held = { tradingsymbol: 'GOLD26FEB124000PE', underlying_anchor_contract: 'GOLD27FEBFUT' };
    const r = run('GOLD', 'GOLD26FEB125000CE', { positions: { rows: [held] }, holdings: { rows: [] } },
      (s) => (s === 'GOLD27FEBFUT' ? { ltp: 81900.5 } : undefined));
    expect(r).toMatchObject({ ltpSym: 'GOLD27FEBFUT', ltp: 81900.5 });
  });
  it('a held row in a DIFFERENT contract month is excluded; the Dec ticket still blanks', () => {
    const held = { tradingsymbol: 'GOLD26FEB124000PE', underlying_anchor_contract: 'GOLD27FEBFUT' };
    expect(run('GOLD', 'GOLD26DEC125000CE', { positions: { rows: [held] }, holdings: { rows: [] } })).toEqual(BLANK);
  });
});
