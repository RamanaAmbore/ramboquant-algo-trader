import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';

vi.mock('$lib/api', () => ({ fetchQuote: vi.fn() }));
import { fetchQuote } from '$lib/api';
import { subscribeQuote, refreshQuote, publishChainTop, withNewestTop, resetQuoteStore, DEPTH_POLL_MS } from '$lib/data/orderQuoteStore.svelte.js';
import { withOrderPriority, ordersIdle } from '$lib/order/orderPriority.js';
import { createPreviewRetry, RETRY_FIRST_MS, RETRY_MAX_MS } from '$lib/order/previewRetry.js';
import { createPriceBasis, MIN_GAP_MS } from '$lib/order/marginBasis.js';
import { marginView } from '$lib/order/orderMargin.js';

const Q = { ltp: 100, depth_buy: [{ price: 99 }], depth_sell: [{ price: 101 }] };

beforeEach(() => { vi.useFakeTimers(); vi.mocked(fetchQuote).mockReset().mockResolvedValue(Q); });
afterEach(() => { resetQuoteStore(); vi.useRealTimers(); });

describe('orderQuoteStore', () => {
  it('two tickets on one contract share one poller and stop with the last one', async () => {
    const a = vi.fn(); const b = vi.fn();
    const offA = subscribeQuote('NFO', 'X', a);
    const offB = subscribeQuote('nfo', 'x', b);
    await vi.advanceTimersByTimeAsync(0);
    expect(fetchQuote).toHaveBeenCalledTimes(1);
    expect(a).toHaveBeenCalledWith({ result: Q });
    expect(b).toHaveBeenCalledWith({ result: Q });
    offA(); offB();
    await vi.advanceTimersByTimeAsync(DEPTH_POLL_MS * 3);
    expect(fetchQuote).toHaveBeenCalledTimes(1);
  });

  it('a slow quote is awaited, never overlapped', async () => {
    let done = /** @type {(v: any) => void} */ (() => {});
    vi.mocked(fetchQuote).mockImplementation(() => new Promise((r) => { done = r; }));
    const fn = vi.fn();
    subscribeQuote('NFO', 'X', fn);
    await vi.advanceTimersByTimeAsync(DEPTH_POLL_MS * 4);
    refreshQuote('NFO', 'X');
    expect(fetchQuote).toHaveBeenCalledTimes(1);
    done(Q);
    await vi.advanceTimersByTimeAsync(0);
    expect(fn).toHaveBeenCalledWith({ result: Q });
  });

  it('does not poll while an order request is in flight', async () => {
    subscribeQuote('NFO', 'X', vi.fn());
    await vi.advanceTimersByTimeAsync(0);
    let place = /** @type {(v?: any) => void} */ (() => {});
    const order = withOrderPriority(() => new Promise((r) => { place = r; }));
    await vi.advanceTimersByTimeAsync(DEPTH_POLL_MS * 3);
    expect(fetchQuote).toHaveBeenCalledTimes(1);
    place(); await order;
    await vi.advanceTimersByTimeAsync(DEPTH_POLL_MS);
    expect(vi.mocked(fetchQuote).mock.calls.length).toBeGreaterThan(1);
  });

  it('a throwing listener does not stop the poller', async () => {
    subscribeQuote('NFO', 'X', () => { throw new Error('boom'); });
    const warn = vi.spyOn(console, 'warn').mockImplementation(() => {});
    await vi.advanceTimersByTimeAsync(DEPTH_POLL_MS * 2);
    warn.mockRestore();
    expect(vi.mocked(fetchQuote).mock.calls.length).toBeGreaterThan(1);
  });

  it('a chain cell takes a newer top of book, never a last-price stand-in', async () => {
    const cell = { sym: 'X', exchange: 'NFO', bid: 90, ask: 91, depthAvail: true };
    subscribeQuote('NFO', 'X', vi.fn());
    await vi.advanceTimersByTimeAsync(0);
    expect(withNewestTop(cell, Date.now() - 1000)).toMatchObject({ bid: 99, ask: 101 });
    publishChainTop({ sym: 'Y', exchange: 'NFO', bid: 5, ask: 5, depthAvail: false }, Date.now());
    publishChainTop({ sym: 'Y', exchange: 'NFO', bid: 0, ask: 5, depthAvail: true }, Date.now());
    expect(withNewestTop({ sym: 'Y', exchange: 'NFO', bid: 4, ask: 6 }, 0)).toMatchObject({ bid: 4, ask: 6 });
  });
});

describe('margin price basis', () => {
  it('ignores drift, re-prices a material move after the gap, and a new order at once', () => {
    const seen = [];
    const basis = createPriceBasis((p) => seen.push(p));
    basis.offer(100, 'a');
    for (const p of [100.1, 100.4, 99.8]) basis.offer(p, 'a');
    expect(seen).toEqual([100]);
    basis.offer(103, 'a');
    basis.offer(104, 'a');
    expect(seen).toEqual([100]);
    vi.advanceTimersByTime(MIN_GAP_MS);
    expect(seen).toEqual([100, 104]);
    basis.offer(104.1, 'b');
    expect(seen).toEqual([100, 104, 104.1]);
  });

  it('takes a new contract\'s first price at once, even after offering the old one', () => {
    const seen = [];
    const basis = createPriceBasis((p) => seen.push(p));
    basis.offer(100, 'a');
    // Contract switch: old price under the new key, then cleared, then quoted.
    basis.offer(100, 'b');
    basis.offer(0, 'b');
    basis.offer(2500, 'b');
    expect(seen.at(-1)).toBe(2500);
  });

  it('marks a figure priced at an earlier quote', () => {
    const view = marginView({ required: 5000, available: 90000, pricedAt: 100 });
    expect(view.parts[0].val.endsWith('*')).toBe(true);
    expect(view.title).toContain('priced at');
    expect(marginView({ required: 5000, available: 90000 }).parts[0].val.endsWith('*')).toBe(false);
  });
});

describe('preview retry', () => {
  afterEach(() => { vi.unstubAllGlobals(); });

  it('backs off to the cap and resets on a good answer', () => {
    const retry = vi.fn();
    const r = createPreviewRetry(retry);
    for (const ms of [RETRY_FIRST_MS, 2 * RETRY_FIRST_MS, 4 * RETRY_FIRST_MS, RETRY_MAX_MS, RETRY_MAX_MS]) {
      retry.mockClear();
      r.settled({ error: 'x' });
      vi.advanceTimersByTime(ms - 1);
      expect(retry).not.toHaveBeenCalled();
      vi.advanceTimersByTime(1);
      expect(retry).toHaveBeenCalledTimes(1);
    }
    r.settled({ ok: true });
    retry.mockClear();
    vi.advanceTimersByTime(RETRY_MAX_MS);
    expect(retry).not.toHaveBeenCalled();
  });

  it('waits while the tab is hidden', () => {
    let onVis = () => {};
    const doc = { hidden: true, addEventListener: (/** @type {string} */ _e, /** @type {any} */ f) => { onVis = f; }, removeEventListener: () => {} };
    vi.stubGlobal('document', doc);
    const retry = vi.fn();
    createPreviewRetry(retry).settled({ blocked: ['x'] });
    vi.advanceTimersByTime(RETRY_MAX_MS * 3);
    expect(retry).not.toHaveBeenCalled();
    doc.hidden = false;
    onVis();
    expect(retry).toHaveBeenCalledTimes(1);
  });
});

describe('ordersIdle', () => {
  it('resolves only after the placement settles', async () => {
    let place = /** @type {(v?: any) => void} */ (() => {});
    const order = withOrderPriority(() => new Promise((r) => { place = r; }));
    const idle = vi.fn();
    const waiting = ordersIdle().then(idle);
    await vi.advanceTimersByTimeAsync(0);
    expect(idle).not.toHaveBeenCalled();
    place(); await order; await waiting;
    expect(idle).toHaveBeenCalled();
  });
});
