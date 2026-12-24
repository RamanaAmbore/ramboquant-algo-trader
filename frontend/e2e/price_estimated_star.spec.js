/**
 * price_estimated_star.spec.js
 *
 * Operator rule (2026-12-24): a price that cannot be found is shown as the
 * best estimate with a trailing "*", never blank, never as confirmed. The
 * backend flags `price_estimated` on position/holding rows; the flag rides
 * with the LTP through symbolStore and renders on every price surface.
 * All APIs are mocked (no live data).
 */
import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockPulseSurface } from './fixtures/pulseSurface.js';
import { PULSE_BOOK } from './fixtures/pulseEnv.js';
import { mockPerformanceData } from './fixtures/performanceMock.js';
import { mockDerivativesApi, optionRow, blockLiveTicks } from './fixtures/derivMock.js';

const EST_SYM = 'RELIANCE';
const OK_SYM = 'NIFTY-30DEC26-FUT';

const book = (est) => PULSE_BOOK.map((r) => ({ ...r, price_estimated: est && r.tradingsymbol === EST_SYM }));

/** Cell of the positions-grid row for `sym` (pinned symbol cell and centre cells share a row-id). */
async function cellOf(page, sym, colId, kind = 'Long position') {
  const pinned = page.locator('.ag-row', { has: page.locator(`.ag-cell[col-id="tradingsymbol"]:has-text("${sym}"):has-text("${kind}")`) }).first();
  await expect(pinned).toBeVisible({ timeout: 20_000 });
  const rowId = await pinned.getAttribute('row-id');
  const cell = page.locator(`.ag-row[row-id="${rowId}"] .ag-cell[col-id="${colId}"]`).first();
  await expect(cell).toBeVisible();
  return cell;
}
const ltpText = (page, sym) => cellOf(page, sym, 'ltp');

test.describe('price_estimated "*" marker', () => {
  test.beforeEach(async ({ page }) => { await loginAsAdmin(page); });

  test('Pulse positions LTP and Chg % carry "*" only for the estimated row, with tooltip text', async ({ page }) => {
    await mockPulseSurface(page, { rows: book(true) });
    // No real quote for the book symbols: the estimate is all there is.
    await page.route('**/api/quote/batch', (route) => route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ items: [] }) }));
    await page.goto('/pulse', { waitUntil: 'domcontentloaded' });
    const est = await ltpText(page, EST_SYM);
    await expect(est).toHaveText(/3,?300(\.\d+)?\*$/);
    const ok = await ltpText(page, OK_SYM);
    await expect(ok).not.toContainText('*');
    await expect(await cellOf(page, EST_SYM, 'day_pnl_pct')).toContainText('*');
    await expect(await cellOf(page, OK_SYM, 'day_pnl_pct')).not.toContainText('*');
  });

  test('a batch quote carrying the same price (pre-open: estimate == live price) keeps the star', async ({ page }) => {
    await mockPulseSurface(page, { rows: book(true) }); // default batch mock echoes the row's own price
    await page.goto('/pulse', { waitUntil: 'domcontentloaded' });
    const cell = await ltpText(page, EST_SYM);
    await expect(cell).toHaveText(/3,?300(\.\d+)?\*$/);
    await page.waitForTimeout(1500); // let the quote poll land; the star must survive it
    await expect(cell).toHaveText(/\*$/);
  });

  test('no horizontal overflow at a phone viewport with the marker present', async ({ page }) => {
    await page.setViewportSize({ width: 360, height: 800 });
    await mockPulseSurface(page, { rows: book(true) });
    await page.route('**/api/quote/batch', (route) => route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ items: [] }) }));
    await page.goto('/pulse', { waitUntil: 'domcontentloaded' });
    const cell = await ltpText(page, EST_SYM);
    await expect(cell).toContainText('*');
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
    expect(overflow).toBeLessThanOrEqual(1);
  });
});

test.describe('price_estimated "*" on the other row-price surfaces', () => {
  test('Performance positions + holdings grids star the LTP of an estimated row only', async ({ page }) => {
    await mockPerformanceData(page);
    const json = (body) => (route) => route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(body) });
    const base = { quantity: 10, average_price: 100, pnl: 100, day_change_val: 10, day_change_percentage: 1, close_price: 100, prev_close: 100, account: 'ZG####' };
    await page.route(/\/api\/positions\/?(\?.*)?$/, json({ rows: [
      { ...base, tradingsymbol: 'NIFTY26DEC25000CE', exchange: 'NFO', last_price: 110, price_estimated: true },
      { ...base, tradingsymbol: 'NIFTY26DECFUT', exchange: 'NFO', last_price: 120 },
    ], summary: [], refreshed_at: new Date().toISOString(), source: 'snapshot', as_of: null }));
    await page.route(/\/api\/holdings\/?(\?.*)?$/, json({ rows: [
      { ...base, tradingsymbol: 'INFY', exchange: 'NSE', last_price: 1500, cur_val: 15000, inv_val: 1000, price_estimated: true },
    ], summary: [], refreshed_at: new Date().toISOString(), source: 'snapshot', as_of: null }));
    await page.goto('/performance', { waitUntil: 'domcontentloaded' });
    const ltp = page.locator('.ag-cell[col-id="last_price"]');
    await expect(ltp.filter({ hasText: '110.00*' }).first()).toBeVisible({ timeout: 20_000 });
    // The holdings grid mounts hidden behind its section toggle: assert it rendered, not that it is on screen.
    await expect(ltp.filter({ hasText: '1,500.00*' })).toHaveCount(1);
    await expect(ltp.filter({ hasText: /^120\.00$/ }).first()).toBeVisible();
    await expect(ltp.filter({ hasText: /^1,500\.00$/ })).toHaveCount(0);
  });

  test('Derivatives Legs LTP and Chg % carry "*" for an estimated leg', async ({ page }) => {
    await loginAsAdmin(page);
    await blockLiveTicks(page);
    await mockDerivativesApi(page, { rows: [optionRow({ ltp: 170, extra: { price_estimated: true, prev_close: 160 } })] });
    await page.goto('/admin/derivatives?u=NIFTY', { waitUntil: 'domcontentloaded' });
    const cell = page.locator('.leg-ltp').first();
    await expect(cell).toBeVisible({ timeout: 20_000 });
    await expect(cell).toHaveText(/170\.00\*$/);
    await expect(cell).toHaveAttribute('title', /Estimated price/);
  });
});

test('NAV chip on the dashboard carries "*" when the current session nav row is estimated', async ({ page }) => {
  await loginAsAdmin(page);
  const sessionDate = await page.evaluate(() => {
    const d = new Date(Date.now() + 5.5 * 3600e3 - 8 * 3600e3); // 08:00 IST session rollover
    return d.toISOString().slice(0, 10);
  });
  const json = (body) => (route) => route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(body) });
  await page.route('**/api/auth/firm-nav**', json({ firm_nav: 24454428.92, firm_day_pnl: 63673.95, firm_cum_pnl: 1, as_of: new Date().toISOString(), stale: false }));
  await page.route(/\/api\/nav\/\?days=/, json({ days: 90, rows: [
    { as_of_date: sessionDate, nav: 24454428.92, cash_total: 1, positions_mtm: 1, holdings_mtm: 1, accounts_snapshot: [], note: null, price_estimated: true },
  ] }));
  await page.goto('/dashboard', { waitUntil: 'domcontentloaded' });
  const navTabBtn = page.locator('button, [role="tab"]').filter({ hasText: /^NAV$/i }).first();
  if (await navTabBtn.isVisible({ timeout: 5_000 }).catch(() => false)) await navTabBtn.click();
  await expect(page.locator('.nav-chip-val')).toHaveText(/[\d.]+(Cr|L|k)\*$/, { timeout: 15_000 });
});
