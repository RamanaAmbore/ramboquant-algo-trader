/**
 * dashboard_marketpulse.spec.js
 *
 * /dashboard "Portfolio" card (right of the Trend chart): the Capital tab
 * hosts two NavBreakdown grids — "Margin Utilisation" (M slot) and
 * "Cash & Funds" (C slot) — fed by /api/funds. Deterministic: funds,
 * positions, holdings and the broker-account poll are mocked, so the spec
 * does not depend on live dev data, market hours or real credentials
 * (the old version logged in with a hardcoded password against dev.ramboq.com
 * and only console.logged its checks).
 */
import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockDashboardCharts } from './fixtures/dashboardChartsMock.js';

const FUNDS_ROWS = [
  { account: 'ZG0790', cash: 500000, avail_margin: 300000, used_margin: 200000, collateral: 100000,
    live_cash: 450000, option_premium: 0, available_funds: 300000, available_cash: 500000 },
  { account: 'ZJ6294', cash: 250000, avail_margin: 150000, used_margin: 100000, collateral: 50000,
    live_cash: 240000, option_premium: 0, available_funds: 150000, available_cash: 250000 },
];

async function mockDashboardApis(page) {
  await page.route('**/api/admin/brokers**', (r) =>
    r.fulfill({ status: 200, contentType: 'application/json',
      body: JSON.stringify([{ account: 'ZG0790', loaded: true }, { account: 'ZJ6294', loaded: true }]) }));
  await page.route('**/api/funds**', (r) =>
    r.fulfill({ status: 200, contentType: 'application/json',
      body: JSON.stringify({ rows: FUNDS_ROWS, refreshed_at: new Date().toISOString(), stale_accounts: [] }) }));
  await page.route('**/api/positions**', (r) =>
    r.fulfill({ status: 200, contentType: 'application/json',
      body: JSON.stringify({ rows: [], summary: [], refreshed_at: new Date().toISOString(), source: 'live', as_of: null }) }));
  await page.route('**/api/holdings**', (r) =>
    r.fulfill({ status: 200, contentType: 'application/json',
      body: JSON.stringify({ rows: [], summary: [], refreshed_at: new Date().toISOString(), source: 'live', as_of: null }) }));
}

test.describe('Dashboard — Portfolio card Capital tab (Funds grids)', () => {
  test('Capital tab renders Margin Utilisation + Cash & Funds grids with one row per account', async ({ page }) => {
    await loginAsAdmin(page);
    await mockDashboardApis(page);
    await mockDashboardCharts(page);
    await page.goto('/dashboard', { waitUntil: 'domcontentloaded' });

    const card = page.locator('.cap-eq-tabbed').first();
    await expect(card).toBeVisible({ timeout: 20_000 });

    // Tab strip: P&L (default) | Capital | Equity
    const tabs = card.locator('.algo-tab');
    await expect(tabs.nth(0)).toContainText('P&L');
    await expect(tabs.nth(1)).toContainText('Capital');
    await expect(tabs.nth(2)).toContainText('Equity');
    await expect(tabs.nth(0)).toHaveAttribute('aria-selected', 'true');

    await tabs.nth(1).click();
    await expect(tabs.nth(1)).toHaveAttribute('aria-selected', 'true');

    // Both sub-sections present, Margin before Cash.
    const headers = card.locator('.bucket-subheader:visible');
    await expect(headers).toHaveCount(2);
    await expect(headers.nth(0)).toContainText('Margin Utilisation');
    await expect(headers.nth(1)).toContainText('Cash');

    // Two ag-Grids (M and C slots), each listing both accounts + a TOTAL row.
    const grids = card.locator('.nav-bd-ag:visible');
    await expect(grids).toHaveCount(2);
    for (let i = 0; i < 2; i++) {
      const g = grids.nth(i);
      await expect(g.locator('.ag-row', { hasText: 'ZG0790' }).first()).toBeVisible({ timeout: 15_000 });
      await expect(g.locator('.ag-row', { hasText: 'ZJ6294' }).first()).toBeVisible();
      await expect(g.locator('.ag-row', { hasText: 'TOTAL' }).first()).toBeVisible();
    }
  });
});
