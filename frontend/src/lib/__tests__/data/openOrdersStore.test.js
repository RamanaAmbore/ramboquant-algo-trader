/**
 * openOrdersStore — the ONE open-orders poller.
 *
 * Before this fix the layout polled /orders/events/recent?status=open twice per
 * tick at two limits (50 for the chase cadence, 200 for the derivatives qty
 * map). pollOpenOrders() now owns the single request at the widest limit and
 * returns the raw rows so the cadence consumer reads the same feed.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';

const fetchOrderEvents = vi.fn();
const fetchActiveChases = vi.fn();
vi.mock('$lib/api', () => ({
  fetchOrderEvents: (...a) => fetchOrderEvents(...a),
  fetchActiveChases: (...a) => fetchActiveChases(...a),
}));

const { pollOpenOrders, openOrderQtyBySymbol, OPEN_ORDERS_FEED_LIMIT } =
  await import('$lib/data/openOrdersStore.svelte.js');

// Shapes the API really serves: /orders/events/recent rows carry no symbol or
// quantity; /orders/chases/active rows carry both (#56 G16).
const ROWS = [
  { id: 1, order_id: 1, kind: 'chase_attempt', message: 'x', payload_json: null },
  { id: 2, order_id: 2, kind: 'chase_attempt', message: 'x', payload_json: null },
];
const ACTIVE = [
  { id: 1, symbol: 'NIFTY26JUNFUT', quantity: 75, filled_quantity: 0, status: 'OPEN' },
  { id: 2, symbol: 'NIFTY26JUNFUT', quantity: 50, filled_quantity: 25, status: 'OPEN' },
  { id: 3, symbol: 'GOLDM27JANFUT', quantity: 1, filled_quantity: null, status: 'OPEN' },
  { id: 4, symbol: 'ZERO', quantity: 5, filled_quantity: 5, status: 'OPEN' },
  { id: 5, symbol: 'DONE', quantity: 9, filled_quantity: 0, status: 'FILLED' },
];

/** Read the store's current value synchronously. */
function currentQty() {
  let v = {};
  const unsub = openOrderQtyBySymbol.subscribe((x) => { v = x; });
  unsub();
  return v;
}

describe('openOrdersStore.pollOpenOrders', () => {
  beforeEach(() => {
    fetchOrderEvents.mockReset();
    fetchActiveChases.mockReset();
    fetchActiveChases.mockResolvedValue(ACTIVE);
    openOrderQtyBySymbol.set({});
  });

  it('requests the open feed once at the widest limit', async () => {
    fetchOrderEvents.mockResolvedValue({ events: ROWS });
    await pollOpenOrders();
    expect(fetchOrderEvents).toHaveBeenCalledTimes(1);
    expect(fetchOrderEvents).toHaveBeenCalledWith(OPEN_ORDERS_FEED_LIMIT, 'open');
    expect(OPEN_ORDERS_FEED_LIMIT).toBe(200);
  });

  it('shares one in-flight request between concurrent callers', async () => {
    /** @type {(v: any) => void} */
    let release = () => {};
    fetchOrderEvents.mockImplementation(() => new Promise((r) => { release = r; }));
    const a = pollOpenOrders();
    const b = pollOpenOrders();
    expect(fetchOrderEvents).toHaveBeenCalledTimes(1);
    release({ events: ROWS });
    const [ra, rb] = await Promise.all([a, b]);
    expect(ra).toBe(rb);
    expect(ra).toHaveLength(ROWS.length);
  });

  it('returns the raw rows and publishes the per-symbol pending qty (qty>0 only)', async () => {
    fetchOrderEvents.mockResolvedValue({ events: ROWS });
    const rows = await pollOpenOrders();
    expect(rows).toEqual(ROWS);
    expect(currentQty()).toEqual({ NIFTY26JUNFUT: 100, GOLDM27JANFUT: 1 });
  });

  it('a failed active-rows read keeps the last qty map and still returns the feed', async () => {
    fetchOrderEvents.mockResolvedValue({ events: ROWS });
    await pollOpenOrders();
    fetchActiveChases.mockRejectedValueOnce(new Error('x'));
    expect(await pollOpenOrders()).toEqual(ROWS);
    expect(currentQty()).toEqual({ NIFTY26JUNFUT: 100, GOLDM27JANFUT: 1 });
  });

  it('accepts a bare array response', async () => {
    fetchOrderEvents.mockResolvedValue(ROWS);
    expect(await pollOpenOrders()).toEqual(ROWS);
  });

  it('on failure resolves null and keeps the last published qty map', async () => {
    fetchOrderEvents.mockResolvedValueOnce({ events: ROWS });
    await pollOpenOrders();
    fetchOrderEvents.mockRejectedValueOnce(new Error('network down'));
    expect(await pollOpenOrders()).toBeNull();
    expect(currentQty()).toEqual({ NIFTY26JUNFUT: 100, GOLDM27JANFUT: 1 });
  });

  it('allows a new request after the previous one settles', async () => {
    fetchOrderEvents.mockResolvedValue({ events: [] });
    await pollOpenOrders();
    await pollOpenOrders();
    expect(fetchOrderEvents).toHaveBeenCalledTimes(2);
  });
});
