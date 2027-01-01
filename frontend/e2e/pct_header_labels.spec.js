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
