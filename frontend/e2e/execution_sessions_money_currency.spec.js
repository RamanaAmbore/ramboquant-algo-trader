/**
 * SessionsList Net P&L / Max Drawdown / Fees used a private '₹'+aggFmt, bypassing the navbar currency
 * selector. They now route through moneyFmt: INR default keeps the symbol, USD converts, and a switch
 * back restores INR. Mocked APIs only; no networkidle.
 */
import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';

test.setTimeout(60_000);

const SESSION = {
  id: 301, mode: 'sim', owner: 'alice', started_at: '2026-12-01T09:00:00+05:30', ended_at: '2026-12-01T10:00:00+05:30',
  end_reason: 'released', order_count: 6, event_count: 40, has_start_params: true,
  summary: { total_pnl_remaining: 12500, total_fees: 500, net_pnl_remaining: -10000, hung_positions: 0, regime: 'bull',
    win_count: 4, loss_count: 1, scratch_count: 0, max_drawdown: 3000, equity_curve: [[0, 0], [5, 2000]] },
};

test('sessions detail money stats follow the navbar currency selector', async ({ page }) => {
  await loginAsAdmin(page);
  await page.route('**/api/meta/fx-rates**', (r) => r.fulfill({ status: 200, contentType: 'application/json',
    body: JSON.stringify({ base: 'INR', rates: { USD: 0.012 }, as_of: new Date().toISOString() }) }));
  await page.route('**/api/admin/execution/sessions*', (r) => r.fulfill({ status: 200, contentType: 'application/json',
    body: JSON.stringify({ sessions: [SESSION] }) }));
  await page.goto('/admin/execution?tab=sessions', { waitUntil: 'domcontentloaded' });

  await page.locator('.sl-row:not(.sl-row-head)', { hasText: 'alice' }).locator('.sl-expand-btn').click();
  const stat = (label) => page.locator('.sl-stat', { hasText: label }).locator('.sl-stat-value');
  await expect(stat('Net P&L')).toHaveText('-₹10,000');
  await expect(stat('Fees')).toHaveText('₹500');
  await expect(stat('Max Drawdown')).toHaveText('-₹3,000');

  await page.locator('.currency-trigger:visible').first().click();
  await page.locator('.currency-combo-item', { hasText: 'USD' }).first().click();
  await expect(stat('Net P&L')).toHaveText('-$120');
  await expect(stat('Fees')).toHaveText('$6.00');

  await page.locator('.currency-trigger:visible').first().click();
  await page.locator('.currency-combo-item', { hasText: 'IN' }).first().click();
  await expect(stat('Fees')).toHaveText('₹500');
});
