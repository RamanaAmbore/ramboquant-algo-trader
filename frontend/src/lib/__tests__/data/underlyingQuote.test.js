/**
 * underlyingQuote SSOT (#186/#187): one contract rule, settlement-basis previous
 * close, no prior-session close, never -100%.
 */
import { describe, it, expect } from 'vitest';
import {
  buildUnderlyingQuote,
  pickHeldAnchorContract,
} from '$lib/data/resolveUnderlying.js';
import {
  computeSymbolMerge,
  pickSettlementRows,
  blankPriorSessionClose,
  sessionBoundaryMs,
} from '$lib/data/symbolStoreArbitration.js';
import {
  buildUnderlyingQuoteUpdateWithMeta,
  blankPriorSessionQuote,
} from '$lib/data/underlyingQuoteUtils.js';
import { decomposeSymbol } from '$lib/data/decomposeSymbol.js';
// @ts-ignore
import mdsSrc from '$lib/data/marketDataStores.svelte.js?raw';
// @ts-ignore
import storeSrc from '$lib/data/symbolStore.svelte.js?raw';
// @ts-ignore
import spotSrc from '$lib/data/underlyingSpotStore.svelte.js?raw';
// @ts-ignore
import pageSrc from '../../../routes/(algo)/admin/derivatives/+page.svelte?raw';

const ist = (/** @type {string} */ s) => Date.parse(`${s}+05:30`);
const NOW = ist('2026-12-30T11:00:00');
const BOUNDARY = ist('2026-12-30T08:00:00');
const YESTERDAY = ist('2026-12-29T15:00:00');

const INST = /** @type {Record<string, any>} */ ({
  GOLD27JAN150000CE: { x: '2027-01-27', u: 'GOLD', t: 'CE', e: 'MCX' },
  GOLD27MAR150000CE: { x: '2027-03-25', u: 'GOLD', t: 'CE', e: 'MCX' },
});
const FUTS = [
  { s: 'GOLD26DECFUT', e: 'MCX', x: '2026-12-31' },
  { s: 'GOLD27FEBFUT', e: 'MCX', x: '2027-02-05' },
  { s: 'GOLD27APRFUT', e: 'MCX', x: '2027-04-05' },
];

/** @param {any} [over] */
function deps(over = {}) {
  const snaps = over.snaps ?? {};
  return {
    rows: [],
    quotes: {},
    getSnap: (/** @type {string} */ s) => snaps[s] ?? null,
    findNearestFuture: () => FUTS[0],
    listFutures: () => FUTS,
    getInst: (/** @type {string} */ s) => INST[s],
    decomposeSymbol,
    now: NOW,
    ...over,
  };
}

const JAN = { account: 'A1', tradingsymbol: 'GOLD27JAN150000CE', quantity: 1, underlying_anchor_contract: 'GOLD27FEBFUT' };
const MAR = { account: 'A1', tradingsymbol: 'GOLD27MAR150000CE', quantity: 1, underlying_anchor_contract: 'GOLD27APRFUT' };

describe('two accounts on one contract', () => {
  const stale = { account: 'A1', tradingsymbol: 'GOLD27FEBFUT', prev_close: 125800, overnight_quantity: 0, price_estimated: true };
  const good  = { account: 'A2', tradingsymbol: 'GOLD27FEBFUT', prev_close: 123710, overnight_quantity: 1 };

  it('picks the latest settlement whatever the row order', () => {
    for (const rows of [[stale, good], [good, stale]]) {
      expect(pickSettlementRows(rows).get('GOLD27FEBFUT')?.close).toBe(123710);
    }
  });

  it('a reopened row with no stale flag still loses to the carried row', () => {
    const unflagged = { ...stale, price_estimated: false };
    for (const rows of [[unflagged, good], [good, unflagged]]) {
      expect(pickSettlementRows(rows).get('GOLD27FEBFUT')?.close).toBe(123710);
    }
  });

  it('an explicit settlement stamp outranks everything', () => {
    const a = { ...stale, prev_close_at: '2026-12-29T23:30:00+05:30' };
    const b = { ...good, prev_close_at: '2026-12-24T23:30:00+05:30' };
    expect(pickSettlementRows([b, a]).get('GOLD27FEBFUT')?.close).toBe(125800);
  });

  it('a later partial response with only the stale account cannot bring it back', () => {
    const rank = (/** @type {any} */ r) => /** @type {any} */ (pickSettlementRows([r]).get('GOLD27FEBFUT')).rank;
    const write = (/** @type {any} */ prev, /** @type {any} */ row, /** @type {string} */ src, /** @type {number} */ t) =>
      computeSymbolMerge(prev, { close: row.prev_close }, { ltp_ts: 0, snapshot_ts: t, closeSource: src, closeRank: rank(row) },
        { now: t, boundaryMs: BOUNDARY }).next;
    let s = write(null, good, 'position', NOW);
    s = write(s, stale, 'position', NOW + 1000);
    s = write(s, stale, 'holding', NOW + 2000);
    expect(s.close).toBe(123710);
    let r = write(null, stale, 'position', NOW);
    r = write(r, good, 'position', NOW + 1000);
    expect(r.close).toBe(123710);
  });

  it('both book publishers send one settlement close and its rank per symbol', () => {
    expect(mdsSrc.match(/pickSettlementRows\(rows\)/g)?.length).toBe(2);
    expect(mdsSrc.match(/closeRank: best\?\.rank/g)?.length).toBe(2);
  });
});

describe('prior-session close', () => {
  it('the boundary is 08:00 IST', () => {
    expect(sessionBoundaryMs(ist('2026-12-30T07:59:59'))).toBe(ist('2026-12-29T08:00:00'));
    expect(sessionBoundaryMs(ist('2026-12-30T08:00:00'))).toBe(BOUNDARY);
  });

  it('the Friday session stays current over the weekend, until Monday 08:00', () => {
    const fri = ist('2027-01-01T15:00:00');
    for (const at of ['2027-01-02T11:00:00', '2027-01-03T20:00:00', '2027-01-04T07:59:00']) {
      const boundary = sessionBoundaryMs(ist(at));
      expect(boundary).toBe(ist('2027-01-01T08:00:00'));
      const snap = /** @type {any} */ ({ close: 1, close_ts: fri });
      blankPriorSessionClose(snap, boundary);
      expect(snap.close).toBe(1);
      expect(blankPriorSessionQuote({ prev_close: 9, close_at: fri }, boundary).prev_close).toBe(9);
      const q = buildUnderlyingQuote('GOLD', {}, deps({ rows: [JAN], now: ist(at),
        snaps: { GOLD27FEBFUT: { ltp: 2, close: 1, close_ts: fri, close_source: 'position' } } }));
      expect(q.prevClose).toBe(1);
    }
    expect(sessionBoundaryMs(ist('2027-01-04T08:00:00'))).toBe(ist('2027-01-04T08:00:00'));
  });

  it('is blanked on hydrate, ltp kept', () => {
    const snap = /** @type {any} */ ({ ltp: 123000, close: 125800, close_source: 'position', close_ts: YESTERDAY, day_change: -2800, day_change_pct: -2.2 });
    blankPriorSessionClose(snap, BOUNDARY);
    expect(snap).toEqual({ ltp: 123000 });
  });

  it('is blanked when it carries no stamp; a current one is kept', () => {
    const none = /** @type {any} */ ({ close: 1 });
    blankPriorSessionClose(none, BOUNDARY);
    expect(none.close).toBeUndefined();
    const cur = /** @type {any} */ ({ close: 1, close_ts: BOUNDARY + 1 });
    blankPriorSessionClose(cur, BOUNDARY);
    expect(cur.close).toBe(1);
  });

  it('symbolStore hydrate applies it', () => {
    expect(storeSrc).toContain('blankPriorSessionClose(');
  });

  it('an unchanged value is re-stamped, so a later pulse write loses', () => {
    const prev = { ltp_ts: 0, snapshot_ts: YESTERDAY, close: 123710, close_source: 'position', close_ts: YESTERDAY };
    const a = computeSymbolMerge(prev, { close: 123710 }, { snapshot_ts: NOW, ltp_ts: 0, closeSource: 'position' }, { now: NOW, boundaryMs: BOUNDARY });
    expect(a.changed).toBe(true);
    expect(a.next.close_ts).toBe(NOW);
    const b = computeSymbolMerge(a.next, { close: 125800 }, { snapshot_ts: NOW + 1, ltp_ts: 0, closeSource: 'pulse' }, { now: NOW + 1, boundaryMs: BOUNDARY });
    expect(b.next.close).toBe(123710);
    const c = computeSymbolMerge(a.next, { close: 123710 }, { snapshot_ts: NOW + 2, ltp_ts: 0, closeSource: 'position' }, { now: NOW + 2, boundaryMs: BOUNDARY });
    expect(c.changed).toBe(false);
  });

  it('batch cache: blanked on hydrate and never carried forward', () => {
    const old = { ltp: 100, day_pct: 1, prev_close: 99, ltp_at: YESTERDAY, close_at: YESTERDAY };
    expect(blankPriorSessionQuote(old, BOUNDARY)).toMatchObject({ ltp: 100, prev_close: 0, day_pct: null });
    const { quotes } = buildUnderlyingQuoteUpdateWithMeta(
      [{ root: 'GOLD', quoteKey: 'MCX:GOLD26DECFUT' }],
      [{ exchange: 'MCX', tradingsymbol: 'GOLD26DECFUT', ltp: 101 }],
      { GOLD: old }, {}, NOW, NOW);
    expect(quotes.GOLD.prev_close).toBe(0);
    expect(quotes.GOLD.day_pct).toBeNull();
    expect(spotSrc).toContain('blankPriorSessionQuote(');
  });

  it('a front-month roll carries nothing from the old contract', () => {
    const { quotes } = buildUnderlyingQuoteUpdateWithMeta(
      [{ root: 'GOLD', quoteKey: 'MCX:GOLD27FEBFUT' }],
      [{ exchange: 'MCX', tradingsymbol: 'GOLD27FEBFUT', ltp: 0 }],
      { GOLD: { ltp: 100, day_pct: 1, prev_close: 99, ltp_at: NOW, close_at: NOW, quote_key: 'MCX:GOLD26DECFUT' } }, {}, NOW, NOW);
    expect(quotes.GOLD.ltp).toBe(0);
    expect(quotes.GOLD.prev_close).toBe(0);
  });

  it('ltp 0 with a broker change_pct of -100 gives null', () => {
    const { quotes } = buildUnderlyingQuoteUpdateWithMeta(
      [{ root: 'GOLD', quoteKey: 'MCX:GOLD26DECFUT' }],
      [{ exchange: 'MCX', tradingsymbol: 'GOLD26DECFUT', ltp: 0, close: 123710, change_pct: -100 }],
      {}, {}, NOW, NOW);
    expect(quotes.GOLD.day_pct).toBeNull();
  });
});

describe('one contract rule, two expiries held', () => {
  it('nearest anchor without an expiry, in any row order', () => {
    for (const rows of [[JAN, MAR], [MAR, JAN]]) {
      expect(pickHeldAnchorContract('GOLD', rows, decomposeSymbol)).toBe('GOLD27FEBFUT');
      expect(buildUnderlyingQuote('GOLD', {}, deps({ rows })).contract).toBe('GOLD27FEBFUT');
    }
  });

  it('most held legs wins, as the payoff anchor does', () => {
    const rows = [JAN, MAR, { ...MAR, tradingsymbol: 'GOLD27MAR160000CE' }];
    expect(pickHeldAnchorContract('GOLD', rows, decomposeSymbol)).toBe('GOLD27APRFUT');
  });

  it('counts legs per expiry month, not per shared anchor', () => {
    const rows = [
      { tradingsymbol: 'GOLD26DEC150000CE', underlying_anchor_contract: 'GOLD27FEBFUT' },
      JAN, MAR, { ...MAR, tradingsymbol: 'GOLD27MAR160000CE' },
    ];
    expect(pickHeldAnchorContract('GOLD', rows, decomposeSymbol)).toBe('GOLD27APRFUT');
    expect(pickHeldAnchorContract('GOLD', [...rows].reverse(), decomposeSymbol)).toBe('GOLD27APRFUT');
  });

  it('an expiry selects that expiry, held or not', () => {
    for (const rows of [[JAN, MAR], [MAR, JAN]]) {
      expect(buildUnderlyingQuote('GOLD', { expiryIso: '2027-03-25' }, deps({ rows })).contract).toBe('GOLD27APRFUT');
      expect(buildUnderlyingQuote('GOLD', { expiryIso: '2027-01-27' }, deps({ rows })).contract).toBe('GOLD27FEBFUT');
    }
    expect(buildUnderlyingQuote('GOLD', { expiryIso: '2027-01-27' }, deps()).contract).toBe('GOLD27FEBFUT');
  });

  it('an index is priced off its spot symbol', () => {
    expect(buildUnderlyingQuote('NIFTY', { expiryIso: '2027-01-27' }, deps()).contract).toBe('NIFTY 50');
  });
});

describe('buildUnderlyingQuote values', () => {
  const snap = { ltp: 123000, ltp_written_at: NOW, close: 123710, close_ts: BOUNDARY + 5, close_source: 'position' };

  it('settlement close from a book-sourced store value', () => {
    const q = buildUnderlyingQuote('GOLD', {}, deps({ rows: [JAN], snaps: { GOLD27FEBFUT: snap } }));
    expect(q).toEqual({
      contract: 'GOLD27FEBFUT', exchange: 'MCX', ltp: 123000, prevClose: 123710,
      chgPct: ((123000 - 123710) / 123710) * 100, basis: 'settlement', asOf: NOW,
    });
  });

  it('a quote-sourced close is tagged', () => {
    const q = buildUnderlyingQuote('GOLD', {}, deps({ rows: [JAN], snaps: { GOLD27FEBFUT: { ...snap, close_source: 'pulse' } } }));
    expect(q.basis).toBe('quote');
  });

  it('a prior-session close in cache is not used', () => {
    const q = buildUnderlyingQuote('GOLD', {}, deps({ rows: [JAN], snaps: { GOLD27FEBFUT: { ...snap, close_ts: YESTERDAY } } }));
    expect(q).toMatchObject({ ltp: 123000, prevClose: null, chgPct: null, basis: null });
  });

  it('never mixes the front-month cache into an anchor contract', () => {
    const quotes = { GOLD: { ltp: 121000, prev_close: 120000, ltp_at: NOW, close_at: NOW, quote_key: 'MCX:GOLD26DECFUT' } };
    const q = buildUnderlyingQuote('GOLD', {}, deps({ rows: [JAN], quotes }));
    expect(q).toMatchObject({ contract: 'GOLD27FEBFUT', ltp: null, prevClose: null, chgPct: null });
    const anchored = { 'GOLD27FEBFUT__ANCHOR': { ltp: 123000, prev_close: 123710, ltp_at: NOW, close_at: NOW, quote_key: 'MCX:GOLD27FEBFUT' } };
    expect(buildUnderlyingQuote('GOLD', {}, deps({ rows: [JAN], quotes: anchored })))
      .toMatchObject({ ltp: 123000, prevClose: 123710, basis: 'quote', asOf: NOW });
  });

  it('ltp 0 is null, never -100%', () => {
    const q = buildUnderlyingQuote('GOLD', {}, deps({ rows: [JAN], snaps: { GOLD27FEBFUT: { ...snap, ltp: 0 } } }));
    expect(q).toMatchObject({ ltp: null, chgPct: null, prevClose: 123710 });
  });
});

describe('pinned contract: the future the strategy prices off (issue 186)', () => {
  const snaps = {
    GOLD27FEBFUT: { ltp: 123000, close: 123710, close_ts: BOUNDARY + 5, close_source: 'position' },
    GOLD27APRFUT: { ltp: 125500, close: 125000, close_ts: BOUNDARY + 5, close_source: 'position' },
  };

  it('overrides the held anchor and the expiry, so every surface names one contract', () => {
    const q = buildUnderlyingQuote('GOLD', { contract: 'GOLD27APRFUT', expiryIso: '2027-01-27' }, deps({ rows: [JAN], snaps }));
    expect(q).toMatchObject({ contract: 'GOLD27APRFUT', exchange: 'MCX', ltp: 125500, prevClose: 125000 });
    expect(q.chgPct).toBeCloseTo(0.4, 10);
  });

  it("the strategy's own spot / close stand in only when nothing else is known for that contract", () => {
    const fb = { contract: 'GOLD27APRFUT', fallbackLtp: 111, fallbackClose: 100 };
    expect(buildUnderlyingQuote('GOLD', fb, deps({ snaps }))).toMatchObject({ ltp: 125500, prevClose: 125000 });
    expect(buildUnderlyingQuote('GOLD', fb, deps())).toMatchObject({ ltp: 111, prevClose: 100, basis: 'quote' });
    expect(buildUnderlyingQuote('GOLD', { fallbackLtp: 111, fallbackClose: 100 }, deps({ rows: [JAN] })))
      .toMatchObject({ contract: 'GOLD27FEBFUT', ltp: null, prevClose: null });
  });

  it("the strategy's close never pairs with a market price", () => {
    const rows = [{ ...MAR, underlying_ltp: 122000 }];
    expect(buildUnderlyingQuote('GOLD', { contract: 'GOLD27APRFUT', fallbackClose: 100 }, deps({ rows })))
      .toMatchObject({ ltp: 122000, prevClose: null, chgPct: null });
  });

  it('a held row of another contract never lends its price', () => {
    const rows = [{ ...JAN, underlying_ltp: 122000 }];
    expect(buildUnderlyingQuote('GOLD', { contract: 'GOLD27APRFUT' }, deps({ rows })).ltp).toBeNull();
    expect(buildUnderlyingQuote('GOLD', {}, deps({ rows })).ltp).toBe(122000);
  });

  it('a front-month equity root keeps its exchange', () => {
    expect(buildUnderlyingQuote('NIFTY', {}, deps())).toMatchObject({ contract: 'NIFTY 50', exchange: 'NSE' });
  });
});

describe('derivatives page wiring', () => {
  it('grids, CSV, Legs anchor and payoff read underlyingQuote with one set of options', () => {
    expect(pageSrc).not.toMatch(/_undLive|payoffPrevClose = \$derived\(_payoffBasis|const _prevClose\b/);
    expect(pageSrc).toContain('underlyingQuote(root, root === selectedUnderlying ? { rows, ..._selQuoteOpts } : { rows })');
    expect(pageSrc).toContain('expiryIso: _selExpiryIso,');
    expect(pageSrc).toContain('void $instrumentsCacheVersion;');
  });
});
