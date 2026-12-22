// Verify the audit fix: /admin/derivatives account picker unions the broker
// registry, so it lists accounts even when positions[] is empty. Mocked data only
// (no live dev host, no real login).
//
// Mocked: chartPageEnv supplies the book, market and dashboard feeds. The broker
// registry is overridden below with two accounts and an empty positions book.
import { test, expect } from '@playwright/test';
import { mockChartPageEnv } from './fixtures/chartPageEnv.js';
import { mockDerivativesApi } from './fixtures/derivMock.js';

// The page's realAccounts (accountChoices' registry half) comes from GET /api/accounts/.
const REGISTRY_ACCOUNTS = { accounts: [{ account_id: 'ZG0790' }, { account_id: 'DH6847' }] };

test('admin/derivatives account picker lists the broker registry with no positions', async ({ page }) => {
  await mockChartPageEnv(page);
  // Registered after the chart env so it wins (newest route first).
  await page.route('**/api/accounts/**', (route) => route.fulfill({
    status: 200, contentType: 'application/json', body: JSON.stringify(REGISTRY_ACCOUNTS),
  }));
  await mockDerivativesApi(page, { rows: [] });
  await page.setViewportSize({ width: 1440, height: 1000 });
  await page.goto('/admin/derivatives', { waitUntil: 'domcontentloaded' });

  // MultiSelect id="opt-acct" — placeholder 'All accounts' once the registry loads,
  // 'No accounts loaded' only when accountChoices is empty (the audit defect).
  const acct = page.locator('#opt-acct').first();
  await expect(acct, 'the derivatives account picker must render').toBeVisible({ timeout: 20_000 });
  await expect(acct, 'accountChoices must union the broker registry').toContainText('All accounts');
  await expect(acct).not.toContainText('No accounts loaded');
  await acct.click();

  const panel = page.locator('.rbq-multi-panel, [role="listbox"]').first();
  await expect(panel).toBeVisible({ timeout: 10_000 });
  await expect(panel, 'the picker lists the registry accounts').toContainText('ZG0790');
  await expect(panel).toContainText('DH6847');
  await page.keyboard.press('Escape');
});
