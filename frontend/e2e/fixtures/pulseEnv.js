/**
 * Deterministic book + market mocks for /pulse and /dashboard NavStrip specs
 * (navstrip_expiry_profit, navstrip_p_slot_derivatives). The NavStrip P pill
 * is derived client-side from the positions book, so pinning the book and the
 * market-status poll makes every slot value a known constant at any hour.
 *
 * Usage:
 *   await mockPulseEnv(page);            // open market, default F&O + equity book
 *   await page.goto('/pulse');
 */
import { mockMarketStatus } from './marketStatus.js';
import { positionsBody, blockLiveTicks } from './derivMock.js';

/**
 * Fixed book. pnl == (last_price - average_price) * quantity and
 * day P&L == pnl - prev_settlement_pnl, so the fixture is self-consistent
 * and every NavStrip P-pill slot is a known constant.
 *   day   all-book = 3000 + 2000 - 1000 + 2000 = 6000   -> "6K"
 *   lifetime all-book = 9000 + 12000 - 2000 + 5000     -> "24K"
 *   F&O-only day = 4000 ("4K"), F&O-only lifetime = 19000 ("19K")
 * P pill slots 1 + 2 are the WHOLE positions book (no exchange filter), per
 * PositionStrip.svelte — equity RELIANCE is included on purpose.
 */
export const PULSE_BOOK = [
  {
    tradingsymbol: 'NIFTY26DEC25000CE', symbol: 'NIFTY26DEC25000CE', account: 'ZG0790',
    exchange: 'NFO', quantity: 75, average_price: 150, last_price: 270,
    pnl: 9000, realised: 0, unrealised: 9000, prev_settlement_pnl: 6000,
    overnight_quantity: 75, day_buy_quantity: 0, day_sell_quantity: 0,
    day_buy_value: 0, day_sell_value: 0, close_price: 240,
  },
  {
    tradingsymbol: 'NIFTY26DECFUT', symbol: 'NIFTY26DECFUT', account: 'ZG0790',
    exchange: 'NFO', quantity: 50, average_price: 25000, last_price: 25240,
    pnl: 12000, realised: 0, unrealised: 12000, prev_settlement_pnl: 10000,
    overnight_quantity: 50, day_buy_quantity: 0, day_sell_quantity: 0,
    day_buy_value: 0, day_sell_value: 0, close_price: 25200,
  },
  {
    tradingsymbol: 'CRUDEOIL26DEC8500PE', symbol: 'CRUDEOIL26DEC8500PE', account: 'ZG0790',
    exchange: 'MCX', quantity: 100, average_price: 120, last_price: 100,
    pnl: -2000, realised: 0, unrealised: -2000, prev_settlement_pnl: -1000,
    overnight_quantity: 100, day_buy_quantity: 0, day_sell_quantity: 0,
    day_buy_value: 0, day_sell_value: 0, close_price: 110,
  },
  {
    tradingsymbol: 'RELIANCE', symbol: 'RELIANCE', account: 'ZG0790',
    exchange: 'NSE', quantity: 10, average_price: 2800, last_price: 3300,
    pnl: 5000, realised: 0, unrealised: 5000, prev_settlement_pnl: 3000,
    overnight_quantity: 10, day_buy_quantity: 0, day_sell_quantity: 0,
    day_buy_value: 0, day_sell_value: 0, close_price: 3200,
  },
];

/** F&O-only subset (NFO/MCX/CDS/BFO) — used by the expiry-pill scope only. */
export const PULSE_FO_ROWS = PULSE_BOOK.filter((r) => ['NFO', 'MCX', 'CDS', 'BFO'].includes(r.exchange));

/** Whole-book P-pill slot expectations (formatted "NK" when 1000 <= |v| < 100000). */
export const PULSE_ALL_DAY_TOTAL = 6000;
export const PULSE_ALL_PNL_TOTAL = 24000;
export const PULSE_FO_DAY_TOTAL = 4000;
export const PULSE_FO_PNL_TOTAL = 19000;

/**
 * @param {import('@playwright/test').Page} page
 * @param {{ rows?: any[], marketOpen?: boolean, instruments?: any[], onFirmNav?: () => void, onBatch?: (keys: string[]) => void }} [opts]
 */
export async function mockPulseEnv(page, opts = {}) {
  const rows = opts.rows ?? PULSE_BOOK;
  const marketOpen = opts.marketOpen ?? true;
  const instruments = opts.instruments ?? [
    { s: 'NIFTY26DECFUT', e: 'NFO', t: 'FUT', ls: 75, ts: 0.05, u: 'NIFTY', x: '2026-12-30', k: 0 },
    { s: 'NIFTY26DEC25000CE', e: 'NFO', t: 'CE', ls: 75, ts: 0.05, u: 'NIFTY', x: '2026-12-30', k: 25000 },
    { s: 'CRUDEOIL26DECFUT', e: 'MCX', t: 'FUT', ls: 100, ts: 1, u: 'CRUDEOIL', x: '2026-12-18', k: 0 },
    { s: 'CRUDEOIL26DEC8500PE', e: 'MCX', t: 'PE', ls: 100, ts: 1, u: 'CRUDEOIL', x: '2026-12-18', k: 8500 },
  ];
  await mockMarketStatus(page, { nse_open: marketOpen, mcx_open: marketOpen });
  await blockLiveTicks(page);
  await page.route('**/api/simulator/status**', (route) => route.fulfill({
    status: 200, contentType: 'application/json', body: JSON.stringify({ active: false }),
  }));
  await page.route('**/api/positions**', (route) => route.fulfill({
    status: 200, contentType: 'application/json', body: JSON.stringify(positionsBody(rows)),
  }));
  await page.route('**/api/holdings**', (route) => route.fulfill({
    status: 200, contentType: 'application/json',
    body: JSON.stringify({ rows: [], summary: [], refreshed_at: new Date().toISOString(), source: 'snapshot', as_of: null }),
  }));
  await page.route('**/api/instruments**', (route) => route.fulfill({
    status: 200, contentType: 'application/json',
    body: JSON.stringify({ cycle_date: '2026-12-17', count: instruments.length, items: instruments }),
  }));
  // GET /api/watchlist returns an array of lists (watchlistMock.js); an object
  // here made MarketPulse's `(lists || []).filter(...)` throw and left grid cells blank.
  await page.route('**/api/watchlist**', (route) => route.fulfill({
    status: 200, contentType: 'application/json', body: JSON.stringify([]),
  }));
  await page.route('**/api/quote/batch', async (route) => {
    let keys = [];
    try { keys = JSON.parse(route.request().postData() || '{}').keys || []; } catch { /* ignore */ }
    opts.onBatch?.(keys);
    // Book symbols echo their own ltp/close (so the day P&L formula agrees
    // with the fixture's day_change_val); unknown keys get a spot quote.
    const items = keys.map((k) => {
      const [exchange, tradingsymbol] = String(k).split(':');
      const row = rows.find((r) => r.tradingsymbol === tradingsymbol);
      return row
        ? { exchange, tradingsymbol, ltp: row.last_price, close: row.close_price }
        : { exchange, tradingsymbol, ltp: 25100, close: 25050 };
    });
    route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ items }) });
  });
  await page.route('**/api/auth/firm-nav**', (route) => {
    opts.onFirmNav?.();
    route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ nav: 0 }) });
  });
}
