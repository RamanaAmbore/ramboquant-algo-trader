import { FUTURE_EXPIRY } from './futureExpiry.js';
/**
 * Deterministic API mocks for /admin/derivatives specs that previously
 * depended on live dev data (positions present, market open, instruments
 * cache warm). Mirrors the shapes used by derivatives_payoff_dte_slider.spec.js.
 *
 * Usage:
 *   await blockLiveTicks(page);
 *   await mockDerivativesApi(page, { rows: [optionRow({...})], strategy: {...} });
 *   await page.goto('/admin/derivatives?u=NIFTY');
 */

export const DEFAULT_SYM = 'NIFTY26DEC25000CE';
export const DEFAULT_ACCOUNT = 'ZG0790';

export function positionsBody(rows) {
  return { rows, summary: [], refreshed_at: new Date().toISOString(), source: 'snapshot', as_of: null };
}

export function optionRow({ symbol = DEFAULT_SYM, account = DEFAULT_ACCOUNT, qty = 1, avgCost = 150, ltp = 170, exchange = 'NFO', extra = {} } = {}) {
  return {
    tradingsymbol: symbol, symbol, account, exchange,
    quantity: qty, average_price: avgCost, last_price: ltp,
    pnl: (ltp - avgCost) * qty, realised: 0, unrealised: (ltp - avgCost) * qty,
    overnight_quantity: qty, day_buy_quantity: 0, day_sell_quantity: 0,
    day_buy_value: 0, day_sell_value: 0,
    ...extra,
  };
}

export async function blockLiveTicks(page) {
  await page.route('**/api/quotes/stream', (route) => route.abort());
  await page.routeWebSocket('**/ws/performance', (ws) => ws.close());
  await page.routeWebSocket('**/ws/algo', (ws) => ws.close());
}

export function defaultStrategy(sym = DEFAULT_SYM, spot = 25000) {
  const pts = [spot * 0.8, spot, spot * 1.2];
  return {
    underlying: 'NIFTY', spot, spot_prev_close: spot,
    spot_anchor_contract: 'NIFTY_TEST_SPOT_ANCHOR', spot_source: 'futures',
    legs: [{ symbol: sym, qty: 1, strike: 25000, opt_type: 'CE',
      greeks: { delta: 0.5, gamma: 0.01, theta: -0.3, vega: 0.2, rho: 0.01 } }],
    payoff: pts.map((s) => ({ spot: s, today_value: 400, expiry_value: 100 })),
    risk: { breakevens: [] }, breakevens: [],
    pnl_at_spot: 400, exp_pnl_at_spot: 100,
    days_to_expiry: 4.8, iv: 0.2,
    aggregate_greeks: { delta: 1.0, gamma: 0.02, theta: -0.3, vega: 0.2, rho: 0.01 },
  };
}

/**
 * @param {import('@playwright/test').Page} page
 * @param {{rows?: any[], items?: any[], strategy?: any, onPositions?: (url:string)=>void}} [opts]
 */
export async function mockDerivativesApi(page, opts = {}) {
  const rows = opts.rows ?? [optionRow()];
  const items = opts.items ?? [
    { s: DEFAULT_SYM, e: 'NFO', t: 'CE', ls: 25, ts: 0.05, u: 'NIFTY', x: FUTURE_EXPIRY, k: 25000 },
  ];
  const strategy = opts.strategy ?? defaultStrategy();
  // The page reads the REAL /api/simulator/status; a sim run started on the
  // shared dev backend by anyone flips the whole page into SIM mode (sim
  // positions replace the mocked book). Pin it to "no sim running".
  await page.route('**/api/simulator/status**', (route) => {
    route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ active: false }) });
  });
  await page.route('**/api/positions**', (route) => {
    opts.onPositions?.(route.request().url());
    route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(positionsBody(rows)) });
  });
  await page.route('**/api/instruments**', (route) => {
    route.fulfill({ status: 200, contentType: 'application/json',
      body: JSON.stringify({ cycle_date: '2026-10-23', count: items.length, items }) });
  });
  await page.route('**/api/holdings**', (route) => {
    route.fulfill({ status: 200, contentType: 'application/json',
      body: JSON.stringify({ rows: [], summary: [], refreshed_at: new Date().toISOString(), source: 'snapshot', as_of: null }) });
  });
  await page.route('**/api/watchlist**', (route) => {
    route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ watchlists: [], symbols: [] }) });
  });
  await page.route('**/api/options/strategy-analytics**', (route) => {
    route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(strategy) });
  });
}
