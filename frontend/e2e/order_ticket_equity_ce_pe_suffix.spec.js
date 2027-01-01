/**
 * order_ticket_equity_ce_pe_suffix.spec.js
 *
 * P1 SSOT fix — OrderTicket's `kind` classifier ran a bare /CE$/ before the
 * instruments-cache EQ check, so RELIANCE (ends in "CE") opened as an OPTION
 * (lots stepper, strike picker, NRML product). The classifier now trusts
 * `inst.t === 'EQ'` first and otherwise uses the digit-anchored
 * isOptionSymbol(). This spec opens the real ticket on RELIANCE and a real
 * option and asserts the rendered mode with mocked APIs.
 */
import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';

const BASE = process.env.PLAYWRIGHT_BASE_URL || 'http://localhost:5174';

async function openTicketFor(page, term) {
  await page.route('**/api/admin/execution/mode', (route) => route.fulfill({
    status: 200, contentType: 'application/json',
    body: JSON.stringify({ mode: 'paper', branch: 'dev', allowed_modes: ['idle', 'sim', 'replay', 'paper', 'shadow'] }),
  }));
  const exp = new Date(Date.now() + 25 * 86_400_000).toISOString().slice(0, 10);
  const items = [
    { s: 'RELIANCE', e: 'NSE', t: 'EQ', ls: 1, ts: 0.05, u: 'RELIANCE', x: '', k: 0 },
    { s: 'NIFTY26OCT24000CE', e: 'NFO', t: 'CE', ls: 75, ts: 0.05, u: 'NIFTY', x: exp, k: 24000 },
    { s: 'M&M26OCT3000CE', e: 'NFO', t: 'CE', ls: 200, ts: 0.05, u: 'M&M', x: exp, k: 3000 },
  ];
  await page.route('**/api/instruments**', (route) => route.fulfill({
    status: 200, contentType: 'application/json',
    body: JSON.stringify({ cycle_date: new Date().toISOString().slice(0, 10), count: items.length, items }),
  }));
  await loginAsAdmin(page);
  await page.goto(`${BASE}/orders`, { waitUntil: 'domcontentloaded', timeout: 30_000 });
  const symInput = page.locator('.ssi-input').first();
  await expect(symInput).toBeVisible({ timeout: 15_000 });
  await symInput.fill(term);
  const sugg = page.locator('.ssi-drop .ssi-row').first();
  await expect(sugg).toBeVisible({ timeout: 10_000 });
  await sugg.click({ force: true });
}

test.describe('OrderTicket — equity whose ticker ends in CE/PE', () => {
  test('RELIANCE opens in EQ/qty mode (no lots stepper, CNC product)', async ({ page }) => {
    await openTicketFor(page, 'RELIANCE');
    await expect(page.locator('input[aria-label="Qty"]').first()).toBeVisible({ timeout: 10_000 });
    await expect(page.locator('input[aria-label="Lots"]')).toHaveCount(0);
    await expect(page.locator('[aria-label="Product"]').first()).toContainText('CNC');
  });

  test('a real option (digit-anchored CE) still opens in lots mode', async ({ page }) => {
    await openTicketFor(page, 'NIFTY26OCT24000CE');
    await expect(page.locator('input[aria-label="Lots"]').first()).toBeVisible({ timeout: 10_000 });
    await expect(page.locator('input[aria-label="Qty"]')).toHaveCount(0);
  });

  test("an '&' root option opens in lots mode (#81)", async ({ page }) => {
    await openTicketFor(page, 'M&M26OCT3000CE');
    await expect(page.locator('input[aria-label="Lots"]').first()).toBeVisible({ timeout: 10_000 });
    await expect(page.locator('input[aria-label="Qty"]')).toHaveCount(0);
  });
});
