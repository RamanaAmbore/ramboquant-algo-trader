/**
 * ssot_lots_p1.spec.js - issue 187 phase P1.
 *
 * 1. /performance P.Close reads `prev_close` (the backend no longer sends
 *    `close_price`); 0 means unknown and renders blank.
 * 2. /orders modify ticket for an F&O order whose lot size is unknown must not
 *    assume lot 1 (it used to show the contract count as "lots"); a row that
 *    carries `lot_size` seeds whole lots from it.
 * Mocked data APIs only.
 */
import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockPerformanceData, NOW } from './fixtures/performanceMock.js';

test.setTimeout(90_000);
const json = (body) => (route) => route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(body) });

test('Performance holdings P.Close shows prev_close, and blank when unknown', async ({ page }) => {
  await loginAsAdmin(page);
  await mockPerformanceData(page);
  const H = (sym, pc) => ({ account: 'ZG####', tradingsymbol: sym, exchange: 'NSE', quantity: 10, average_price: 90,
    last_price: 110, prev_close: pc, day_change_val: 0, day_change_percentage: 0, pnl: 200, pnl_percentage: 10, cur_val: 1100, inv_val: 900 });
  await page.route(/\/api\/holdings\/?(\?.*)?$/, json({ rows: [H('AAA', 101.5), H('BBB', 0)], summary: [], refreshed_at: NOW(), stale_accounts: [] }));
  await page.goto('/performance', { waitUntil: 'domcontentloaded' });
  await page.getByRole('tab', { name: 'Holdings' }).click();
  const grid = page.locator('.ag-theme-ramboq').filter({ hasText: 'AAA' }).first();
  const cells = grid.locator('.ag-center-cols-container .ag-row [col-id="prev_close"]');
  // Narrow viewports virtualise columns: scroll until the column renders.
  await expect(async () => {
    if ((await cells.count()) < 2) await grid.locator('.ag-body-horizontal-scroll-viewport').evaluate((v) => { v.scrollLeft += 100; });
    expect(await cells.count()).toBe(2);
  }).toPass({ timeout: 30_000 });
  await expect(cells.nth(0)).toHaveText(/101\.5/);
  await expect(cells.nth(1)).toHaveText('');
});

async function openModify(page, extra) {
  await loginAsAdmin(page);
  await page.route('**/api/instruments**', json({ cycle_date: '2026-12-30', count: 1,
    items: [{ s: 'INFY', e: 'NSE', t: 'EQ', ls: 1, ts: 0.05, u: 'INFY' }] }));
  await page.goto('/orders', { waitUntil: 'domcontentloaded' });
  const card = page.locator('.bucket-card-activity, .bucket-card-entry').first();
  await card.waitFor({ state: 'visible', timeout: 45_000 });
  await expect(async () => {
    await page.evaluate((detail) => {
      for (const el of document.querySelectorAll('section')) {
        el.dispatchEvent(new CustomEvent('lp:modify-order', { detail }));
      }
    }, { tradingsymbol: 'NIFTY26DECFUT', exchange: 'NFO', transaction_type: 'BUY', order_id: '1',
         quantity: 150, price: 100, order_type: 'LIMIT', product: 'NRML', account: 'ZG0790', ...extra });
    await expect(page.locator('.canonical-modal-overlay[role="dialog"]')).toBeVisible({ timeout: 2_000 });
  }).toPass({ timeout: 30_000 });
  return page.locator('.canonical-modal-overlay[role="dialog"]');
}

test('modify ticket with an unknown lot size never shows contracts as lots', async ({ page }) => {
  const overlay = await openModify(page, {});
  await expect(overlay.locator('#ot-qty')).toHaveValue('150', { timeout: 15_000 });
  await expect(overlay.locator('#ot-lots')).toHaveCount(0);
});

test('modify ticket takes the order row lot_size when the cache has no contract', async ({ page }) => {
  const overlay = await openModify(page, { lot_size: 75 });
  await expect(overlay.locator('#ot-lots').first()).toHaveValue('2', { timeout: 15_000 });
});
