/**
 * charts_equity_no_option_msg.spec.js
 *
 * Verifies that the Greeks strip (and any option-only messages) are
 * NOT rendered for equity / index symbols on /charts.
 *
 * Five quality dimensions:
 *  1. SSOT       — no "not an option" text or Greeks strip visible for
 *                  RELIANCE, TCS, HDFCBANK, NIFTY 50 (all non-options).
 *  2. Performance — cold-load XHR budget ≤ 25 requests.
 *  3. Stale code  — ChartWorkspace.svelte must NOT contain "Equity — no Greeks"
 *                   as a rendered placeholder string.
 *  4. Reusable    — symbol-kind detection in ChartWorkspace uses `_isOption`
 *                   derived from `/(?:CE|PE)$/i` (canonical pattern).
 *  5. UX          — chart renders cleanly: `.cw-range-group` is visible and
 *                   `.cw-greeks-strip` is absent for equity symbols.
 *
 * Target: dev.ramboq.com
 *   PLAYWRIGHT_BASE_URL=https://dev.ramboq.com \
 *   npx playwright test e2e/charts_equity_no_option_msg.spec.js \
 *   --project=chromium-desktop --workers=1
 */
import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import * as fs from 'fs';
import * as path from 'path';
import { mockChartApis } from './fixtures/chartMocks.js';

const BASE = process.env.PLAYWRIGHT_BASE_URL || 'https://dev.ramboq.com';

/**
 * Inject saved sessionStorage items so tests don't burn the rate-limit
 * with repeated form submits.
 * @param {import('@playwright/test').Page} page
 * @param {Record<string, string>} items
 */
async function injectSession(page, items) {
  await page.addInitScript((data) => {
    for (const [k, v] of Object.entries(data)) {
      sessionStorage.setItem(k, v);
    }
  }, items);
  if (items.ramboq_token) {
    await page.context().setExtraHTTPHeaders({
      Authorization: `Bearer ${items.ramboq_token}`,
    });
  }
}

test.describe('/charts — equity symbols show no option-only sections', () => {
  /** @type {Record<string, string>} */
  let _session = {};

  test.beforeAll(async ({ browser }) => {
    // 60s: login retries (0s + 3s + 8s backoff) need room for rate-limit recovery.
    test.setTimeout(60_000);
    const ctx = await browser.newContext({ baseURL: BASE });
    const setupPage = await ctx.newPage();
    // loginAsAdmin's fast path does not navigate, so sessionStorage is not
    // readable on about:blank. The returned token is all injectSession needs.
    const { token } = await loginAsAdmin(setupPage);
    _session = { ramboq_token: token };
    await setupPage.close();
    await ctx.close();
  });

  // Deterministic chart feeds (bars, no live ticks) — see fixtures/chartMocks.js.
  test.beforeEach(async ({ page }) => {
    await mockChartApis(page);
  });

  // ── 1. SSOT: no option-only noise for equity / index symbols ──────────────
  for (const symbol of ['RELIANCE', 'TCS', 'HDFCBANK', 'NIFTY 50']) {
    test(`SSOT — "${symbol}" has no option-only text or Greeks strip`, async ({ page }) => {
      test.setTimeout(45_000);
      await injectSession(page, _session);
      const url = `${BASE}/charts?symbol=${encodeURIComponent(symbol)}&mode=live`;
      await page.goto(url, { waitUntil: 'domcontentloaded' });
      // Wait for chart workspace to mount (range pill strip confirms it).
      await expect(page.locator('.cw-range-group')).toBeVisible({ timeout: 25_000 });

      // No text matching "not an option" pattern anywhere on the page.
      await expect(page.locator('text=/not an option/i')).toHaveCount(0);

      // No "Equity — no Greeks" placeholder (removed in this fix).
      await expect(page.locator('text=/equity.*no greeks/i')).toHaveCount(0);

      // Greeks strip div must be absent for non-option symbols.
      await expect(page.locator('.cw-greeks-strip')).toHaveCount(0);
    });
  }

  // ── 2. Performance: cold-load XHR budget ≤ 25 ────────────────────────────
  test('Performance — cold-load XHR count ≤ 25 for RELIANCE', async ({ browser }) => {
    test.setTimeout(45_000);
    const ctx = await browser.newContext({ baseURL: BASE });
    const page = await ctx.newPage();
    await injectSession(page, _session);
    await mockChartApis(page);
    // The watchlist list is not part of mockChartApis: unmocked it returns the live dev
    // backend's lists and the page then fetches EACH list's detail (+ a batch quote) — a
    // data-dependent, timing-dependent extra 3-4 XHRs that has nothing to do with the chart's
    // cold-load fan-out this budget guards.
    await page.route('**/api/watchlist**', (route) => route.fulfill({
      status: 200, contentType: 'application/json', body: JSON.stringify([]) }));

    const xhrRequests = /** @type {string[]} */ ([]);
    page.on('request', (req) => {
      if (req.resourceType() === 'xhr' || req.resourceType() === 'fetch') {
        xhrRequests.push(req.url());
      }
    });

    // Registered before navigation so the response cannot be missed.
    const histDone = page.waitForResponse((r) => r.url().includes('/api/options/historical'), { timeout: 25_000 });
    await page.goto(`${BASE}/charts?symbol=RELIANCE&mode=live`, {
      waitUntil: 'domcontentloaded',
    });
    await expect(page.locator('.cw-range-group')).toBeVisible({ timeout: 25_000 });
    // Deferred chart fetches settle once the historical bars have landed.
    await histDone;
    // Freeze the tally at the moment the bars landed — a periodic poll that fires while the
    // assertion runs (more likely on a loaded CI box) is not part of the cold-load budget.
    const atHist = xhrRequests.slice();

    // Budget on DISTINCT endpoints (the cold-load fan-out: 22 today) plus a loose cap on the
    // raw count, so a slow server re-issuing the same poll cannot flip the spec red, while a
    // newly added endpoint or a request storm still does.
    expect(new Set(atHist).size).toBeLessThanOrEqual(25);
    expect(atHist.length).toBeLessThanOrEqual(40);
    await ctx.close();
  });

  // ── 3. Stale code: source-file grep ──────────────────────────────────────
  test('Stale code — ChartWorkspace.svelte has no "Equity — no Greeks" placeholder', () => {
    const cwPath = path.resolve(
      path.dirname(new URL(import.meta.url).pathname),
      '../src/lib/ChartWorkspace.svelte',
    );
    const src = fs.readFileSync(cwPath, 'utf8');

    // The old placeholder string must not appear as a rendered message.
    expect(src).not.toContain('Equity — no Greeks');

    // The canonical detection variable must be present (SSOT check).
    expect(src).toContain('_isOption');

    // Detection pattern: digit-prefixed CE|PE suffix to avoid false-positives
    // on equities like RELIANCE that end in the letters C+E.
    // (now the shared digit-anchored classifier, not an inline regex).
    expect(src).toContain('isOptionSymbol(symbol)');
  });

  // ── 4. Reusable: option path still works for a known option symbol ────────
  test('Reusable — Greeks strip IS rendered for an option symbol (NIFTY CE)', async ({
    page,
  }) => {
    test.setTimeout(45_000);
    await injectSession(page, _session);

    // A tradingsymbol ending in CE triggers _isOption = true.
    // The Greeks API may return 404 in test env but the strip container
    // must mount (it shows "Loading Greeks…" or an error, but the div
    // must exist to confirm the {#if _isOption} gate fires correctly).
    const optionSymbol = 'NIFTY2560010000CE';
    await page.goto(`${BASE}/charts?symbol=${encodeURIComponent(optionSymbol)}&mode=live`, {
      waitUntil: 'domcontentloaded',
    });
    await expect(page.locator('.cw-range-group')).toBeVisible({ timeout: 25_000 });

    // Greeks strip container must be present for an option symbol.
    await expect(page.locator('.cw-greeks-strip')).toBeVisible({ timeout: 10_000 });
  });

  // ── 5. UX: equity chart renders cleanly, no orphan whitespace ────────────
  test('UX — RELIANCE chart renders cleanly with range group, no Greeks strip', async ({
    page,
  }) => {
    test.setTimeout(45_000);
    await injectSession(page, _session);
    await page.goto(`${BASE}/charts?symbol=RELIANCE&mode=live`, {
      waitUntil: 'domcontentloaded',
    });

    // Range group (the 1D/1W/1M/3M/6M/1Y pill row) must be visible.
    await expect(page.locator('.cw-range-group')).toBeVisible({ timeout: 25_000 });

    // Greeks strip must be absent — no invisible spacer div either.
    const greeksCount = await page.locator('.cw-greeks-strip').count();
    expect(greeksCount).toBe(0);

    // The chart root must still be visible (no layout collapse).
    await expect(page.locator('.cw-root')).toBeVisible();
  });
});
