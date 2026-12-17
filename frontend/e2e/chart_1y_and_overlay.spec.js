/**
 * chart_1y_and_overlay.spec.js
 *
 * Two operator-visible behaviours on /charts:
 *  1. 1Y range requests /api/options/historical for NIFTY 50 on NSE spot
 *     and receives >150 bars.
 *  2. Cold-load shows .cw-fetch-overlay while the historical fetch is in
 *     flight; a warm re-visit (module-level bar cache, <60s) does not.
 *
 * All API feeds are mocked (fixtures/chartMocks.js) so the spec does not
 * depend on live dev market data. The historical route is re-registered
 * per test where the test needs to hold the response open.
 *
 * Run:
 *   cd frontend && PLAYWRIGHT_BASE_URL=http://localhost:5174 \
 *   npx playwright test e2e/chart_1y_and_overlay.spec.js --project=chromium-desktop
 */
import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockChartApis, mockChartShell, syntheticBars } from './fixtures/chartMocks.js';

const BASE = process.env.PLAYWRIGHT_BASE_URL || 'http://localhost:5174';

// NIFTY 50 is the canonical index — always listed, always returns bars.
const CHART_URL = `${BASE}/charts?symbol=${encodeURIComponent('NIFTY 50')}&mode=live`;

// Helper: wait for .cw-range-group (the 1D/1W/1M/3M/6M/1Y strip).
async function waitForRangeGroup(page) {
  await expect(page.locator('.cw-range-group')).toBeVisible({ timeout: 25_000 });
}

test.describe('/charts — 1Y range + fetch overlay', () => {
  test.beforeEach(async ({ page }) => {
    await mockChartApis(page, { days: 400 });
    await mockChartShell(page);
    await loginAsAdmin(page);
  });

  test('1Y range button triggers /api/options/historical with >150 bars', async ({ page }) => {
    test.setTimeout(60_000);
    await page.goto(CHART_URL, { waitUntil: 'domcontentloaded' });
    await waitForRangeGroup(page);

    // Register the waitForResponse BEFORE clicking so we capture the request.
    const histPromise = page.waitForResponse(
      (r) => r.url().includes('/api/options/historical') && /days=(3[65]\d|\d{3,})/.test(r.url()),
      { timeout: 30_000 },
    );

    const btn1Y = page.locator('.cw-range-group').locator('.cw-range-btn', { hasText: '1Y' });
    await expect(btn1Y).toBeVisible({ timeout: 10_000 });
    await btn1Y.click();

    const histResp = await histPromise;
    expect(histResp.status(), 'historical endpoint returned non-200').toBe(200);

    // The resolver keeps NIFTY 50 on NSE spot (not the front-month future,
    // which has only ~30 days of history).
    const url = histResp.url();
    expect(
      url,
      `Resolver should keep 'NIFTY 50' as the symbol (NSE spot path), got URL: ${url}`,
    ).toMatch(/symbol=NIFTY(?:%20|\+)50/i);
    expect(
      url,
      `Resolver should route NIFTY 50 to exchange=NSE for historical, got URL: ${url}`,
    ).toMatch(/exchange=NSE/i);

    const body = await histResp.json();
    const bars = Array.isArray(body?.bars) ? body.bars : [];
    expect(
      bars.length,
      `Expected >150 bars for 1Y range, got ${bars.length}. ` +
      `Likely cause: backend cap not raised, OR resolver mapped to a recently-listed contract.`,
    ).toBeGreaterThan(150);
  });

  test('cold-load shows .cw-fetch-overlay; cache-hit does not', async ({ page }) => {
    test.setTimeout(60_000);

    // Hold the first historical response open so the overlay is observable
    // while the cold fetch is in flight. Registered after mockChartApis, so
    // it takes precedence (last-registered route wins).
    let release;
    const gate = new Promise((resolve) => { release = resolve; });
    const bars = syntheticBars(400);
    await page.route('**/api/options/historical**', async (route) => {
      await gate;
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          symbol: 'NIFTY 50', instrument_token: 1234, interval: 'day', bars, partial: false,
        }),
      });
    });

    const overlay = page.locator('.cw-fetch-overlay');
    const coldReq = page.waitForRequest((r) => r.url().includes('/api/options/historical'));

    await page.goto(CHART_URL, { waitUntil: 'domcontentloaded' });
    await waitForRangeGroup(page);
    await coldReq;

    // Cold path: fetch pending → overlay on screen.
    await expect(overlay).toBeVisible({ timeout: 5_000 });

    // Response lands → overlay dismissed.
    release();
    await expect(overlay).toHaveCount(0, { timeout: 10_000 });

    // Warm path: navigate away and back within the 60s TTL. The module-level
    // bar cache answers synchronously, so the overlay never appears.
    await page.goto(`${BASE}/dashboard`, { waitUntil: 'domcontentloaded' });
    await page.goto(CHART_URL, { waitUntil: 'domcontentloaded' });
    await waitForRangeGroup(page);
    await expect(overlay).toHaveCount(0);
  });

  test('quality dimensions: SSOT + perf budget + reusable + palette', async ({ page }) => {
    test.setTimeout(60_000);

    /** @type {string[]} */
    const apiCalls = [];
    page.on('request', (req) => {
      if (req.url().includes('/api/')) apiCalls.push(req.url());
    });

    const histPromise = page.waitForResponse(
      (r) => r.url().includes('/api/options/historical'),
      { timeout: 30_000 },
    );
    await page.goto(CHART_URL, { waitUntil: 'domcontentloaded' });
    await waitForRangeGroup(page);
    const histBody = await (await histPromise).json();

    // Reusable: canonical ChartWorkspace scope hooks.
    await expect(page.locator('.cw-range-group')).toBeVisible();
    await expect(page.locator('.cw-range-btn').first()).toBeVisible();

    // Palette: active range pill is cyan-400 (or the hover cyan-300).
    const activeBtn = page.locator('.cw-range-btn.active').first();
    await expect(activeBtn).toBeVisible();
    const color = await activeBtn.evaluate((el) => getComputedStyle(el).color);
    expect(
      ['rgb(34, 211, 238)', 'rgb(103, 232, 249)'],
      `Active range button color drifted from cyan-400 palette: ${color}`,
    ).toContain(color);

    // SSOT: bars are chronologically ordered with finite closes.
    const bars = Array.isArray(histBody?.bars) ? histBody.bars : [];
    expect(bars.length).toBeGreaterThan(0);
    const firstTs = bars[0]?.ts || bars[0]?.date;
    const lastTs = bars[bars.length - 1]?.ts || bars[bars.length - 1]?.date;
    expect(lastTs, 'bars must be chronologically ordered').not.toBe(firstTs);
    for (const b of bars) {
      expect(Number.isFinite(b.close), `bar close must be finite: ${JSON.stringify(b)}`).toBe(true);
    }

    // Perf: cold chart load stays within the app-shell XHR budget. The shell
    // boot (accounts, funds, positions, status pills, broker health, chase/
    // algo-order feeds) is shared by every authenticated page and alone is
    // ~26 calls; 40 matches charts_mobile_toolbar.spec.js's documented budget
    // (2026-11-03) and leaves headroom without disabling the check.
    expect(
      apiCalls.length,
      `Chart cold-load XHR budget exceeded. Got ${apiCalls.length} calls:\n${apiCalls.join('\n')}`,
    ).toBeLessThanOrEqual(40);
  });

  test('stale code: resolver fallback no longer includes NFO for indices', async ({ page }) => {
    test.setTimeout(30_000);

    // Source-grep the served chart bundle for the legacy NFO fallback chain.
    const html = await page.request.get(`${BASE}/charts?symbol=NIFTY 50&mode=live`, {
      timeout: 15_000,
    }).then((r) => r.text());

    const scriptMatches = [...html.matchAll(/<script[^>]+src="([^"]+)"/g)].map((m) => m[1]);
    let foundLegacy = false;
    for (const src of scriptMatches.slice(0, 30)) {
      const absUrl = src.startsWith('http') ? src : new URL(src, BASE).toString();
      const body = await page.request.get(absUrl, { timeout: 10_000 })
        .then((r) => r.text()).catch(() => '');
      if (/["']NFO["']\s*[:)]/i.test(body) && /["']CDS["']/i.test(body) && /["']MCX["']/i.test(body)) {
        if (body.includes('_resolveFetchSymbol') || body.includes('KITE_INDEX_TO_ROOT')) {
          foundLegacy = true;
          break;
        }
      }
    }
    expect(
      foundLegacy,
      'Resolver bundle still contains legacy NFO fallback chain — index regression risk.',
    ).toBe(false);
  });
});
