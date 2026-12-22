/**
 * Full mocked /pulse surface for specs that open MarketPulse and assert on
 * its grids. Bundles every endpoint the page reads so nothing reaches the
 * dead API proxy used by the gate:
 *   - book, market status, live ticks          (pulseEnv.js)
 *   - instrument master for symbol search      (instrumentMaster.js)
 *   - watchlists (Pinned + extra lists)        (watchlistMock.js)
 *   - top-% movers                             (this file)
 *   - sparklines, one deterministic series per requested symbol (this file)
 *
 * Usage (after loginAsAdmin):
 *   const pulse = await mockPulseSurface(page, { movers: [...] });
 *   await page.goto('/pulse', { waitUntil: 'domcontentloaded' });
 */
import { mockPulseEnv } from './pulseEnv.js';
import { mockInstrumentMaster } from './instrumentMaster.js';
import { mockWatchlistApi } from './watchlistMock.js';

/** A rising 5-point series around `last`, deterministic per symbol. */
export function sparkSeries(last = 100) {
  return [0.97, 0.985, 0.99, 1, 1.01].map((f) => Math.round(last * f * 100) / 100);
}

/** Default movers payload: one loser and one winner so both tabs render a row. */
export const DEFAULT_MOVERS = [
  { tradingsymbol: 'INFY', exchange: 'NSE', last_price: 1000, previous_close: 1100, change_pct: -9.09, peak_pct: -9.1, sticky: false },
  { tradingsymbol: 'RELIANCE', exchange: 'NSE', last_price: 3300, previous_close: 3000, change_pct: 10, peak_pct: 10.1, sticky: false },
];

/**
 * @param {import('@playwright/test').Page} page
 * @param {{ movers?: any[], marketOpen?: boolean, rows?: any[], lists?: any[] }} [opts]
 * @returns {Promise<{ items: (id: number) => string[] }>} the watchlist store (see watchlistMock.js)
 */
export async function mockPulseSurface(page, opts = {}) {
  await mockPulseEnv(page, { rows: opts.rows, marketOpen: opts.marketOpen });
  await mockInstrumentMaster(page);
  const movers = opts.movers ?? DEFAULT_MOVERS;
  await page.route('**/api/quotes/sparkline', async (route) => {
    let symbols = [];
    try {
      const b = JSON.parse(route.request().postData() || '{}');
      symbols = (b.symbols ?? b.keys ?? []).map((x) => (typeof x === 'string' ? x : x?.symbol ?? x?.tradingsymbol)).filter(Boolean);
    } catch { /* malformed body: answer with no series */ }
    const data = Object.fromEntries(symbols.map((s) => [s, sparkSeries(100)]));
    await route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify({ data, refreshed_at: new Date().toISOString(), as_of: null }),
    });
  });
  // Registered AFTER mockWatchlistApi: its generic /api/watchlist route answers
  // GET /watchlist/movers with an empty list, and Playwright gives the later route
  // priority. Registering the movers route last makes the supplied movers win.
  const wl = await mockWatchlistApi(page, { lists: opts.lists });
  await page.route('**/api/watchlist/movers', (route) => route.fulfill({
    status: 200, contentType: 'application/json',
    body: JSON.stringify({
      movers,
      threshold_pct: 1.5,
      session_date: new Date().toISOString().slice(0, 10),
      captured_at: null,
    }),
  }));
  return wl;
}
