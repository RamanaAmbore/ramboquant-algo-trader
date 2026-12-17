/**
 * performance_holdings_total_sums_rows.spec.js
 *
 * SSOT fix — PerformancePage's holdings TOTAL used to take its Day P&L from
 * `holdingsDayPnlStore.total` (all accounts, not the filtered rows) while each
 * row showed the broker's raw `day_change_val`. Rows now carry
 * `holdingDayPnl(row)` and the TOTAL (`holdingsTotalsRow`) is the sum of those
 * same figures, with P&L % null (never 0) when there is no cost basis.
 * Mocked APIs only; own port via PLAYWRIGHT_BASE_URL.
 */
import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';

const TIMEOUT = 30_000;
const MARKET_OPEN = { nse_open: true, mcx_open: true, any_open: true, is_holiday: false };
const NOW = () => new Date().toISOString();

// Row A: ltp 110 vs prev_close 100, qty 100 -> live Day P&L 1,000 (broker field says 0).
// Row B: ltp 205 vs prev_close 200, qty 400 -> live Day P&L 2,000 (broker field says 0).
const H = (sym, q, ltp, pc) => ({ account: 'ZG0790', tradingsymbol: sym, exchange: 'NSE', quantity: q, average_price: 90,
  last_price: ltp, prev_close: pc, close_price: pc, day_change_val: 0, day_change_percentage: 0,
  pnl: (ltp - 90) * q, pnl_percentage: 10, cur_val: ltp * q, inv_val: 90 * q });
const ROWS = [H('AAA', 100, 110, 100), H('BBB', 400, 205, 200)];

// ag-Grid virtualises columns at phone width; the cell assertions need the full
// column set, so pin a desktop-width viewport for both projects.
test.use({ viewport: { width: 1440, height: 900 } });

test('Performance holdings: TOTAL Day P&L equals the sum of the row Day P&L cells', async ({ page }) => {
  test.setTimeout(60_000);
  await loginAsAdmin(page);
  await page.route('**/api/market/status', (r) => r.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(MARKET_OPEN) }));
  await page.route(/\/api\/holdings\/?(\?.*)?$/, (r) => r.fulfill({ status: 200, contentType: 'application/json',
    body: JSON.stringify({ rows: ROWS, summary: [], refreshed_at: NOW(), stale_accounts: [] }) }));
  for (const p of ['positions', 'funds']) {
    await page.route(new RegExp(`\\/api\\/${p}\\/?(\\?.*)?$`), (r) => r.fulfill({ status: 200, contentType: 'application/json',
      body: JSON.stringify({ rows: [], summary: [], refreshed_at: NOW(), stale_accounts: [] }) }));
  }
  await page.route(/\/api\/nav\/by-account\/?(\?.*)?$/, (r) => r.fulfill({ status: 200, contentType: 'application/json',
    body: JSON.stringify({ rows: [], total: null, as_of: NOW(), errors: [] }) }));
  await page.goto('/performance', { waitUntil: 'domcontentloaded' });

  await page.getByRole('tab', { name: 'Holdings' }).click();
  const grid = page.locator('.ag-theme-ramboq').filter({ hasText: 'Weight %' }).first();
  const cells = grid.locator('.ag-center-cols-container .ag-row [col-id="day_change_val"]');
  await expect(cells).toHaveCount(2, { timeout: TIMEOUT });
  // Compact money format: 1,000 -> ₹1K, 2,000 -> ₹2K, 3,000 -> ₹3K.
  await expect(cells.nth(0)).toHaveText(/₹[12]K/);
  const texts = (await cells.allTextContents()).map((t) => t.trim()).sort();
  expect(texts).toEqual(['₹1K', '₹2K']);
  const total = grid.locator('.ag-floating-bottom [col-id="day_change_val"]').first();
  await expect(total).toHaveText('₹3K', { timeout: TIMEOUT });
});
