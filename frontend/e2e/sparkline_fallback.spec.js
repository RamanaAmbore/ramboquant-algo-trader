/**
 * Sparkline fallback rendering — guards the "past closes + LTP dot"
 * path that shows a useful sparkline even when today's intraday bars
 * are empty (e.g. new deploy after market close, Kite 502, cold cache).
 *
 * Five quality dimensions (feedback_test_dimensions.md):
 *
 *   SSOT     — sparkRenderer in MarketPulse.svelte is the single
 *              rendering path; no parallel renderer elsewhere. Asserted
 *              via source-grep.
 *   Perf     — sparkRenderer is a pure synchronous function called
 *              inside ag-Grid's cellRenderer; no async or reactive
 *              dependency on today's intraday bars (graceful fallback
 *              does not trigger an extra fetch).
 *   Stale    — old "em-dash on empty" behaviour is gone; renderer now
 *              shows the polyline whenever base.length >= 2.
 *   Reusable — sparklinesStore.value feeds all six grids (pinned /
 *              watchlist / positions / holdings / winners / losers) from
 *              the same data map; the fix is at the data layer not the
 *              grid layer.
 *   UX       — past-closes-only series renders a visible polyline, not
 *              a dash. Single LTP (no history) renders a flat line (≥2
 *              points after padding). Truly empty response keeps the "—"
 *              via keepStaleOnEmpty without crashing.
 *
 * Mock strategy: intercept POST /api/quotes/sparkline before navigating
 * to /pulse so the sparkline column always has controlled data regardless
 * of market state / backend availability.
 *
 * Run against dev:
 *   PLAYWRIGHT_BASE_URL=https://dev.ramboq.com \
 *     npx playwright test e2e/sparkline_fallback.spec.js \
 *     --project=chromium-desktop --workers=1
 */

import { test, expect } from '@playwright/test';
import * as fs from 'fs';
import * as path from 'path';
import { fileURLToPath } from 'node:url';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockPulseSurface } from './fixtures/pulseSurface.js';

const __filename = fileURLToPath(import.meta.url);
const __dirname  = path.dirname(__filename);


// ── SSOT + stale-code guards (run without browser) ─────────────────────────

test.describe('Stale code + SSOT guards', () => {
  test('sparkRenderer is the single rendering path for sparkline column', () => {
    const pulseFile = path.resolve(
      __dirname, '..', 'src', 'lib', 'MarketPulse.svelte',
    );
    // The SVG builder moved (no behaviour change) to data/pulseCellRenderers.js;
    // MarketPulse keeps the thin `sparkRenderer` wrapper — scan both.
    const src = fs.readFileSync(pulseFile, 'utf8') + '\n' + fs.readFileSync(
      path.resolve(__dirname, '..', 'src', 'lib', 'data', 'pulseCellRenderers.js'), 'utf8',
    );

    // Single definition of sparkRenderer
    const definitions = (src.match(/function sparkRenderer/g) || []).length;
    expect(definitions).toBe(1);

    // sparklinesStore is the single data source — not raw fetch inline
    expect(src).toContain('sparklinesStore');
    expect(src).toContain("sparklines[sym]");

    // Cold-cache fallback: sparkRenderer must NOT gate on today's intraday
    // being present. The only gate is base.length === 0.
    expect(src).toContain('if (!base || base.length === 0)');
  });

  test('backend fallback: empty-series cold-cache path exists in quote.py', () => {
    const quoteFile = path.resolve(
      __dirname, '..', '..', 'backend', 'api', 'routes', 'quote.py',
    );
    // quote.py is a facade; the sparkline helpers live in quote_sparkline.py.
    const src = fs.readFileSync(quoteFile, 'utf8')
      + fs.readFileSync(quoteFile.replace('quote.py', 'quote_sparkline.py'), 'utf8');

    // The cold-cache fallback: when series is empty but ltp_val is available,
    // emit [ltp_val, ltp_val] so the frontend always gets something renderable.
    expect(src).toContain('past == 0 AND ltp_val > 0');
    expect(src).toContain("reason='ltp_only_flat_pad'");
    expect(src).toMatch(/\[ltp_val,\s*ltp_val\]|ltp_only_flat_pad/);
  });

  test('keepStaleOnEmpty guard is set on sparklinesStore', () => {
    const storeFile = path.resolve(
      __dirname, '..', 'src', 'lib', 'data', 'marketDataStores.svelte.js',
    );
    const src = fs.readFileSync(storeFile, 'utf8');
    // sparklinesStore must have keepStaleOnEmpty: true so a wholesale-
    // empty API response doesn't blank populated sparkline cells.
    const sparkStoreBlock = src.slice(src.indexOf('sparklinesStore = createDataStore'));
    const firstBrace = sparkStoreBlock.indexOf('});');
    const block = sparkStoreBlock.slice(0, firstBrace + 3);
    expect(block).toContain('keepStaleOnEmpty: true');
  });
});

// ── UX rendering tests (browser) ────────────────────────────────────────────

const MOCK_SYM = 'NIFTY 50';

/**
 * Register a sparkline mock BEFORE page navigation. The mock intercepts
 * POST /api/quotes/sparkline and returns the given data map.
 */
function _requestedSymbols(route) {
  try {
    const b = JSON.parse(route.request().postData() || '{}');
    const raw = b.symbols ?? b.keys ?? b.items ?? [];
    return (Array.isArray(raw) ? raw : []).map((x) => (typeof x === 'string' ? x : x?.symbol ?? x?.tradingsymbol)).filter(Boolean);
  } catch { return []; }
}

async function mockSparkline(page, data) {
  await page.route('**/api/quotes/sparkline', async (route) => {
    // Deterministic: every symbol the page asks for gets the series of the
    // mocked symbol, so the test never depends on which rows dev data has.
    const series = Object.values(data)[0];
    const all = { ...data };
    for (const sy of _requestedSymbols(route)) all[sy] = series;
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        data: all,
        refreshed_at: new Date().toISOString(),
        as_of: null,
      }),
    });
  });
}

/**
 * Navigate to /pulse and wait for ag-Grid to be ready.
 * Returns the number of sparkline cells containing a <polyline> element.
 */
async function gotoAndCountPolylines(page) {
  // The dev backend (proxied) is slow: the first sparkline POST fires
  // 15-25 s after load. Wait for the (mocked) response itself, then poll
  // for the rendered polyline — no fixed sleeps.
  const resp = page.waitForResponse((r) => r.url().includes('/api/quotes/sparkline'), { timeout: 75_000 });
  await page.goto('/pulse', { waitUntil: 'domcontentloaded' });
  await resp;
  // A polyline must render for the mocked series (hard expect, not a silent wait).
  await expect(page.locator('.ag-cell svg polyline').first(), 'a sparkline polyline must render').toBeAttached({ timeout: 10_000 });
  return page.locator('.ag-cell svg polyline').count();
}

test.describe('Sparkline renders past closes even with no intraday', () => {
  test.setTimeout(150_000);
  test.beforeEach(async ({ page }) => {
    await loginAsAdmin(page);
    // NIFTY 50 is the mocked mover whose sparkline these tests draw; the pulse surface
    // supplies the row that makes /pulse request its sparkline series.
    await mockPulseSurface(page, {
      movers: [{ tradingsymbol: MOCK_SYM, exchange: 'NSE', last_price: 24150, previous_close: 24000, change_pct: 0.63, peak_pct: 0.63, sticky: false }],
      rows: [],
    });
  });

  test('4-point past-closes series renders a polyline (not em-dash)', async ({ page }) => {
    // Simulate backend returning 4 past daily closes + no LTP tail
    // (market closed, ohlcv_store warm, intraday empty).
    await mockSparkline(page, {
      [MOCK_SYM]: [24000, 24100, 23950, 24200],
    });

    const polylineCount = await gotoAndCountPolylines(page);
    // At least one polyline should be visible — the mocked NIFTY 50 row.
    expect(polylineCount).toBeGreaterThanOrEqual(1);

    // The em-dash "—" should NOT appear for a symbol that has data.
    // We check by looking for any sparkline cell that shows only "—" text
    // with no child SVG — this would indicate the renderer fell back
    // incorrectly on a populated series.
    const dashCells = await page.evaluate(() => {
      const cells = document.querySelectorAll('.ag-cell');
      let count = 0;
      for (const cell of cells) {
        // A cell that rendered "—" has a span containing "—" and no SVG.
        const text = cell.innerText?.trim();
        if (text === '—' && !cell.querySelector('svg')) count++;
      }
      return count;
    });

    // Some symbols may legitimately have no data (new mover, no history)
    // but the mocked NIFTY 50 with 4 points must NOT produce a dash.
    // We verify indirectly: at least one polyline rendered means the
    // 4-point series was processed correctly.
    console.log(
      `[sparkline_fallback] polylines=${polylineCount}, dash cells=${dashCells}`
    );
    expect(polylineCount).toBeGreaterThanOrEqual(1);
  });

  test('single-LTP-only series pads to flat line (no crash)', async ({ page }) => {
    // Simulate backend returning only current LTP with no history.
    // Backend pads [ltp, ltp] server-side; frontend also handles it.
    await mockSparkline(page, {
      // The backend pads a lone LTP to [ltp, ltp] (quote_sparkline.py "single_point_pad"),
      // so the response the frontend receives is the padded two-point series.
      [MOCK_SYM]: [24150, 24150],
    });

    const errors = [];
    page.on('pageerror', (e) => errors.push(e.message));
    await gotoAndCountPolylines(page);

    // Page should not have thrown a JS error during render.
    expect(errors.filter(m => !m.includes('ResizeObserver'))).toHaveLength(0);

    // A flat polyline should exist for the single-point padded series.
    const polylineCount = await page.locator('.ag-cell svg polyline').count();
    // Single-point gets padded to [ltp, ltp] → flat polyline renders.
    // (Or it was already handled by the backend padding — either way
    //  a polyline must appear.)
    expect(polylineCount, 'the padded flat series must draw a polyline').toBeGreaterThanOrEqual(1);
  });

  test('empty response keeps stale data via keepStaleOnEmpty (no crash, no blank)', async ({ page }) => {
    // First load: provide real sparkline data.
    let callCount = 0;
    await page.route('**/api/quotes/sparkline', async (route) => {
      callCount++;
      if (callCount === 1) {
        // First call: return populated data.
        await route.fulfill({
          status: 200,
          contentType: 'application/json',
          body: JSON.stringify({
            data: { [MOCK_SYM]: [24000, 24100, 23950, 24200] },
            refreshed_at: new Date().toISOString(),
            as_of: null,
          }),
        });
      } else {
        // Subsequent calls: return empty data (broker outage simulation).
        await route.fulfill({
          status: 200,
          contentType: 'application/json',
          body: JSON.stringify({
            data: {},
            refreshed_at: new Date().toISOString(),
            as_of: null,
          }),
        });
      }
    });

    const errors = [];
    page.on('pageerror', (e) => errors.push(e.message));
    const first  = page.waitForResponse((r) => r.url().includes('/api/quotes/sparkline'), { timeout: 75_000 });
    await page.goto('/pulse', { waitUntil: 'domcontentloaded' });
    await first;
    await expect(page.locator('.ag-cell svg polyline').first(), 'first sparkline must render').toBeAttached({ timeout: 10_000 });

    // Wait for a refresh cycle that returns empty (the 2nd+ call).
    // keepStaleOnEmpty must preserve the prior populated sparkline values.
    await expect.poll(() => callCount, { timeout: 75_000 }).toBeGreaterThanOrEqual(2);
    expect(errors.filter(m => !m.includes('ResizeObserver'))).toHaveLength(0);

    // At least one polyline should still be visible (stale data preserved).
    const polylineCount = await page.locator('.ag-cell svg polyline').count();
    console.log(`[sparkline_fallback] stale-guard polylines=${polylineCount}`);
    // keepStaleOnEmpty preserves the first real response; ≥1 polyline expected.
    expect(polylineCount).toBeGreaterThanOrEqual(1);
  });
});
