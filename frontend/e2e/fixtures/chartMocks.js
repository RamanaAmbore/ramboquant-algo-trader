/**
 * Shared, deterministic chart-page API mocks for /charts specs.
 *
 * The chart workspace reads /api/options/historical for OHLCV bars and
 * /api/quotes/stream + ws feeds for live ticks. Live dev data is not a
 * stable fixture (market hours, broker session, expiry), so specs that
 * assert rendered chart output mock those feeds here instead.
 *
 * Usage (inside a test, before page.goto):
 *   await mockChartApis(page);                 // ~1y of daily bars
 *   await mockChartApis(page, { days: 30 });   // shorter series
 */

import { mockMarketStatus } from './marketStatus.js';
import { mockWatchlistApi } from './watchlistMock.js';

/**
 * Synthetic daily OHLCV bars ending yesterday, oldest first. Weekdays only,
 * so a 1Y request yields >150 bars like a real trading year.
 * @param {number} [calendarDays=400]
 * @returns {Array<{ts: string, open: number, high: number, low: number, close: number, volume: number}>}
 */
export function syntheticBars(calendarDays = 400) {
  const bars = [];
  const today = new Date();
  let px = 100;
  for (let i = calendarDays; i >= 1; i--) {
    const d = new Date(today.getTime() - i * 86400000);
    const dow = d.getUTCDay();
    if (dow === 0 || dow === 6) continue;
    // Deterministic wave so indicators (RSI/MACD/Bollinger) have crossings.
    px = 100 + 8 * Math.sin(bars.length / 9) + bars.length * 0.02;
    bars.push({
      ts: d.toISOString().slice(0, 10),
      open: +(px - 0.6).toFixed(2),
      high: +(px + 1.4).toFixed(2),
      low: +(px - 1.5).toFixed(2),
      close: +px.toFixed(2),
      volume: 100_000 + (bars.length % 17) * 1_000,
    });
  }
  return bars;
}

/**
 * Route every live-data feed the chart page touches to a stable fixture.
 * @param {import('@playwright/test').Page} page
 * @param {{ days?: number, bars?: Array<object> }} [opts]
 */
export async function mockChartApis(page, opts = {}) {
  const bars = opts.bars ?? syntheticBars(opts.days ?? 400);
  const json = (body) => ({ status: 200, contentType: 'application/json', body: JSON.stringify(body) });
  await page.route('**/api/quotes/stream', (route) => route.abort());
  await page.routeWebSocket('**/ws/performance', (ws) => ws.close());
  await page.routeWebSocket('**/ws/algo', (ws) => ws.close());
  await page.route('**/api/options/historical**', (route) => {
    const url = new URL(route.request().url());
    const days = Number(url.searchParams.get('days') || 365);
    const cut = bars.slice(Math.max(0, bars.length - days));
    return route.fulfill(json({
      symbol: url.searchParams.get('symbol'), instrument_token: 1234,
      interval: url.searchParams.get('interval') || 'day', bars: cut, partial: false,
    }));
  });
  await page.route('**/api/charts/price-history**', (route) => route.fulfill(json({ ticks: [] })));
}

/**
 * Pin the app-shell feeds whose responses decide follow-up requests on a
 * cold load (market hours, watchlists, simulator state). Without this the
 * cold-load request count depends on live broker/watchlist data.
 * @param {import('@playwright/test').Page} page
 */
export async function mockChartShell(page) {
  await mockMarketStatus(page, { nse_open: true, mcx_open: true });
  await page.route('**/api/simulator/status**', (route) => route.fulfill({
    status: 200, contentType: 'application/json', body: JSON.stringify({ active: false }),
  }));
  await mockWatchlistApi(page);
}
