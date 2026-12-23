// The shared S@HH:MM stale badge shows ONLY in the page header (PageHeaderActions),
// never in a card header. Every feed a card used to badge is already covered by the
// page scope for its route (staleSignal.js STALE_SCOPES), so nothing is lost.
// All APIs mocked (dead proxy behind the e2e server).
import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockPulseEnv } from './fixtures/pulseEnv.js';
import { GROUPC_FUNDS } from './fixtures/groupC_strictEnv.js';

const BADGE = '[data-testid="stale-badge"]';

async function boot(page, path) {
  await loginAsAdmin(page);
  await mockPulseEnv(page, { marketOpen: true });
  await page.route('**/api/funds**', (route) => route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(GROUPC_FUNDS) }));
  // A failing positions feed while the market is open makes the shared badge appear.
  await page.route('**/api/positions**', (route) => route.fulfill({ status: 503, contentType: 'application/json', body: '{"detail":"down"}' }));
  await page.goto(path, { waitUntil: 'domcontentloaded' });
  await expect(page.locator('.pha-wrap').first()).toBeVisible({ timeout: 30_000 });
}

for (const path of ['/dashboard', '/pulse', '/orders', '/admin/derivatives']) {
  test(`stale badge appears once, in the page header only: ${path}`, async ({ page }) => {
    await boot(page, path);
    const pageBadge = page.locator(`.pha-wrap ${BADGE}`).first();
    await expect(pageBadge, 'the page header shows the badge').toBeVisible({ timeout: 60_000 });
    await expect(page.locator(BADGE), 'exactly one badge on the page').toHaveCount(1);
    await expect(page.locator(`.card-header ${BADGE}`), 'no badge inside any card header').toHaveCount(0);
  });
}
