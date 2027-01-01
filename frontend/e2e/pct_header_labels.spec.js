/**
 * pct_header_labels.spec.js — issue 206: the day-change percent headers come
 * from one label source (lib/data/pctLabels.js). "Chg %" heads a price change
 * against previous close (holdings symbol rows included), "Day %" heads day P&L
 * over previous value (positions and account summaries).
 * All APIs mocked. The dashboard "DAY % (MV)" figure is covered by
 * dashboard_vs_nifty_from_store.spec.js.
 */
import { readFileSync } from 'node:fs';
import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockPulseSurface } from './fixtures/pulseSurface.js';
import { mockPerformanceData } from './fixtures/performanceMock.js';
import { mockDerivativesApi, optionRow, blockLiveTicks } from './fixtures/derivMock.js';

test.setTimeout(60_000);

const headers = (page, colId) => page.locator(`.ag-header-cell[col-id="${colId}"] .ag-header-cell-text`);

/** `grids`: how many grids must show the column (desktop only: phones virtualise columns). */
async function expectAll(page, colId, label, grids) {
  if (page.viewportSize().width >= 1000) await expect(headers(page, colId)).toHaveCount(grids, { timeout: 25_000 });
  await expect(headers(page, colId).first()).toBeAttached({ timeout: 25_000 });
  const texts = (await headers(page, colId).allTextContents()).map((t) => t.trim());
  expect([...new Set(texts)], `${colId} headers`).toEqual([label]);
}

const headerIn = (grid, colId) => grid.locator(`.ag-header-cell[col-id="${colId}"] .ag-header-cell-text`);

/** The header text is not cut off. Narrow screens virtualise columns, so scroll until it renders. */
async function expectWhole(grid, colId) {
  const head = headerIn(grid, colId).first();
  for (let x = 0; x <= 2400 && !(await head.count()); x += 150) {
    await grid.locator('.ag-center-cols-viewport').first().evaluate((el, left) => { el.scrollLeft = left; }, x);
    await grid.page().waitForTimeout(50);
  }
  await expect(head).toBeAttached();
  expect(await head.evaluate((el) => el.scrollWidth - el.clientWidth), `${colId} header clipped`).toBeLessThanOrEqual(1);
}

test('Pulse: price columns are "Chg %", holdings included; positions is "Day %"', async ({ page }) => {
  await loginAsAdmin(page);
  await mockPulseSurface(page);
  await page.goto('/pulse', { waitUntil: 'domcontentloaded' });
  await expectAll(page, 'left_change_pct', 'Chg %', 4);
  await expect(headerIn(page.locator('.mp-bucket-positions'), 'day_pnl_pct')).toHaveText('Day %', { timeout: 25_000 });
  await expect(headerIn(page.locator('.mp-bucket-holdings'), 'day_pnl_pct')).toHaveText('Chg %', { timeout: 25_000 });
});

test('Public /performance (signed out): holdings rows are "Chg %"; positions and summaries are "Day %"', async ({ page }) => {
  await mockPerformanceData(page);
  await page.goto('/performance', { waitUntil: 'domcontentloaded' });
  const holdings = page.getByTestId('holdings-breakdown-grid');
  await expect(headerIn(holdings, 'day_change_percentage')).toHaveText('Chg %', { timeout: 25_000 });
  for (const key of ['perf.holdings-summary', 'perf.positions-summary']) {
    await expect(headerIn(page.locator(`[data-colw="${key}"]`), 'day_change_percentage')).toHaveText('Day %');
  }
  // The positions rows grid is the one remaining "Day %" header.
  await expect(headers(page, 'day_change_percentage').filter({ hasText: 'Day %' })).toHaveCount(3);
  await expect(headers(page, 'day_change_percentage')).toHaveCount(4);
});

test('Derivatives: Legs, Snapshot and its CSV head the price change "Chg %"', async ({ page }) => {
  await loginAsAdmin(page);
  await blockLiveTicks(page);
  await mockDerivativesApi(page, { rows: [optionRow({ ltp: 170, extra: { prev_close: 160 } })] });
  await page.goto('/admin/derivatives?u=NIFTY', { waitUntil: 'domcontentloaded' });
  await expect(page.locator('.cand-headrow [data-col="chg"]')).toHaveText(/^\s*Chg %/, { timeout: 25_000 });
  await expect(page.locator('.byund-headrow [data-col="chg"]')).toHaveText('Chg %');
  const download = page.waitForEvent('download');
  await page.locator('.opt-byund-card button[aria-label*="ownload"]').first().click();
  const csv = readFileSync(await (await download).path(), 'utf8');
  expect(csv.split('\n')[0]).toContain('Chg %');
});

// Issue 206: one name per figure (lib/data/columnLabels.js).
test('Public /performance: positions "Day P&L"; funds "Avl.Margin" and "Opening Bal"', async ({ page }) => {
  await mockPerformanceData(page);
  await page.goto('/performance', { waitUntil: 'domcontentloaded' });
  await expect(headerIn(page.locator('[data-colw="perf.positions-summary"]'), 'day_change_val')).toHaveText('Day P&L', { timeout: 25_000 });
  await page.getByRole('tab', { name: 'Funds' }).click();
  await expect(headers(page, 'avail_margin')).toHaveText('Avl.Margin');
  await expect(headers(page, 'cash')).toHaveText('Opening Bal');
  const funds = page.locator('.ag-root-wrapper', { has: page.locator('.ag-header-cell[col-id="available_cash"]') }).first();
  for (const colId of ['avail_margin', 'cash']) await expectWhole(funds, colId);
});

test('Pulse positions and the NavStrip popups: "Day P&L", "Day Mdl P&L", "Live Cash"', async ({ page }) => {
  await loginAsAdmin(page);
  await mockPulseSurface(page);
  await page.goto('/pulse', { waitUntil: 'domcontentloaded' });
  const positions = page.locator('.mp-bucket-positions');
  await expect(headerIn(positions, 'day_pnl')).toHaveText('Day P&L', { timeout: 25_000 });
  await expectWhole(positions, 'model_day_pnl');
  await expect(headerIn(positions, 'model_day_pnl')).toHaveText('Day Mdl P&L');

  const popup = page.locator('.ps-breakdown-panel');
  await page.locator('.ps-strip .ps-k-m').locator('xpath=following-sibling::span[1]').click();
  const cash = popup.locator('.ag-header-cell[col-id="liveCash"] .ag-header-cell-text');
  await expect(cash).toHaveText('Live Cash', { timeout: 25_000 });
  // The longer name is not cut off, at phone width too.
  expect(await cash.evaluate((el) => el.scrollWidth <= el.clientWidth + 1)).toBe(true);
});

test('Derivatives Snapshot CSV uses the grid names', async ({ page }) => {
  await loginAsAdmin(page);
  await blockLiveTicks(page);
  await mockDerivativesApi(page, { rows: [optionRow({ ltp: 170, extra: { prev_close: 160 } })] });
  await page.goto('/admin/derivatives?u=NIFTY', { waitUntil: 'domcontentloaded' });
  await expect(page.locator('.byund-headrow [data-col="chg"]')).toHaveText('Chg %', { timeout: 25_000 });
  const download = page.waitForEvent('download');
  await page.locator('.opt-byund-card button[aria-label*="ownload"]').first().click();
  const head = readFileSync(await (await download).path(), 'utf8').split('\n')[0].replaceAll('"', '').trim().split(',');
  expect(head).toEqual(['Underlying', 'LTP', 'Chg %', 'P.Close', 'Day P&L', 'P&L', 'Exp P&L', 'Legs', 'F&O qty']);
});
