/**
 * Deterministic live-data envelope for the strict-path NavStrip / Pulse /
 * Derivatives / P&L specs (group C, 2026-12-22).
 *
 * Why this exists: behind the dead API proxy every live read 500s or refuses,
 * so NavStrip pills stay "—", the Pulse grids stay empty and the P&L Analysis
 * card never mounts. This module pins one self-consistent book that the
 * browser receives through page.route() and that the cross-check specs read
 * back through the same route (see apiGet below), so DOM and "API" always
 * agree on a known set of numbers.
 *
 * Two differences from fixtures/pulseEnv.js, both needed on 2026-12-22:
 *   1. Instrument expiries are computed relative to today. pulseEnv pins the
 *      MCX future to 2026-12-18, which is already past, so findNearestFuture()
 *      rejects it and the NavStrip falls back to the synthetic MCX:CRUDEOIL
 *      stub key. Expiries here are always in the future.
 *   2. Holdings and funds payloads are supplied (pulseEnv leaves holdings
 *      empty and has no funds route), so H and M pills and the Pulse Holdings
 *      bucket have rows to render.
 */
import { mockPulseEnv, PULSE_BOOK } from './pulseEnv.js';

/** Today's calendar date in IST (YYYY-MM-DD), the key instruments.js caches on. */
export function todayIst() {
  return new Intl.DateTimeFormat('en-CA', { timeZone: 'Asia/Kolkata' }).format(new Date());
}

/** ISO date `days` after today (local calendar), so expiries never go stale. */
export function isoDaysFromNow(days) {
  const d = new Date();
  d.setDate(d.getDate() + days);
  const pad = (n) => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
}

/** Book rows = pulseEnv's fixed book + day_change_val (pnl - prev_settlement_pnl). */
export const GROUPC_BOOK = PULSE_BOOK.map((r) => ({
  ...r,
  day_change: r.pnl - r.prev_settlement_pnl,
  day_change_val: r.pnl - r.prev_settlement_pnl,
}));

export const GROUPC_INSTRUMENTS = [
  { s: 'NIFTY26DECFUT', e: 'NFO', t: 'FUT', ls: 75, ts: 0.05, u: 'NIFTY', x: isoDaysFromNow(8), k: 0 },
  { s: 'NIFTY26DEC25000CE', e: 'NFO', t: 'CE', ls: 75, ts: 0.05, u: 'NIFTY', x: isoDaysFromNow(8), k: 25000 },
  { s: 'CRUDEOIL26DECFUT', e: 'MCX', t: 'FUT', ls: 100, ts: 1, u: 'CRUDEOIL', x: isoDaysFromNow(10), k: 0 },
  { s: 'CRUDEOIL26DEC8500PE', e: 'MCX', t: 'PE', ls: 100, ts: 1, u: 'CRUDEOIL', x: isoDaysFromNow(10), k: 8500 },
];

/**
 * Holdings book. RELIANCE is the cash-equity row the positions book also
 * carries; the rest are deterministic filler so the Holdings grid overflows
 * its bucket. CardHeader only shows the Fullscreen control when the grid
 * overflows (detectOverflow), so a one-row book would hide the control the
 * Pulse parity spec checks for.
 */
const HOLDING_SYMBOLS = [
  'RELIANCE', 'TCS', 'INFY', 'HDFCBANK', 'ICICIBANK', 'SBIN', 'ITC', 'LT',
  'AXISBANK', 'KOTAKBANK', 'BHARTIARTL', 'MARUTI', 'SUNPHARMA', 'WIPRO',
];
export const GROUPC_HOLDINGS_ROWS = HOLDING_SYMBOLS.map((sym, i) => {
  const qty = 10;
  const avg = i === 0 ? 2800 : 1000 + i * 100;
  const last = i === 0 ? 3300 : avg + 50 * ((i % 3) - 1) + 40;
  const prev = i === 0 ? 3200 : last - 10 * ((i % 4) - 1);
  const dayPer = ((last - prev) / prev) * 100;
  return {
    account: 'ZG0790', tradingsymbol: sym, exchange: 'NSE',
    quantity: qty, average_price: avg, last_price: last,
    inv_val: avg * qty, cur_val: last * qty,
    pnl: (last - avg) * qty, pnl_percentage: ((last - avg) / avg) * 100,
    day_change: last - prev, day_change_val: (last - prev) * qty,
    day_change_percentage: dayPer,
    prev_close: prev, close_price: prev, price_source: 'live',
    last_price_stale: false, account_stale: false,
  };
});

const _sum = (k) => GROUPC_HOLDINGS_ROWS.reduce((a, r) => a + r[k], 0);

export const GROUPC_HOLDINGS = {
  rows: GROUPC_HOLDINGS_ROWS,
  summary: [{
    account: 'ZG0790', inv_val: _sum('inv_val'), cur_val: _sum('cur_val'), pnl: _sum('pnl'),
    pnl_percentage: (_sum('pnl') / _sum('inv_val')) * 100,
    day_change_val: _sum('day_change_val'),
    day_change_percentage: (_sum('day_change_val') / _sum('inv_val')) * 100,
  }],
  refreshed_at: new Date().toISOString(), source: 'live', as_of: null,
  stale_accounts: [],
};

/** Funds payload: one account, FundsRow shape (backend/api/schemas.py). */
export const GROUPC_FUNDS = {
  rows: [{
    account: 'ZG0790', cash: 500000, avail_margin: 450000, used_margin: 50000,
    collateral: 0, live_cash: 420000, option_premium: 0,
    available_funds: 450000, available_cash: 420000, stale: false,
  }],
  refreshed_at: new Date().toISOString(), stale_accounts: [], source: 'live', stale: false,
};

/**
 * Mock the whole live envelope: pulseEnv (market status, ticks, positions,
 * instruments, quote batch, firm-nav, simulator, watchlist) with the future-
 * dated instruments above, then holdings and funds routes with real rows.
 * Routes registered later win, so the holdings/funds routes below override
 * pulseEnv's empty holdings route.
 *
 * @param {import('@playwright/test').Page} page
 * @param {Parameters<typeof mockPulseEnv>[1]} [opts]
 */
export async function mockGroupCBookEnv(page, opts = {}) {
  await mockPulseEnv(page, {
    rows: GROUPC_BOOK,
    instruments: GROUPC_INSTRUMENTS,
    ...opts,
  });
  // Instrument master for today's IST cycle. instruments.js only trusts its
  // IndexedDB copy when cycle_date equals today's IST date, so a fixed date
  // would make every reload refetch (and defeat the warm-cache pre-visit).
  await page.route('**/api/instruments**', (route) => route.fulfill({
    status: 200, contentType: 'application/json',
    body: JSON.stringify({ cycle_date: todayIst(), count: GROUPC_INSTRUMENTS.length, items: GROUPC_INSTRUMENTS }),
  }));
  await page.route('**/api/holdings**', (route) => route.fulfill({
    status: 200, contentType: 'application/json', body: JSON.stringify(GROUPC_HOLDINGS),
  }));
  await page.route('**/api/funds**', (route) => route.fulfill({
    status: 200, contentType: 'application/json', body: JSON.stringify(GROUPC_FUNDS),
  }));
}

/**
 * Read a mocked API payload through the BROWSER's fetch, so the request goes
 * through the same page.route() mocks the app uses. APIRequestContext
 * (`request.get`) bypasses page.route and would hit the dead proxy.
 *
 * @param {import('@playwright/test').Page} page
 * @param {string} path e.g. '/api/funds'
 */
export async function apiGet(page, path) {
  return page.evaluate(async (p) => {
    const r = await fetch(p);
    return { ok: r.ok, status: r.status, data: await r.json() };
  }, path);
}
