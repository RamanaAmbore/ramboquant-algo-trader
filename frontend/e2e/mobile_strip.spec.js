/**
 * Mobile single-line layout — PositionStrip + P&L summary card.
 *
 * The PositionStrip and the PnlAnalysis summary KV row both have to
 * fit on one horizontal line at every viewport in the project matrix
 * (chromium-desktop / mobile-portrait 360×800 / mobile-landscape
 * 800×360). Run with --project=mobile-portrait or mobile-landscape
 * for the meaningful checks; it also passes on desktop trivially.
 */

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockPulseEnv } from './fixtures/pulseEnv.js';
import { mockDerivativesApi } from './fixtures/derivMock.js';

const TIMEOUT = 20_000;

/** Assert every locator in the list shares a vertical position
 *  (within `tol` px of the first), proving they're on one line. */
async function assertSingleRow(locators, tol = 4) {
  const ys = [];
  for (const loc of locators) {
    const box = await loc.boundingBox();
    if (!box) throw new Error('boundingBox null — element not laid out');
    ys.push(box.y);
  }
  const firstY = ys[0];
  for (const y of ys) {
    expect(Math.abs(y - firstY), `expected y within ${tol}px of ${firstY}, got ${y}`).toBeLessThanOrEqual(tol);
  }
}

test.describe('Mobile strip — single line', () => {
  test.beforeEach(async ({ page }) => {
    await mockPulseEnv(page);
    await mockDerivativesApi(page);
    await loginAsAdmin(page);
  });

  test('PositionStrip 3 chips on one row', async ({ page }) => {
    await page.goto('/dashboard');
    // Wait for the strip to mount; it self-fetches /api/positions and
    // /api/holdings, then renders the chip row regardless of data.
    const strip = page.locator('.ps-strip');
    await expect(strip).toBeVisible({ timeout: TIMEOUT });
    const chips = page.locator('.ps-strip .ps-agg');
    // The strip ships exactly 3 pills: P / M / H (2026-12: C folded into M's 3rd value).
    await expect(chips).toHaveCount(3);
    const all = await chips.all();
    await assertSingleRow(all);
  });

  test('P&L summary card — 4 KV cells on one row', async ({ page }) => {
    // Deterministic two-day P&L range so the summary row always mounts
    // (PnlAnalysis fetches GET /api/admin/pnl/range; the mocked range is
    // registered last so it wins over the generic admin mocks).
    await page.route('**/api/admin/pnl/range**', (route) => route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify({
        from_date: '2026-12-01', to_date: '2026-12-18',
        start_capital: 100000,
        summary: { n_dates: 2, n_accounts: 1 },
        daily_series: [
          { date: '2026-12-17', day_pnl: 1200, portfolio_value: 101200, nifty50_close: 24000 },
          { date: '2026-12-18', day_pnl: -500, portfolio_value: 100700, nifty50_close: 23900 },
        ],
        by_symbol: [], by_segment: [], by_account: [],
      }),
    }));
    await page.goto('/dashboard', { waitUntil: 'domcontentloaded' });
    // The P&L summary lives in the Trend card's Performance tab (PnlAnalysis).
    await page.locator('button').filter({ hasText: /^\s*Performance\s*$/ }).first().click();
    const card = page.locator('.summary-row').first();
    await expect(card).toBeVisible({ timeout: TIMEOUT });
    const kv = page.locator('.summary-row .kv');
    // Four KV cells: P% / vN / B↑ / W↓ — the summary-meta sibling
    // doesn't carry the .kv class so it doesn't count.
    await expect(kv).toHaveCount(4);
    const all = await kv.all();
    await assertSingleRow(all);
  });
});
