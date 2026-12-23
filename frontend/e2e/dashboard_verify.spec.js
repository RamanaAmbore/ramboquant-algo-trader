/**
 * dashboard_verify.spec.js
 *
 * /dashboard layout verification: page title, the two tab strips
 * (Trend card: NAV | Intraday | Performance; Portfolio card:
 * P&L | Capital | Equity), section order, and that the Equity tab's
 * "Positions P&L" + "Holdings" grids render one row per account.
 * Deterministic via route mocks — no live data, no hardcoded credentials.
 */
import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockDashboardCharts } from './fixtures/dashboardChartsMock.js';

const NOW = () => new Date().toISOString();

const POSITION = {
  tradingsymbol: 'NIFTY26DECFUT', symbol: 'NIFTY26DECFUT', exchange: 'NFO', product: 'NRML', account: 'ZG0790',
  quantity: 75, average_price: 24000, last_price: 24100, pnl: 7500, realised: 0, unrealised: 7500,
  overnight_quantity: 75, day_buy_quantity: 0, day_sell_quantity: 0, day_buy_value: 0, day_sell_value: 0,
  prev_settlement_pnl: 5000,
};
const HOLDING = {
  tradingsymbol: 'RELIANCE', symbol: 'RELIANCE', exchange: 'NSE', account: 'ZJ6294',
  quantity: 10, opening_quantity: 10, average_price: 2800, last_price: 2948, close_price: 2900,
  inv_val: 28000, cur_val: 29480, pnl: 1480, day_change_val: 480,
};

async function mockApis(page) {
  await page.route('**/api/admin/brokers**', (r) =>
    r.fulfill({ status: 200, contentType: 'application/json',
      body: JSON.stringify([{ account: 'ZG0790', loaded: true }, { account: 'ZJ6294', loaded: true }]) }));
  await page.route('**/api/funds**', (r) =>
    r.fulfill({ status: 200, contentType: 'application/json',
      body: JSON.stringify({ rows: [], refreshed_at: NOW(), stale_accounts: [] }) }));
  await page.route('**/api/positions**', (r) =>
    r.fulfill({ status: 200, contentType: 'application/json',
      body: JSON.stringify({ rows: [POSITION], summary: [], refreshed_at: NOW(), source: 'live', as_of: null }) }));
  await page.route('**/api/holdings**', (r) =>
    r.fulfill({ status: 200, contentType: 'application/json',
      body: JSON.stringify({ rows: [HOLDING], summary: [], refreshed_at: NOW(), source: 'live', as_of: null }) }));
}

test.describe('Dashboard — Trend + Portfolio card layout', () => {
  test('title, tab strips, section order and Equity-tab grids', async ({ page }) => {
    await loginAsAdmin(page);
    await mockApis(page);
    await mockDashboardCharts(page);
    await page.goto('/dashboard', { waitUntil: 'domcontentloaded' });

    await expect(page).toHaveTitle(/Dashboard/);

    const trend = page.locator('.row1-col-chart').first();
    const portfolio = page.locator('.cap-eq-tabbed').first();
    await expect(trend).toBeVisible({ timeout: 20_000 });
    await expect(portfolio).toBeVisible();

    // Trend card tab strip.
    const trendTabs = trend.locator('> .card-header .algo-tab');
    await expect(trendTabs).toHaveCount(3);
    await expect(trendTabs.nth(0)).toContainText('NAV');
    await expect(trendTabs.nth(1)).toContainText('Intraday');
    await expect(trendTabs.nth(2)).toContainText('Performance');

    // Portfolio card tab strip.
    const tabs = portfolio.locator('.algo-tab');
    await expect(tabs).toHaveCount(3);

    // Layout order: Trend card sits left of the Portfolio card (desktop).
    if ((page.viewportSize()?.width ?? 0) >= 1200) {
      const a = await trend.boundingBox();
      const b = await portfolio.boundingBox();
      expect(a.x).toBeLessThan(b.x);
    }

    // Equity tab: Positions P&L above Holdings, each an ag-Grid with its account row.
    await tabs.nth(2).click();
    const headers = portfolio.locator('.bucket-subheader:visible');
    await expect(headers).toHaveCount(2);
    await expect(headers.nth(0)).toContainText('Positions P&L');
    await expect(headers.nth(1)).toContainText('Holdings');
    const grids = portfolio.locator('.nav-bd-ag:visible');
    await expect(grids).toHaveCount(2);
    await expect(grids.nth(0).locator('.ag-row', { hasText: 'ZG0790' }).first()).toBeVisible({ timeout: 15_000 });
    await expect(grids.nth(1).locator('.ag-row', { hasText: 'ZJ6294' }).first()).toBeVisible({ timeout: 15_000 });
  });
});
