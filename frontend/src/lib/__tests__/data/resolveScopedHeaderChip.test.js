// @ts-nocheck
import { describe, it, expect } from 'vitest';
import { readFileSync } from 'node:fs';
import {
  mcxUnderlyingFutureForExpiry, resolveMcxOptionUnderlyingFuture, resolveScopedHeaderChip,
} from '../../data/resolveUnderlying.js';
import { resolveLegRequestQty } from '../../order/lotQty.js';

// GOLD: futures on a wider cycle than options (Dec option -> Feb future).
const FUTS = {
  GOLD: [
    { s: 'GOLD26DECFUT', e: 'MCX', x: '2026-12-04' },
    { s: 'GOLD27FEBFUT', e: 'MCX', x: '2027-02-05' },
  ],
  CRUDEOIL: [
    { s: 'CRUDEOIL26DECFUT', e: 'MCX', x: '2026-12-18' },
    { s: 'CRUDEOIL27JANFUT', e: 'MCX', x: '2027-01-19' },
  ],
  NIFTY: [{ s: 'NIFTY26DECFUT', e: 'NFO', x: '2026-12-29' }],
};
const listFuts = (u) => FUTS[u] || [];
const INST = {
  GOLD26DEC125000CE: { s: 'GOLD26DEC125000CE', u: 'GOLD', t: 'CE', x: '2026-12-31', e: 'MCX' },
  CRUDEOIL26DEC5000CE: { s: 'CRUDEOIL26DEC5000CE', u: 'CRUDEOIL', t: 'CE', x: '2026-12-14', e: 'MCX' },
  GOLD26DECFUT: { s: 'GOLD26DECFUT', u: 'GOLD', t: 'FUT', x: '2026-12-04', e: 'MCX' },
};
const getInst = (s) => INST[String(s).toUpperCase()] || null;

describe('resolveMcxOptionUnderlyingFuture — computed from instruments, no root list', () => {
  it('GOLD Dec-31 option -> Feb future (earliest future with expiry >= option expiry)', () => {
    expect(resolveMcxOptionUnderlyingFuture('GOLD26DEC125000CE', getInst, listFuts)).toBe('GOLD27FEBFUT');
  });
  it('CRUDEOIL option -> same-month future', () => {
    expect(resolveMcxOptionUnderlyingFuture('CRUDEOIL26DEC5000CE', getInst, listFuts)).toBe('CRUDEOIL26DECFUT');
  });
  it('null for futures, unknown rows, non-MCX futures, cold cache', () => {
    expect(resolveMcxOptionUnderlyingFuture('GOLD26DECFUT', getInst, listFuts)).toBeNull();
    expect(resolveMcxOptionUnderlyingFuture('NOPE', getInst, listFuts)).toBeNull();
    expect(mcxUnderlyingFutureForExpiry('NIFTY', '2026-12-29', listFuts)).toBeNull();
    expect(mcxUnderlyingFutureForExpiry('GOLD', '2026-12-31', () => [])).toBeNull();
  });
});

describe('resolveScopedHeaderChip — ONE chip resolver', () => {
  const decompose = (s) => ({ month: s.includes('DEC') ? '2026-12' : '2027-02', root: s.match(/^[A-Z]+/)[0] });
  const nearest = (u) => (listFuts(u)[0] ? { s: listFuts(u)[0].s, e: listFuts(u)[0].e } : null);
  const base = { decomposeSym: decompose, getInst, findNearestFut: nearest, listFuts, getLiveLtp: (s) => ({ GOLD26DECFUT: 1, CRUDEOIL26DECFUT: 5 }[s]) };

  it('unheld GOLD option whose real future is NOT front-month => blank (never a wrong price)', () => {
    const r = resolveScopedHeaderChip({ ...base, root: 'GOLD', rows: [], targetMonth: '2026-12', optionExpiryIso: '2026-12-31' });
    expect(r).toEqual({ ltpSym: null, ltp: null, resolvedSym: null });
  });
  it('same scope via chain expiry gives the identical blank (SymbolPanel path)', () => {
    const r = resolveScopedHeaderChip({ ...base, root: 'GOLD', rows: [], targetExpiryIso: '2026-12-31', optionExpiryIso: '2026-12-31' });
    expect(r.ltp).toBeNull();
  });
  it('unheld CRUDEOIL option whose real future IS front-month keeps the front-month price', () => {
    const r = resolveScopedHeaderChip({ ...base, root: 'CRUDEOIL', rows: [], targetMonth: '2026-12', optionExpiryIso: '2026-12-14' });
    expect(r.ltpSym).toBe('CRUDEOIL26DECFUT');
    expect(r.ltp).toBe(5);
  });
  it('futures ticket (no optionExpiryIso) is never suppressed', () => {
    const r = resolveScopedHeaderChip({ ...base, root: 'GOLD', rows: [], targetMonth: '2026-12' });
    expect(r.ltpSym).toBe('GOLD26DECFUT');
  });
});

describe('resolveLegRequestQty', () => {
  const rows = { GOLDM26DEC125000CE: { ls: 10, t: 'CE' } };
  const get = (s) => rows[s] || null;
  it('reads the lot size from the instrument row, never the leg claim', () => {
    expect(resolveLegRequestQty({ sym: 'goldm26dec125000ce', exchange: 'MCX', lotSize: 10, lots: 2 }, get))
      .toMatchObject({ ok: true, quantity: 2, lotSize: 10, isFO: true });
    expect(resolveLegRequestQty({ sym: 'GOLDM26DEC125000CE', exchange: 'MCX', lotSize: 1, lots: 2 }, get).ok).toBe(false);
    expect(resolveLegRequestQty({ sym: 'GOLDM26DEC999CE', exchange: 'MCX', lotSize: 10, lots: 2 }, get).ok).toBe(false);
  });
});

describe('source guards — dedup / dead code stays gone', () => {
  const ot = readFileSync('src/lib/order/OrderTicket.svelte', 'utf8');
  const sp = readFileSync('src/lib/SymbolPanel.svelte', 'utf8');
  const oc = readFileSync('src/lib/order/OptionChainTab.svelte', 'utf8');
  it('OrderTicket: one _effExchange, no silent NFO default, dead fns gone', () => {
    expect(ot).toMatch(/const _effExchange = \$derived\(/);
    expect(ot).not.toMatch(/\|\| 'NFO'/);
    expect(ot).not.toMatch(/_validateLotSizeResolved|_exchangeTouched|MCX_WIDE_CYCLE_ROOTS/);
    expect(ot).toMatch(/resolveScopedHeaderChip/);
  });
  it('SymbolPanel: dead picker code gone, shared chip resolver + leg qty helper used', () => {
    expect(sp).not.toMatch(/_onSymbolInput|_pickSymbol\b|_symbolQuery|_symbolOpen|_symbolSuggestions|activeTabIsTicketLike/);
    expect(sp).toMatch(/resolveScopedHeaderChip/);
    expect(sp).toMatch(/resolveLegRequestQty/);
  });
  it('OptionChainTab: toast/leg keys are per-tradingsymbol', () => {
    expect(oc).toMatch(/function _quickKeyOpt\(\/\*\* @type \{string\} \*\/ sym\)/);
    expect(oc).not.toMatch(/_quickKeyOpt\((k|strike|result\.strike),/);
  });
});
