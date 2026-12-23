/**
 * draftPricing.test.js - issue #24 items 3 and 4: a draft is priced from the
 * live LTP while the market is open and from the LAST LTP while it is closed,
 * never from depth, never fabricated as 0.
 */
import { describe, it, expect } from 'vitest';
import { resolveDraftPrice, draftPriceNote } from '../../data/draftPricing.js';

const NOW = 1_800_000_000_000;

describe('resolveDraftPrice', () => {
  it('market open + fresh tick -> live LTP', () => {
    const r = resolveDraftPrice({ snap: { ltp: 101.5, ltp_ts: NOW - 1000 }, marketOpen: true, now: NOW });
    expect(r).toEqual({ price: 101.5, source: 'live' });
  });

  it('market closed + a fresh-looking tick is still labelled LAST (never "live")', () => {
    const r = resolveDraftPrice({ snap: { ltp: 99, ltp_ts: NOW - 1000 }, marketOpen: false, now: NOW });
    expect(r).toEqual({ price: 99, source: 'last' });
  });

  it('market open: a never-ticked store value (ltp_ts 0) is not trusted over the quote ltp', () => {
    const r = resolveDraftPrice({ snap: { ltp: 50, ltp_ts: 0 }, quoteLtp: 120, marketOpen: true, now: NOW });
    expect(r).toEqual({ price: 120, source: 'live' });
  });

  it('market open: stale tick + no quote falls to the limit, never to the cold store value', () => {
    const r = resolveDraftPrice({ snap: { ltp: 50, ltp_ts: NOW - 3_600_000 }, limit: 77, marketOpen: true, now: NOW });
    expect(r).toEqual({ price: 77, source: 'limit' });
  });

  it('market closed: the ticket quote ltp is the last LTP', () => {
    const r = resolveDraftPrice({ snap: null, quoteLtp: 25100, marketOpen: false, now: NOW });
    expect(r).toEqual({ price: 25100, source: 'last' });
  });

  it('market closed: a cold-hydrated / REST store ltp (ltp_ts 0) IS the last LTP', () => {
    const r = resolveDraftPrice({ snap: { ltp: 88.25, ltp_ts: 0 }, marketOpen: false, now: NOW });
    expect(r).toEqual({ price: 88.25, source: 'last' });
  });

  it('market closed: the quote ltp outranks a never-ticked store value', () => {
    const r = resolveDraftPrice({ snap: { ltp: 10, ltp_ts: 0 }, quoteLtp: 11, marketOpen: false, now: NOW });
    expect(r.price).toBe(11);
  });

  it('no LTP anywhere: uses the caller limit, labelled as a limit', () => {
    expect(resolveDraftPrice({ snap: null, limit: '42.5', marketOpen: false, now: NOW }))
      .toEqual({ price: 42.5, source: 'limit' });
  });

  it('nothing usable: null price, never 0 (an empty price field is not a ₹0 cost basis)', () => {
    expect(resolveDraftPrice({ snap: null, limit: '', marketOpen: false, now: NOW }))
      .toEqual({ price: null, source: 'none' });
    expect(resolveDraftPrice({ snap: { ltp: 0, ltp_ts: 0 }, quoteLtp: 0, limit: 0, marketOpen: true, now: NOW }).price)
      .toBeNull();
  });
});

describe('draftPriceNote', () => {
  it('labels honestly by source', () => {
    expect(draftPriceNote({ price: 123.4, source: 'live' })).toBe(' @ live LTP 123.40');
    expect(draftPriceNote({ price: 120, source: 'last' })).toBe(' @ last LTP 120');
    expect(draftPriceNote({ price: 5, source: 'limit' })).toBe(' @ 5');
    expect(draftPriceNote({ price: null, source: 'none' })).toBe('');
  });
});
