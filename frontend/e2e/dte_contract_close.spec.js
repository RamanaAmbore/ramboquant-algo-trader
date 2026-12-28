/**
 * dte_contract_close.spec.js (#68, DRV-11)
 *
 * Legs "Dist σ" uses the fractional days to the contract's OWN close (MCX
 * 23:30/23:55 DST-aware, stock F&O 15:45, index 15:30), not a flat 15:30; the
 * chart's front-month chip counts IST calendar days like the Chain chip.
 * Fixed clock, every feed mocked.
 */
import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { blockLiveTicks, mockDerivativesApi, defaultStrategy, optionRow } from './fixtures/derivMock.js';
import { mockChartPageEnv } from './fixtures/chartPageEnv.js';

test.setTimeout(60_000);

const EXPIRY = '2026-12-31';
const ACCOUNT = 'ZG0790';

/** Open /admin/derivatives with one short CE expiring today; return its Dist σ cell.
 *  @param {import('@playwright/test').Page} page */
async function distCell(page, { u, e, k, spot, at }) {
  const sym = `${u}26DEC${k}CE`;
  await page.clock.setFixedTime(new Date(at));
  await loginAsAdmin(page);
  await blockLiveTicks(page);
  const strategy = {
    ...defaultStrategy(sym, spot), underlying: u, spot_anchor_contract: `${u}26DECFUT`,
    legs: [{ symbol: sym, qty: -100, strike: k, opt_type: 'CE', iv: 0.3, ltp: 40,
      greeks: { delta: 0.5, gamma: 0.01, theta: -0.5, vega: 0.2, rho: 0.01 } }],
  };
  await mockDerivativesApi(page, {
    rows: [optionRow({ symbol: sym, account: ACCOUNT, qty: -100, avgCost: 50, ltp: 40, exchange: e, extra: { underlying_ltp: spot } })],
    items: [
      { s: sym, e, t: 'CE', ls: 100, ts: 0.05, u, x: EXPIRY, k },
      { s: `${u}26DECFUT`, e, t: 'FUT', ls: 100, ts: 0.05, u, x: EXPIRY, k: 0 },
    ],
    strategy,
  });
  await page.goto(`/admin/derivatives?u=${u}`, { waitUntil: 'domcontentloaded', timeout: 30_000 });
  const row = page.locator('.cand-body-rows > .cand-row').filter({ hasText: `${k}-CE` });
  await expect(row).toBeVisible({ timeout: 20_000 });
  // Θ yield is filled only once the analytics leg has arrived, so Dist σ is settled.
  await expect(row.locator('.cand-wide-col').nth(1)).not.toHaveText('—', { timeout: 20_000 });
  return row.locator('.cand-wide-col').nth(2);
}

const SIGMA = /^\d+\.\d{2}σ$/;

test.describe('Legs Dist σ follows the contract close @wide-only', () => {
  test('MCX option on expiry day at 18:00 IST still has time left', async ({ page }) => {
    const cell = await distCell(page, { u: 'CRUDEOIL', e: 'MCX', k: 6000, spot: 5900, at: '2026-12-31T18:00:00+05:30' });
    await expect(cell).toHaveText(SIGMA);
  });

  test('index option on expiry day at 15:35 IST has none', async ({ page }) => {
    const cell = await distCell(page, { u: 'NIFTY', e: 'NFO', k: 25000, spot: 24500, at: '2026-12-31T15:35:00+05:30' });
    await expect(cell).toHaveText('—');
  });
});

test.describe('MCX roots outside the front-month list are still MCX (#94) @wide-only', () => {
  test('KAPAS (agri) option has time left at 16:00 IST on expiry day', async ({ page }) => {
    const cell = await distCell(page, { u: 'KAPAS', e: 'MCX', k: 1600, spot: 1580, at: '2026-12-31T16:00:00+05:30' });
    await expect(cell).toHaveText(SIGMA);
  });

  test('KAPAS (agri) option has none at 18:00 IST, after the 17:00 close', async ({ page }) => {
    const cell = await distCell(page, { u: 'KAPAS', e: 'MCX', k: 1600, spot: 1580, at: '2026-12-31T18:00:00+05:30' });
    await expect(cell).toHaveText('—');
  });
});

test.describe('Chart front-month chip counts IST calendar days', () => {
  for (const c of [
    { u: 'CRUDEOIL', at: '2026-12-30T12:00:00+05:30', want: 'rolls in 1 day' },
    { u: 'CRUDEOIL', at: '2026-12-31T12:00:00+05:30', want: 'rolls today' },
    { u: 'ZINCMINI', at: '2026-12-30T12:00:00+05:30', want: 'rolls in 1 day' },
  ]) {
    test(`${c.u} at ${c.at} reads "${c.want}"`, async ({ page }) => {
      await page.clock.setFixedTime(new Date(c.at));
      await mockChartPageEnv(page);
      const items = [{ s: `${c.u}26DECFUT`, e: 'MCX', t: 'FUT', ls: 100, ts: 1, u: c.u, x: EXPIRY, k: 0 }];
      await page.route('**/api/instruments**', (r) => r.fulfill({ status: 200, contentType: 'application/json',
        body: JSON.stringify({ cycle_date: c.at.slice(0, 10), count: 1, items }) }));
      await page.goto(`/charts?symbol=${c.u}`, { waitUntil: 'domcontentloaded' });
      await expect(page.locator('.cw-fm-chip')).toHaveText(new RegExp(`${c.u}26DECFUT · ${c.want}$`), { timeout: 20_000 });
    });
  }
});
