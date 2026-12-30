// #38 — a Day % (Chg %) cell with no value renders "—", never "0.00%" or blank; a real value still renders as a percent.
// Opens /performance with positions and holdings mocked (a holding with no prior close has a null Day %; real rows keep theirs).
import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';

const json = (route, body) => route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(body) });

test('Chg % cells: null Day % shows an em dash, real Day % shows a percent (holdings null, positions and holdings real)', async ({ page }) => {
  await loginAsAdmin(page);
  await page.route('**/api/market/status', (r) => json(r, { nse_open: true, mcx_open: true, any_open: true, is_holiday: false }));
  await page.route('**/api/positions**', (r) => json(r, { source: 'live', rows: [
    { tradingsymbol: 'REALPOS', exchange: 'NSE', last_price: 110, average_price: 100, close_price: 100, prev_close: 100, quantity: 1, pnl: 10, pnl_percentage: 10, day_change_val: 10, day_change_percentage: 10, product: 'CNC' },
  ] }));
  await page.route('**/api/holdings**', (r) => json(r, { source: 'live', rows: [
    { tradingsymbol: 'ZEROHOLD', exchange: 'NSE', last_price: 100, average_price: 100, close_price: 0, prev_close: 0, quantity: 5, pnl: 0, pnl_percentage: 0, day_change_val: 0, day_change_percentage: null },
    { tradingsymbol: 'REALHOLD', exchange: 'NSE', last_price: 110, average_price: 100, close_price: 100, prev_close: 100, quantity: 5, pnl: 50, pnl_percentage: 10, day_change_val: 50, day_change_percentage: 10 },
  ] }));
  await page.goto('/performance', { waitUntil: 'domcontentloaded' });
  const chg = async (sym) => {
    const row = page.locator('.ag-row', { has: page.locator('[col-id="tradingsymbol"]', { hasText: new RegExp(`^\\s*${sym}\\s*$`) }) }).first();
    await expect(row).toBeAttached({ timeout: 25_000 });
    // ag-Grid renders a row once per pane (pinned / centre) under the same row-id: read the cell by row-id.
    const rowId = await row.getAttribute('row-id');
    return page.locator(`.ag-row[row-id="${rowId}"] [col-id="day_change_percentage"]`).first();
  };
  for (const sym of ['ZEROHOLD']) {
    const cell = await chg(sym);
    await expect(cell).toHaveText('—');
    await expect(cell).not.toContainText('0.00');
  }
  for (const sym of ['REALPOS', 'REALHOLD']) {
    await expect(await chg(sym)).toContainText('%');
    await expect(await chg(sym)).not.toHaveText('—');
  }
});
