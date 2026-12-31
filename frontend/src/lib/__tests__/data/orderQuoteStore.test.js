import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';

vi.mock('$lib/api', () => ({ fetchQuote: vi.fn() }));
import { fetchQuote } from '$lib/api';
import { subscribeQuote, refreshQuote, publishChainTop, withNewestTop, resetQuoteStore, DEPTH_POLL_MS } from '$lib/data/orderQuoteStore.svelte.js';
import { withOrderPriority } from '$lib/order/orderPriority.js';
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

  it('a chain cell takes a newer top of book, never a last-price stand-in', async () => {
    const cell = { sym: 'X', bid: 90, ask: 91, depthAvail: true };
    subscribeQuote('NFO', 'X', vi.fn());
    await vi.advanceTimersByTimeAsync(0);
    expect(withNewestTop('NFO', cell, Date.now() - 1000)).toMatchObject({ bid: 99, ask: 101 });
    publishChainTop('NFO', { sym: 'Y', bid: 5, ask: 5, depthAvail: false }, Date.now());
    expect(withNewestTop('NFO', { sym: 'Y', bid: 4, ask: 6 }, 0)).toMatchObject({ bid: 4, ask: 6 });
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

  it('marks a figure priced at an earlier quote', () => {
    const view = marginView({ required: 5000, available: 90000, pricedAt: 100 });
    expect(view.parts[0].val.endsWith('*')).toBe(true);
    expect(view.title).toContain('priced at');
    expect(marginView({ required: 5000, available: 90000 }).parts[0].val.endsWith('*')).toBe(false);
  });
});
